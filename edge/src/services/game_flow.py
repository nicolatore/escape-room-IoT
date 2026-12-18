"""Servizio Avanzamento partita: F2 dopo "Esito?" (risolto), F10 fine partita, F14 comandi GM.

Gestisce anche la pausa: se un nodo va offline la partita si ferma (stato "paused",
timer fermo) e riprende dallo stesso punto quando tutti i nodi sono di nuovo online.
"""
import copy
import secrets
import uuid

from src.digital_twin.escape_room import GameError
from src.services.event_service import EventService

COMMAND_ACTIONS = {"unlock", "lock"}
# Un'emergenza segnalata da un solo nodo, con l'altro ancora online, non è un'emergenza:
# vuol dire che l'altro nodo si è spento (la linea condivisa del pulsante scende da sola).
# La partita va in stallo finché l'altro nodo non torna. Se entro questo tempo l'altro nodo
# non è né offline né riavviato, era un disturbo e si riprende. Deve superare il LWT (~7 s).
EMERGENCY_CONFIRM_S = 15
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # senza 0/O e 1/I, che si confondono


def new_access_code(length=5):
    """Codice che il game master dà agli spettatori per entrare nella partita (FR13)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


class GameFlow(EventService):
    # --- comandi del game master (F14) ------------------------------------

    def on_gm_start(self, tw, team=None, t=None):
        room = tw.room["data"]
        if room.get("status") in ("running", "paused"):
            raise GameError("C'è già una partita in corso", 409)
        t = tw.clock.now()
        self._reset_puzzles(tw)
        for node_id in tw.nodes:
            tw.send_command(node_id, "reset")
        room.update({
            "status": "running", "match_id": "m-" + uuid.uuid4().hex[:6], "team": team or "",
            "started_at": t, "end_at": t + tw.room["profile"]["duration_s"], "ended_at": None,
            "current": 0, "solved": [], "hints": [], "revealed": [], "interventions": [],
            "last_event": {"type": "start", "text": "Partita iniziata", "t": t},
            "access_code": new_access_code(),
            "paused_at": None, "paused_total_s": 0.0, "pause_reason": None,
            "pause_nodes": [], "pending_emergency": None, "emergency_glitch": [],
            "emergency_by": None,
        })
        self._activate(tw, 1, t)
        tw.save(tw.room)
        tw.publish_access()
        tw.publish_state(public=True)
        return room["match_id"]

    def on_gm_hint(self, tw, text):
        if tw.room["data"].get("status") != "running":
            raise GameError("Nessuna partita in corso", 409)
        self.add_hint(tw, "gm", text)
        return "sent"

    def on_gm_unlock(self, tw):
        p = tw.active_puzzle()
        if tw.room["data"].get("status") != "running" or p is None:
            raise GameError("Nessun enigma attivo", 409)
        t = tw.clock.now()
        p["data"]["status"] = "active"  # anche se bloccato da uno spettatore
        tw.dispatch("puzzle_solved", puzzle_id=p["_id"], t=t, by="gm")
        return p["_id"]

    def on_gm_reset(self, tw):
        for node_id in tw.nodes:
            tw.send_command(node_id, "reset")
        self._reset_puzzles(tw)
        tw.room["data"].update({"status": "idle", "current": 0, "solved": [], "hints": [],
                                "revealed": [], "interventions": [], "last_event": {},
                                "match_id": None, "ended_at": None, "end_at": None,
                                "access_code": None, "paused_at": None, "paused_total_s": 0.0,
                                "pause_reason": None, "pending_emergency": None,
                                "pause_nodes": [], "emergency_glitch": [],
                                "emergency_by": None})
        tw.save(tw.room)
        tw.publish_access()
        tw.publish_state(public=True)
        return "reset"

    # --- enigma risolto (F2, ramo "risolto") ------------------------------

    def on_puzzle_solved(self, tw, puzzle_id, t, by="players"):
        p = tw.puzzles[puzzle_id]
        room = tw.room["data"]
        p["data"].update({"status": "solved", "solved_at": t})
        room["solved"] = sorted(set(room.get("solved", [])) | {p["profile"]["order"]})
        for a in p["profile"].get("actuators", []):
            action = a["on_solve"]
            if action in COMMAND_ACTIONS:
                tw.send_command(a["node_id"], action, a["actuator_id"])
            else:
                tw.send_command(a["node_id"], "set", a["actuator_id"], value=action)
        if p["profile"].get("reveal"):
            room["revealed"] = room.get("revealed", []) + [p["profile"]["reveal"]]
        room["last_event"] = {"type": "solved", "puzzle": puzzle_id, "by": by,
                              "text": f"{p['profile']['name']} risolto", "t": t}
        tw.save(p)
        if p["profile"]["order"] == len(tw.puzzles):
            self.end_game(tw, "won", t)
            return "won"
        self._activate(tw, p["profile"]["order"] + 1, t)
        tw.save(tw.room)
        tw.publish_state(public=True)
        return "next"

    # --- fine partita (F10) -----------------------------------------------

    def on_time_up(self, tw, t):
        if tw.room["data"].get("status") == "running":
            self.end_game(tw, "lost", t)

    def on_player_emergency(self, tw, t):
        """Pulsante di emergenza del display giocatori (FR10)."""
        team = (tw.room["data"].get("team") or "").strip()
        return self.declare_emergency(tw, t, team or "giocatori")

    def on_gm_emergency(self, tw, t):
        """Pulsante di emergenza della dashboard del game master."""
        return self.declare_emergency(tw, t, "Game master")

    def declare_emergency(self, tw, t, by):
        """Emergenza dalle interfacce: fine partita immediata e senza ripresa. Le chiusure
        si aprono e il game master riceve un alert critico con chi l'ha segnalata."""
        tw.alert("emergency", f"Emergenza segnalata da {by}", level="critical")
        room = tw.room["data"]
        for p in tw.puzzles.values():                     # apre tutto ciò che è chiuso (servo)
            for a in p["profile"].get("actuators", []):
                if a.get("on_solve") == "unlock":
                    tw.send_command(a["node_id"], "unlock", a["actuator_id"])
        if room.get("status") not in ("running", "paused"):
            return "ignored"
        room["emergency_by"] = by
        self.end_game(tw, "emergency", t)
        return "emergency"

    def on_emergency(self, tw, node_id, t):
        room = tw.room["data"]
        status = room.get("status")
        # Il pulsante è letto da tutti i nodi: una pressione vera arriva da ognuno, a pochi
        # ms di distanza. Altri nodi online che non l'hanno segnalata = pressione non confermata.
        others = [n_id for n_id, n in tw.nodes.items()
                  if n_id != node_id and n["data"].get("online") and not n["data"].get("emergency")]
        if not others:
            tw.alert("emergency", f"Pulsante di emergenza premuto (segnalato da {node_id})",
                     level="critical", node=node_id)
            if status in ("running", "paused"):
                room["emergency_by"] = "pulsante di emergenza della stanza"
                self.end_game(tw, "emergency", t)
            return "emergency"
        # Un nodo solo: quasi sempre un altro nodo si è spento o si sta riavviando e ha tirato
        # giù la linea condivisa del pulsante. Non è un'emergenza: è un nodo offline, che il
        # broker segnalerà solo dopo qualche secondo. La partita va subito in stallo.
        tw.alert("node_offline",
                 f"{', '.join(others)} non risponde ({node_id} vede la linea del pulsante bassa): "
                 f"probabilmente spento o in riavvio", level="warning", node=others[0])
        if status not in ("running", "paused"):
            return None
        if not room.get("pending_emergency"):
            room["pending_emergency"] = {"node": node_id, "t": t, "suspects": others}
        self.pause(tw, t, others)
        return "paused"

    def on_tick(self, tw, t):
        room = tw.room["data"] if tw.room else {}
        pending = room.get("pending_emergency")
        if not pending or t - pending["t"] < EMERGENCY_CONFIRM_S:
            return None
        # Il nodo sospettato non si è riavviato né è andato offline: è vivo. La linea è scesa
        # per un disturbo: si ripristina il nodo che l'aveva segnalata e si riprende.
        room["pending_emergency"] = None
        room["emergency_glitch"] = sorted(set(room.get("emergency_glitch") or []) | {pending["node"]})
        alive = [n for n in pending.get("suspects", []) if tw.nodes.get(n, {}).get("data", {}).get("online")]
        room["pause_nodes"] = [n for n in room.get("pause_nodes") or [] if n not in alive]
        tw.save(tw.room)
        if room.get("status") == "paused":
            self._resume_if_all_online(tw, t)
        else:
            self._restore_glitched(tw)
        return "false_alarm"

    # --- stallo per nodo offline --------------------------------------------

    def on_node_status(self, tw, node_id, online, battery, was_online, t):
        room = tw.room["data"] if tw.room else {}
        status = room.get("status")
        pending = room.get("pending_emergency")
        if not online:
            if not was_online:
                return None
            if pending and pending["node"] != node_id:
                # era il nodo spento a tirare giù la linea del pulsante
                room["pending_emergency"] = None
                room["emergency_glitch"] = sorted(set(room.get("emergency_glitch") or []) | {pending["node"]})
            if status in ("running", "paused"):
                self.pause(tw, t, [node_id])
                return "paused"
            tw.save(tw.room)
            return None
        # il nodo si è (ri)collegato
        if pending and pending["node"] != node_id:
            # si era spento (anche per un riavvio veloce, senza "offline" dal broker)
            room["pending_emergency"] = None
            room["emergency_glitch"] = sorted(set(room.get("emergency_glitch") or []) | {pending["node"]})
        room["pause_nodes"] = [n for n in room.get("pause_nodes") or [] if n != node_id]
        tw.save(tw.room)
        if status == "paused":
            return "resumed" if self._resume_if_all_online(tw, t, coming_online=node_id) else None
        if not room.get("pending_emergency"):
            self._restore_glitched(tw)
        return None

    def _resume_if_all_online(self, tw, t, coming_online=None):
        room = tw.room["data"]
        if room.get("pending_emergency"):
            return False
        off = sorted(set(room.get("pause_nodes") or []) |
                     {n_id for n_id, n in tw.nodes.items()
                      if n["data"].get("online") is False and n_id != coming_online})
        if off:
            room["pause_nodes"] = off
            room["pause_reason"] = f"{', '.join(off)} offline"
            tw.save(tw.room)
            tw.publish_state(public=True)
            return False
        self.resume(tw, t)
        return True

    def pause(self, tw, t, nodes):
        """Stallo: timer fermo finché i nodi indicati non tornano online."""
        room = tw.room["data"]
        if room.get("status") == "running":
            room.update({"status": "paused", "paused_at": t, "pause_nodes": []})
        room["pause_nodes"] = sorted(set(room.get("pause_nodes") or []) | set(nodes))
        room["pause_reason"] = f"{', '.join(room['pause_nodes'])} offline"
        room["last_event"] = {"type": "paused", "text": f"{room['pause_reason']}, in attesa di riavvio", "t": t}
        tw.save(tw.room)
        tw.publish_state(public=True)

    def resume(self, tw, t):
        room = tw.room["data"]
        dt = max(0.0, t - (room.get("paused_at") or t))
        # il tempo in pausa non conta: si spostano in avanti tutte le scadenze
        room["end_at"] += dt
        room["paused_total_s"] = (room.get("paused_total_s") or 0.0) + dt
        for p in tw.puzzles.values():
            d = p["data"]
            if d.get("status") in ("active", "frozen") and d.get("activated_at"):
                d["activated_at"] += dt          # indizio automatico e tempo per enigma
            if d.get("frozen_until"):
                d["frozen_until"] += dt          # blocco di uno spettatore
            tw.save(p)
        self._restore_glitched(tw)
        room.update({"status": "running", "paused_at": None, "pause_reason": None, "pause_nodes": []})
        room["last_event"] = {"type": "resumed", "text": "Partita ripresa", "t": t}
        tw.save(tw.room)
        tw.publish_state(public=True)
        # un enigma a stati può essersi completato durante la pausa
        p = tw.active_puzzle()
        if p is not None and p["data"].get("status") == "active":
            tw.dispatch("puzzle_activated", puzzle_id=p["_id"], t=t)

    def _restore_glitched(self, tw):
        """Nodi rimasti in emergenza per colpa di un nodo spento: reset e stato degli attuatori."""
        room = tw.room["data"]
        for node_id in room.get("emergency_glitch") or []:
            node = tw.nodes.get(node_id)
            if node is None:
                continue
            states = copy.deepcopy(list(node["data"].get("actuator_states", {}).values()))
            tw.send_command(node_id, "reset")
            for st in states:
                extra = {k: v for k, v in st.items() if k not in ("action", "target")}
                tw.send_command(node_id, st["action"], st["target"], **extra)
        room["emergency_glitch"] = []
        tw.save(tw.room)

    def end_game(self, tw, result, t):
        room = tw.room["data"]
        room["pending_emergency"] = None   # a partita finita nessuna verifica in sospeso
        if room.get("status") == "paused" and room.get("paused_at"):
            room["paused_total_s"] = (room.get("paused_total_s") or 0.0) + (t - room["paused_at"])
            room["paused_at"] = None
        room.update({"status": result, "ended_at": t})
        room["last_event"] = {"type": "end", "result": result, "t": t}
        if result == "won":
            tw.send_fx("victory", 8000)
        elif result == "lost":
            tw.send_fx("defeat", 5000)
        # emergenza: nessun comando, i nodi hanno già messo tutto in sicurezza
        tw.save(tw.room)
        tw.publish_state(public=True)
        summary = self.summary(tw)
        tw._log("matches", summary)
        tw.publish("game/summary", summary, qos=1)  # il bridge lo tiene in coda se offline
        return summary

    def summary(self, tw):
        room = tw.room["data"]
        puzzles = []
        for p in sorted(tw.puzzles.values(), key=lambda x: x["profile"]["order"]):
            d = p["data"]
            if d.get("status") == "solved" and d.get("activated_at"):
                time_s = round(d["solved_at"] - d["activated_at"], 1)
            else:
                time_s = None
            puzzles.append({"id": p["_id"], "time_s": time_s, "hints": d.get("hints_used", 0),
                            "solved": d.get("status") == "solved"})
        return {"match_id": room.get("match_id"), "team": room.get("team", ""),
                "result": room.get("status"),
                "total_s": round((room.get("ended_at") or tw.clock.now()) - room["started_at"]
                                 - (room.get("paused_total_s") or 0.0), 1),
                "puzzles": puzzles, "interventions": len(room.get("interventions", []))}

    # --- aiuti ------------------------------------------------------------

    def add_hint(self, tw, source, text=None):
        """Aggiunge un indizio: dal GM con testo libero, altrimenti il prossimo del config."""
        p = tw.active_puzzle()
        if p is None:
            return None
        if text is None:
            hints = p["profile"].get("hints") or []
            if not hints:
                return None
            text = hints[min(p["data"].get("hints_used", 0), len(hints) - 1)]
        p["data"]["hints_used"] = p["data"].get("hints_used", 0) + 1
        room = tw.room["data"]
        room["hints"] = room.get("hints", []) + [{"source": source, "puzzle": p["_id"], "text": text}]
        room["last_event"] = {"type": "hint", "source": source, "t": tw.clock.now()}
        tw.save(p)
        tw.save(tw.room)
        tw.publish_state()
        return text

    # --- interni ----------------------------------------------------------

    def _activate(self, tw, order, t):
        tw.room["data"]["current"] = order
        for p in tw.puzzles.values():
            if p["profile"]["order"] == order:
                # sensor_states non si azzera: i sensori a stato (E2, E3, E5) mandano solo
                # i cambi, e l'oggetto può essere già nella posizione giusta.
                p["data"].update({"status": "active", "activated_at": t, "auto_hint_given": False,
                                  "buffer": [], "pos": [], "visited": [], "last_move": None, "last_press": {}, "errors": []})
                tw.save(p)
                tw.dispatch("puzzle_activated", puzzle_id=p["_id"], t=t)

    def _reset_puzzles(self, tw):
        for p in tw.puzzles.values():
            p["data"].update({"status": "locked", "buffer": [], "pos": [], "visited": [], "last_move": None, "last_press": {},
                              "sensor_states": {}, "errors": [], "hints_used": 0,
                              "auto_hint_given": False, "activated_at": None,
                              "solved_at": None, "frozen_until": None})
            tw.save(p)
