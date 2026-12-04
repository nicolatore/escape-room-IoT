"""Servizio Anti-forzatura: finestra degli errori (F8) e ramo tamper di F1 (FR9)."""
from src.services.event_service import EventService


class AntiTampering(EventService):
    def on_puzzle_error(self, tw, puzzle_id, t):
        p = tw.puzzles[puzzle_id]
        if p["profile"]["kind"] not in ("sequence", "code"):
            return None  # FR9 vale solo per E1 ed E4
        cfg = tw.room["profile"]["bruteforce"]
        window = [x for x in p["data"].get("errors", []) if x > t - cfg["window_s"]] + [t]
        if len(window) >= cfg["errors"]:
            tw.alert("brute_force", f"{len(window)} tentativi sbagliati in {cfg['window_s']} s",
                     puzzle=puzzle_id)
            window = []  # svuota: niente alert a ogni tentativo successivo
        p["data"]["errors"] = window
        tw.save(p)
        return "counted"

    def on_tamper(self, tw, node_id, sensor_id, t):
        tw.alert("tamper", f"Possibile forzatura su {sensor_id or 'un oggetto'}",
                 node=node_id, sensor=sensor_id)
        return "alerted"
