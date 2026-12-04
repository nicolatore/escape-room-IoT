"""Montaggio del DT "Escape room" e timer che genera i tick."""
import logging
import threading

from src.digital_twin.escape_room import Clock, EscapeRoomTwin
from src.services.anti_tampering import AntiTampering
from src.services.game_flow import GameFlow
from src.services.interventions import Interventions
from src.services.node_monitoring import NodeMonitoring
from src.services.puzzle_evaluation import PuzzleEvaluation
from src.services.timer_hints import TimerHints
from src.virtualization.node_controller import NodeController

log = logging.getLogger(__name__)
SERVICES = (PuzzleEvaluation, GameFlow, TimerHints, AntiTampering, Interventions, NodeMonitoring)


def build_twin(db_service, publisher, clock=None, schema_registry=None):
    twin = EscapeRoomTwin(db_service, publisher, clock or Clock(), schema_registry)
    for svc in SERVICES:
        twin.add_service(svc)
    controller = NodeController(twin)
    return twin, controller


def register_dt_document(twin, dt_factory):
    """Registra il DT e le sue DR nella collezione digital_twins del lab (API /api/dt)."""
    try:
        existing = [d for d in dt_factory.list_dts() if d.get("name") == "Escape room"]
        dt_id = existing[0]["_id"] if existing else dt_factory.create_dt(
            "Escape room", "Smart Escape Room: 1 stanza, 7 enigmi, 2 nodi")
        dt_factory.db_service.db["digital_twins"].update_one(
            {"_id": dt_id},
            {"$set": {"digital_replicas": [{"type": dr["type"], "id": dr["_id"]}
                                           for dr in twin.digital_replicas],
                      "services": [{"name": n, "config": {}, "status": "active"}
                                   for n in twin.list_services()]}})
        return dt_id
    except Exception as e:
        log.error("Registrazione del DT fallita: %s", e)
        return None


class Ticker(threading.Thread):
    def __init__(self, twin, interval_s=0.5):
        super().__init__(daemon=True, name="ticker")
        self.twin = twin
        self.interval_s = interval_s
        self.stop_event = threading.Event()

    def run(self):
        while not self.stop_event.wait(self.interval_s):
            try:
                with self.twin.lock:
                    self.twin.dispatch("tick", t=self.twin.clock.now())
            except Exception:
                log.exception("Errore nel tick")
