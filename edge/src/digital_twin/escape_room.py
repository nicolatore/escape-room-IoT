"""Digital Twin "Escape room": compone le 10 Digital Replica e i 6 servizi.

Estende il DigitalTwin dello scheletro del lab 8. Lo stato della partita vive qui,
in memoria, ed è salvato in MongoDB a ogni modifica (tramite DatabaseService).
Tutte le modifiche passano da un lock: l'MQTT, le API HTTP e il timer girano su
thread diversi.
"""
import copy
import datetime
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from src.digital_twin.core import DigitalTwin
from src.virtualization.digital_replica.dr_factory import DRFactory
from src.services.puzzle_evaluation import maze_position
from src.virtualization.config_validation import maze_distances, maze_find, validate_room_config

log = logging.getLogger(__name__)

TEMPLATES = os.path.join(os.path.dirname(__file__), "..", "virtualization", "templates")
DR_TYPES = ("room", "puzzle", "node")


class Clock:
    """Orologio reale; nei test si sostituisce con uno finto."""

    def now(self) -> float:
        return time.time()


class GameError(Exception):
    """Richiesta non valida nello stato attuale (es. config durante una partita)."""

    def __init__(self, message: str, status: int = 409, details: Optional[List[str]] = None):
        super().__init__(message)
        self.status = status
        self.details = details or []


class EscapeRoomTwin(DigitalTwin):
    def __init__(self, db_service, publisher, clock: Clock = None, schema_registry=None):
        super().__init__()
        self.db = db_service
        self.publisher = publisher
        self.clock = clock or Clock()
        self.lock = threading.RLock()
        self.factories = {t: DRFactory(os.path.join(TEMPLATES, f"{t}.yaml")) for t in DR_TYPES}
        if schema_registry is not None:
            for t in DR_TYPES:
                schema_registry.load_schema(t, os.path.join(TEMPLATES, f"{t}.yaml"))
        self.room: Optional[Dict] = None
        self.puzzles: Dict[str, Dict] = {}
        self.nodes: Dict[str, Dict] = {}
        self.sensor_map: Dict[tuple, str] = {}
        self.config: Optional[Dict] = None
        self.alerts: List[Dict] = []

    # --- composizione (interfaccia del lab) -------------------------------

    @property
    def digital_replicas(self) -> List[Dict]:
        drs = []
        if self.room:
            drs.append(self.room)
        drs += sorted(self.puzzles.values(), key=lambda p: p["profile"]["order"])
        drs += [self.nodes[k] for k in sorted(self.nodes)]
        return drs

    @digital_replicas.setter
    def digital_replicas(self, value):
        # Il costruttore del lab assegna una lista vuota: qui le DR sono tenute per tipo.
        pass

    def service(self, name: str):
        return self.active_services[name]

    def dispatch(self, event: str, **payload) -> List[Any]:
        """Passa un evento a tutti i servizi, nell'ordine in cui sono stati aggiunti."""
        results = []
        for svc in list(self.active_services.values()):
            r = svc.execute({"twin": self, "event": event, "payload": payload})
            if r is not None:
                results.append(r)
        return results

    # --- configurazione (F15: ruolo della DR Factory) ---------------------

    def load_config(self, cfg: Dict) -> int:
        with self.lock:
            if self.room and self.room["data"].get("status") in ("running", "paused"):
                raise GameError("La configurazione si carica solo a stanza ferma", 409)
            errors = validate_room_config(cfg)
            if errors:
                raise GameError("Configurazione non valida", 400, errors)
            version = int(cfg.get("version", 1))
            meta = {"config_version": version}
            r = cfg["room"]
            self.room = self._new_dr("room", "room", {
                "name": r["name"], "duration_s": r["duration_s"],
                "time_delta_s": r.get("time_delta_s", 20), "freeze_s": r.get("freeze_s", 10),
                "max_interventions": r.get("max_interventions", 3),
                "simultaneity_ms": r.get("simultaneity_ms", 300),
                "bruteforce": r.get("bruteforce", {"errors": 5, "window_s": 20}),
                "auto_hint": r.get("auto_hint", {"factor": 1.5, "min_matches": 5, "default_s": 300}),
                "ack": r.get("ack", {"timeout_s": 1, "attempts": 3}),
            }, meta)
            self.puzzles = {}
            for p in cfg["puzzles"]:
                self.puzzles[p["id"]] = self._new_dr("puzzle", p["id"], {
                    "name": p["name"], "description": p.get("description", ""),
                    "order": p["order"], "kind": p["kind"], "sensors": p["sensors"],
                    "actuators": p.get("actuators", []), "solution": p.get("solution", {}),
                    "riddle": p.get("riddle", ""), "hints": p.get("hints", []),
                    "reveal": p.get("reveal", ""),
                }, meta)
            old_nodes = self.nodes
            self.nodes = {}
            for n in cfg["nodes"]:
                dr = self._new_dr("node", n["id"], {
                    "name": n["id"], "board": n["board"], "sensors": n["sensors"],
                    "actuators": n.get("actuators", []), "sensor_params": n.get("sensor_params", {}),
                    "battery_threshold": n.get("battery_threshold", 20),
                }, meta)
                if n["id"] in old_nodes:  # lo stato di rete del nodo sopravvive al nuovo config
                    for k in ("online", "last_seen", "last_seq", "measurements"):
                        if k in old_nodes[n["id"]]["data"]:
                            dr["data"][k] = old_nodes[n["id"]]["data"][k]
                self.nodes[n["id"]] = dr
            self.sensor_map = {(s["node_id"], s["sensor_id"]): p["id"]
                               for p in cfg["puzzles"] for s in p["sensors"]}
            self.config = copy.deepcopy(cfg)
            for dr in self.digital_replicas:
                self.save(dr)
            self._log("config_versions", {"version": version, "config": cfg})
            for node_id, node in self.nodes.items():
                self.publish(f"node/{node_id}/config",
                             {"version": version, "sensors": node["profile"]["sensor_params"]},
                             retain=True, qos=1)
            self.publish_state(public=True)
            return version

    def _new_dr(self, dr_type: str, dr_id: str, profile: Dict, metadata: Dict) -> Dict:
        dr = self.factories[dr_type].create_dr(dr_type, {"profile": profile, "metadata": metadata})
        dr["_id"] = dr_id
        dr["profile"] = profile  # lo schema del lab scarta i campi annidati non tipizzati
        return dr

    # --- persistenza e uscite ---------------------------------------------

    def save(self, dr: Dict) -> None:
        dr["metadata"]["updated_at"] = datetime.datetime.utcnow()
        try:
            self.db.upsert_dr(dr["type"], dr)
        except Exception as e:  # il DB locale non deve fermare la partita
            log.error("Salvataggio DR %s fallito: %s", dr.get("_id"), e)

    def _log(self, collection: str, doc: Dict) -> None:
        try:
            self.db.insert_doc(collection, {**doc, "t": self.clock.now()})
        except Exception as e:
            log.error("Scrittura su %s fallita: %s", collection, e)

    def clear_history(self) -> int:
        """Cancella lo storico delle partite (FR11): i riassunti salvati sull'edge e,
        tramite il bridge, le statistiche del cloud. La partita in corso non cambia:
        il suo riassunto arriverà a fine partita come sempre."""
        try:
            deleted = self.db.delete_docs("matches")
        except Exception as e:
            log.error("Cancellazione dello storico fallita: %s", e)
            raise GameError("Database dell'edge non raggiungibile: storico non cancellato", 503)
        # QoS 1: se il cloud è spento il bridge lo tiene in coda, nell'ordine dei riassunti
        self.publish("game/history/clear", {"t": self.clock.now()}, qos=1)
        self.log_event({"type": "history_cleared", "deleted": deleted})
        return deleted

    def log_event(self, doc: Dict) -> None:
        self._log("events", doc)

    def publish(self, topic: str, payload: Dict, retain: bool = False, qos: int = 0) -> None:
        self.publisher.publish(topic, payload, retain=retain, qos=qos)

    def alert(self, kind: str, detail: str, level: str = "warning", **extra) -> None:
        a = {"level": level, "type": kind, "detail": detail, "t": self.clock.now(), **extra}
        self.alerts = (self.alerts + [a])[-50:]
        self.publish("game/alert", a, qos=1)
        self._log("alerts", a)

    def send_command(self, node_id: str, action: str, target: str = None, **extra) -> Optional[str]:
        return self.service("NodeMonitoring").send_command(self, node_id, action, target, **extra)

    def send_fx(self, effect: str, duration_ms: int = 5000) -> None:
        self.publish("fx/cmd", {"effect": effect, "duration_ms": duration_ms}, qos=1)

    # --- viste: game/state (solo LAN) e game/public (verso il cloud) ------

    def active_puzzle(self) -> Optional[Dict]:
        if not self.room:
            return None
        cur = self.room["data"].get("current", 0)
        for p in self.puzzles.values():
            if p["profile"]["order"] == cur:
                return p
        return None

    def remaining_s(self) -> int:
        d = self.room["data"] if self.room else {}
        if d.get("status") == "running":
            return max(0, int(round(d["end_at"] - self.clock.now())))
        if d.get("status") == "paused" and d.get("paused_at"):
            return max(0, int(round(d["end_at"] - d["paused_at"])))  # timer fermo
        if d.get("end_at") and d.get("ended_at"):
            return max(0, int(round(d["end_at"] - d["ended_at"])))
        return int(self.room["profile"]["duration_s"]) if self.room else 0

    def game_state(self) -> Dict:
        if not self.room:
            return {"status": "unconfigured"}
        d = self.room["data"]
        p = self.active_puzzle()
        state = {
            "match_id": d.get("match_id"), "status": d.get("status"), "team": d.get("team"),
            "current": d.get("current", 0), "solved": list(d.get("solved", [])),
            "remaining_s": self.remaining_s(), "hints": list(d.get("hints", [])),
            "revealed": list(d.get("revealed", [])), "last_event": d.get("last_event", {}),
            "title": None, "riddle": None, "puzzle_status": None,
            "duration_s": int(self.room["profile"]["duration_s"]),
            "access_code": d.get("access_code"),  # solo LAN: il GM lo dà agli spettatori
            "puzzles_total": len(self.puzzles),
            "pause_reason": d.get("pause_reason"),
            "pause_nodes": list(d.get("pause_nodes") or []),
            "emergency_by": d.get("emergency_by"),
        }
        if d.get("started_at") and d.get("ended_at"):
            state["elapsed_s"] = int(round(d["ended_at"] - d["started_at"] - (d.get("paused_total_s") or 0)))
        if p and d.get("status") in ("running", "paused"):
            pd = p["data"]
            state.update({"puzzle_id": p["_id"], "title": p["profile"]["name"], "riddle": p["profile"]["riddle"],
                          "puzzle_status": pd.get("status")})
            if p["profile"]["kind"] == "code":
                state["input"] = "".join(pd.get("buffer", []))
                state["code_length"] = len(p["profile"]["solution"].get("code", ""))
            if p["profile"]["kind"] == "path":
                # il display disegna il labirinto intero: resta comunque nella LAN
                rows = p["profile"]["solution"]["maze"]
                pos = maze_position(p)
                state["maze"] = list(rows)
                state["maze_pos"] = list(pos)
                state["maze_visited"] = list(pd.get("visited", []))
                state["maze_last"] = pd.get("last_move")  # ultima mossa ricevuta, anche contro un muro
                state["maze_left"] = maze_distances(rows, maze_find(rows, "E")).get(pos)  # per il GM
        return state

    def game_public(self) -> Dict:
        if not self.room:
            return {"status": "unconfigured"}
        d = self.room["data"]
        p = self.active_puzzle()
        return {"match_id": d.get("match_id"), "status": d.get("status"),
                "solved": list(d.get("solved", [])), "current": d.get("current", 0),
                "title": p["profile"]["name"] if p and d.get("status") in ("running", "paused") else None,
                "remaining_s": self.remaining_s()}

    def republish_retained(self) -> None:
        """Ripubblica i messaggi retained (config dei nodi e stato) a ogni connessione al broker.

        Il config si carica all'avvio, prima che il client MQTT sia collegato: se il
        broker parte dopo l'edge, o viene riavviato, senza questo il display e i nodi
        resterebbero senza stato finché non succede qualcosa nella partita.
        """
        with self.lock:
            if not self.room:
                return
            version = self.room["metadata"].get("config_version")
            for node_id, node in self.nodes.items():
                self.publish(f"node/{node_id}/config",
                             {"version": version, "sensors": node["profile"]["sensor_params"]},
                             retain=True, qos=1)
            self.publish_access()
            self.publish_state(public=True)

    def game_access(self) -> Dict:
        """Dati per il cloud: codice d'accesso degli spettatori e limiti degli interventi.

        Va al cloud su un topic a parte (game/access) e non in game/public, perché il
        cloud inoltra game/public agli spettatori e il codice non deve finirci.
        """
        d = self.room["data"] if self.room else {}
        prof = self.room["profile"] if self.room else {}
        return {"match_id": d.get("match_id"), "code": d.get("access_code"),
                "max_interventions": prof.get("max_interventions", 3),
                "time_delta_s": prof.get("time_delta_s", 20), "freeze_s": prof.get("freeze_s", 10)}

    def publish_access(self) -> None:
        self.publish("game/access", self.game_access(), retain=True, qos=1)

    def publish_state(self, public: bool = False) -> None:
        self.publish("game/state", self.game_state(), retain=True, qos=1)
        if public:
            self.publish("game/public", self.game_public(), retain=True, qos=1)
