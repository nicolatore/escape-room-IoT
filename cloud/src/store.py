"""Database del cloud (MongoDB): spettatori, interventi, riassunti delle partite."""
import datetime
import re
import statistics
import uuid
from typing import Dict, List, Optional

from pymongo import ReturnDocument

TITLE = re.compile(r"^(E\d+)\s*·\s*(.+)$")


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class CloudStore:
    def __init__(self, db):
        self.db = db

    # --- spettatori (F12) ---------------------------------------------------

    def join(self, match_id: str, nickname: str) -> Dict:
        """Entra nella partita. Lo stesso nickname nella stessa partita ritrova il suo
        contatore: chi perde il cookie non riparte da zero interventi."""
        key = nickname.strip().casefold()
        doc = self.db.spectators.find_one({"match_id": match_id, "key": key})
        if doc:
            return doc
        doc = {"_id": "s-" + uuid.uuid4().hex[:10], "match_id": match_id, "key": key,
               "nickname": nickname.strip(), "used": 0, "joined_at": _now()}
        self.db.spectators.insert_one(doc)
        return doc

    def spectator(self, spectator_id: str) -> Optional[Dict]:
        return self.db.spectators.find_one({"_id": spectator_id})

    def use_intervention(self, spectator_id: str, max_interventions: int) -> Optional[Dict]:
        """Conta +1 solo se ne restano: un'unica operazione atomica sul DB, così due
        tocchi veloci sul telefono non superano il limite."""
        return self.db.spectators.find_one_and_update(
            {"_id": spectator_id, "used": {"$lt": max_interventions}},
            {"$inc": {"used": 1}}, return_document=ReturnDocument.AFTER)

    def log_intervention(self, doc: Dict) -> None:
        self.db.interventions.insert_one({**doc, "at": _now()})

    # --- statistiche (FR11) ---------------------------------------------------

    def save_summary(self, summary: Dict) -> None:
        """game/summary arriva con QoS 1: può arrivare due volte, quindi upsert per match_id."""
        if not summary.get("match_id"):
            return
        self.db.matches.update_one({"_id": summary["match_id"]},
                                   {"$set": {**summary, "received_at": _now()}}, upsert=True)

    def clear_history(self, keep_match: Optional[str] = None) -> int:
        """Cancella lo storico delle partite (comando del game master): riassunti,
        interventi e spettatori. Quelli della partita aperta restano, così chi sta
        guardando non perde il conto dei suoi interventi."""
        keep = {"match_id": {"$ne": keep_match}} if keep_match else {}
        deleted = self.db.matches.delete_many({"_id": {"$ne": keep_match}} if keep_match else {}).deleted_count
        self.db.interventions.delete_many(keep)
        self.db.spectators.delete_many(keep)
        return deleted

    def learn_puzzle_name(self, title: Optional[str]) -> None:
        m = TITLE.match(title or "")
        if m:
            self.db.puzzle_names.update_one({"_id": m.group(1)}, {"$set": {"name": m.group(2)}}, upsert=True)

    def stats(self) -> Dict:
        matches: List[Dict] = list(self.db.matches.find({"result": {"$in": ["won", "lost", "emergency"]}}))
        names = {d["_id"]: d["name"] for d in self.db.puzzle_names.find()}
        won = [m for m in matches if m["result"] == "won"]

        def hints(m):
            return sum(p.get("hints", 0) for p in m.get("puzzles", []))

        def row(m):
            return {"team": m.get("team") or "Senza nome", "result": m["result"],
                    "total_s": m.get("total_s"), "hints": hints(m),
                    "interventions": m.get("interventions", 0),
                    "date": m.get("received_at").isoformat() if m.get("received_at") else None}

        puzzles = {}
        for m in matches:
            for p in m.get("puzzles", []):
                x = puzzles.setdefault(p["id"], {"times": [], "hints": [], "played": 0, "solved": 0})
                x["played"] += 1
                x["hints"].append(p.get("hints", 0))
                if p.get("solved") and p.get("time_s") is not None:
                    x["solved"] += 1
                    x["times"].append(p["time_s"])
        per_puzzle = [{
            "id": pid, "name": names.get(pid, pid),
            "avg_time_s": round(statistics.mean(x["times"]), 1) if x["times"] else None,
            "avg_hints": round(statistics.mean(x["hints"]), 2) if x["hints"] else 0,
            "solve_rate": round(x["solved"] / x["played"], 2) if x["played"] else 0,
        } for pid, x in sorted(puzzles.items(), key=lambda kv: int(kv[0][1:]) if kv[0][1:].isdigit() else 99)]

        recent = sorted(matches, key=lambda m: m["received_at"].timestamp() if m.get("received_at") else 0,
                        reverse=True)[:10]
        return {
            "matches": len(matches),
            "won": len(won),
            "win_rate": round(len(won) / len(matches), 2) if matches else 0,
            "avg_win_s": round(statistics.mean(m["total_s"] for m in won), 1) if won else None,
            "leaderboard": [row(m) for m in sorted(won, key=lambda m: (m.get("total_s") or 1e9, hints(m)))[:10]],
            "puzzles": per_puzzle,
            "recent": [row(m) for m in recent],
        }
