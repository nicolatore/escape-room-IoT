"""Servizio Interventi: interventi degli spettatori lato edge (F13, FR13).

Il limite di interventi per spettatore lo controlla il cloud (F12): qui arrivano
solo interventi già validati.
"""
from src.services.event_service import EventService

TYPES = {"time", "hint", "disturb", "freeze"}


class Interventions(EventService):
    def on_spectator_intervention(self, tw, intervention_id, type, spectator=None, delta_s=None, t=None):
        room = tw.room["data"]
        t = tw.clock.now() if t is None else t
        if any(i["intervention_id"] == intervention_id for i in room.get("interventions", [])):
            return "duplicate"
        if room.get("status") != "running" or type not in TYPES:
            tw.log_event({"ignored_intervention": intervention_id, "type": type})
            return "ignored"
        prof = tw.room["profile"]
        time_changed = False
        # testi della storyline: gli spettatori sono gli "Osservatori"
        name = str(spectator or "").strip()[:20]
        who = f"L'Osservatore {name}" if name else "Un Osservatore"
        by = name or "un Osservatore"
        if type == "time":
            limit = prof["time_delta_s"]
            delta = max(-limit, min(limit, int(delta_s or 0)))
            room["end_at"] += delta
            time_changed = True
            if delta >= 0:
                text = f"{who} ha rallentato il Protocollo Eclissi: +{delta} s"
            else:
                text = f"{who} ha accelerato il Protocollo Eclissi: −{abs(delta)} s"
        elif type == "hint":
            tw.service("GameFlow").add_hint(tw, "spectator")
            text = f"{who} vi manda un frammento degli appunti."
        elif type == "disturb":
            tw.send_fx("disturb", 5000)
            text = f"Interferenza nei circuiti! (opera di {by})"
        else:  # freeze
            p = tw.active_puzzle()
            if p is not None and p["data"].get("status") == "active":
                p["data"].update({"status": "frozen", "frozen_until": t + prof["freeze_s"]})
                tw.save(p)
            text = f"Sistema congelato da {by} per {prof['freeze_s']} s. Attendere..."
        room["interventions"] = room.get("interventions", []) + [
            {"intervention_id": intervention_id, "spectator": spectator, "type": type, "at": t}]
        room["last_event"] = {"type": "spectator", "text": text, "t": t}
        tw.save(tw.room)
        tw.publish_state(public=time_changed)
        return type

    def on_tick(self, tw, t):
        """Sblocca gli enigmi il cui blocco è scaduto (non durante una pausa)."""
        if not tw.room or tw.room["data"].get("status") != "running":
            return None
        for p in tw.puzzles.values():
            d = p["data"]
            if d.get("status") == "frozen" and d.get("frozen_until") and t >= d["frozen_until"]:
                d.update({"status": "active", "frozen_until": None})
                tw.save(p)
                tw.publish_state()
