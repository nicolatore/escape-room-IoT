"""Servizio Timer e indizi: fine del tempo e indizio automatico (F9, FR8)."""
import statistics

from src.services.event_service import EventService


class TimerHints(EventService):
    def __init__(self):
        super().__init__()
        self._threshold_cache = {}

    def on_tick(self, tw, t):
        room = tw.room["data"] if tw.room else {}
        if room.get("status") != "running":
            return None
        if t >= room["end_at"]:
            tw.dispatch("time_up", t=t)
            return "time_up"
        p = tw.active_puzzle()
        if p is None or p["data"].get("auto_hint_given") or not p["data"].get("activated_at"):
            return None
        if t - p["data"]["activated_at"] > self.threshold(tw, p):
            text = tw.service("GameFlow").add_hint(tw, "auto")
            p["data"]["auto_hint_given"] = True  # al massimo un indizio automatico per enigma
            tw.save(p)
            return "hint" if text else None
        return None

    def threshold(self, tw, p):
        key = (tw.room["data"].get("match_id"), p["_id"])
        if key not in self._threshold_cache:
            cfg = tw.room["profile"]["auto_hint"]
            times = []
            try:
                for m in tw.db.find_docs("matches"):
                    for x in m.get("puzzles", []):
                        if x.get("id") == p["_id"] and x.get("time_s") is not None:
                            times.append(x["time_s"])
            except Exception:
                times = []
            if len(times) >= cfg["min_matches"]:
                value = cfg["factor"] * statistics.mean(times)
            else:
                value = cfg["default_s"]
            self._threshold_cache[key] = value
        return self._threshold_cache[key]
