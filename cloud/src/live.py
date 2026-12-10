"""Ultimo stato della stanza visto dal cloud, tenuto in memoria.

Arriva dal bridge dell'edge:
  game/public     enigmi risolti, enigma in corso, tempo (retained)
  game/access     codice degli spettatori e limiti degli interventi (retained)
  node/+/status   nodi online/offline (retained)
Gli spettatori ricevono solo public_view(): niente codice, niente soluzioni.
"""
import threading
import time
from typing import Dict, Optional


class LiveRoom:
    def __init__(self, puzzles_total: int = 7, clock=time.monotonic):
        self.puzzles_total = puzzles_total
        self.clock = clock
        self.public: Dict = {"status": "unknown"}
        self.public_at: float = clock()
        self.access: Dict = {}
        self.nodes: Dict[str, bool] = {}
        self.version = 0
        self.cond = threading.Condition()

    # --- aggiornamenti dal broker -------------------------------------------

    def _changed(self):
        self.version += 1
        self.cond.notify_all()

    def set_public(self, payload: Dict) -> None:
        with self.cond:
            self.public = dict(payload)
            self.public_at = self.clock()
            self._changed()

    def set_access(self, payload: Dict) -> None:
        with self.cond:
            self.access = dict(payload)
            self._changed()

    def set_node(self, node_id: str, online: bool) -> None:
        with self.cond:
            self.nodes[node_id] = bool(online)
            self._changed()

    # --- letture ------------------------------------------------------------

    def running(self) -> bool:
        return self.public.get("status") == "running"

    def match_id(self) -> Optional[str]:
        """La partita a cui si può partecipare: quella del codice in vigore."""
        return self.access.get("match_id") if self.access.get("code") else None

    def check_code(self, code: str) -> bool:
        expected = self.access.get("code")
        return bool(expected) and str(code or "").strip().upper() == expected

    def remaining_s(self) -> Optional[int]:
        r = self.public.get("remaining_s")
        if r is None:
            return None
        if self.running():  # il cloud fa scorrere il tempo da quando è arrivato game/public
            r = r - (self.clock() - self.public_at)
        return max(0, int(round(r)))

    def public_view(self) -> Dict:
        p = self.public
        return {
            "status": p.get("status", "unknown"),
            "match_id": p.get("match_id"),
            "solved": list(p.get("solved") or []),
            "current": p.get("current"),
            "title": p.get("title"),
            "remaining_s": self.remaining_s(),
            "puzzles_total": self.puzzles_total,
            "room_online": bool(self.nodes) and all(self.nodes.values()),
            "limits": {"max_interventions": self.access.get("max_interventions", 3),
                       "time_delta_s": self.access.get("time_delta_s", 20),
                       "freeze_s": self.access.get("freeze_s", 10)},
            "version": self.version,
        }

    def wait_change(self, seen_version: int, timeout: float) -> bool:
        """Aspetta un cambio di stato (per lo stream SSE). True se è cambiato qualcosa."""
        with self.cond:
            return self.cond.wait_for(lambda: self.version != seen_version, timeout=timeout)
