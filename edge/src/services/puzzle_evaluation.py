"""Servizio Valutazione enigmi: F2 fino al rombo "Esito?" e le condizioni F3-F7."""
from src.services.event_service import EventService
from src.virtualization.config_validation import MOVES, maze_find


def maze_position(p):
    """Posizione della sonda di E6: all'inizio è la cella S del labirinto."""
    pos = p["data"].get("pos")
    return tuple(pos) if pos else tuple(maze_find(p["profile"]["solution"]["maze"], "S"))


class PuzzleEvaluation(EventService):
    def on_puzzle_input(self, tw, puzzle_id, node_id, sensor_id, kind, value, t):
        room = tw.room["data"]
        p = tw.puzzles[puzzle_id]
        pd = p["data"]
        if p["profile"]["kind"] == "states":
            # lo stato dei sensori si registra sempre, anche a enigma non attivo
            pd.setdefault("sensor_states", {})[sensor_id] = value
            tw.save(p)
        if room.get("status") != "running" or pd.get("status") != "active":
            return "ignored"  # enigma non attivo, bloccato o già risolto: solo log
        method = getattr(self, f"_eval_{p['profile']['kind']}")
        outcome = method(tw, p, sensor_id, value, t)
        tw.save(p)
        if outcome == "error":
            # il display mostra "codice sbagliato" / "sequenza sbagliata"
            room["last_event"] = {"type": "error", "puzzle": puzzle_id, "t": t}
            tw.publish_state()
            tw.dispatch("puzzle_error", puzzle_id=puzzle_id, t=t)
        elif outcome == "solved":
            tw.dispatch("puzzle_solved", puzzle_id=puzzle_id, t=t)
        return outcome

    def on_puzzle_activated(self, tw, puzzle_id, t):
        """Un enigma a stati può essere già risolto quando si attiva."""
        p = tw.puzzles[puzzle_id]
        if p["profile"]["kind"] == "states" and self._all_states_ok(p):
            tw.dispatch("puzzle_solved", puzzle_id=puzzle_id, t=t)
            return "solved"
        return None

    # F3 · E1: sequenza di tag
    def _eval_sequence(self, tw, p, sensor_id, value, t):
        seq = [str(x) for x in p["profile"]["solution"]["sequence"]]
        buf = p["data"].setdefault("buffer", [])
        buf.append(str(value))
        if len(buf) < len(seq):
            return "waiting"
        ok = buf[-len(seq):] == seq
        p["data"]["buffer"] = []
        return "solved" if ok else "error"

    # F4 · E4: codice con il telecomando
    def _eval_code(self, tw, p, sensor_id, value, t):
        sol = p["profile"]["solution"]
        code, confirm = str(sol["code"]), str(sol["confirm_key"])
        buf = p["data"].setdefault("buffer", [])
        key = str(value)
        if key == confirm:
            ok = "".join(buf) == code
            p["data"]["buffer"] = []
            return "solved" if ok else "error"
        if key.isdigit() and len(key) == 1:
            if len(buf) < len(code):
                buf.append(key)
                tw.publish_state()  # le cifre compaiono subito sul display
            return "waiting"
        return "ignored"

    # F5 · E6: labirinto con il joystick. La sonda va libera in ogni direzione;
    # contro un muro resta ferma (nessun errore, nessun ritorno all'inizio).
    def _eval_path(self, tw, p, sensor_id, value, t):
        rows = p["profile"]["solution"]["maze"]
        d = MOVES.get(str(value))
        if d is None:
            return "ignored"
        pd = p["data"]
        x, y = maze_position(p)
        nx, ny = x + d[0], y + d[1]
        if not (0 <= ny < len(rows) and 0 <= nx < len(rows[ny])) or rows[ny][nx] == "#":
            # muro: la sonda resta ferma, ma il display lo fa vedere (e il GM vede la mossa)
            pd["last_move"] = {"dir": str(value), "wall": True, "t": t}
            tw.publish_state()
            return "waiting"
        pd["last_move"] = {"dir": str(value), "wall": False, "t": t}
        pd["pos"] = [nx, ny]
        visited = pd.setdefault("visited", [])
        idx = ny * len(rows[0]) + nx
        if idx not in visited:
            visited.append(idx)
        if rows[ny][nx] == "E":
            return "solved"
        tw.publish_state()
        return "waiting"

    # F6 · E7: due bottoni entro la finestra di simultaneità
    def _eval_simultaneous(self, tw, p, sensor_id, value, t):
        if not _truthy(value):
            return "waiting"  # conta solo la pressione, non il rilascio
        presses = p["data"].setdefault("last_press", {})
        presses[sensor_id] = t
        window = tw.room["profile"]["simultaneity_ms"] / 1000.0
        for other in p["profile"]["sensors"]:
            oid = other["sensor_id"]
            if oid != sensor_id and oid in presses and abs(t - presses[oid]) <= window:
                return "solved"
        return "waiting"

    # F7 · E2, E3, E5: tutti i sensori nello stato richiesto
    def _eval_states(self, tw, p, sensor_id, value, t):
        return "solved" if self._all_states_ok(p) else "waiting"

    @staticmethod
    def _all_states_ok(p):
        states = p["data"].get("sensor_states", {})
        return all(str(states.get(s["sensor_id"])) == str(s["required_state"])
                   for s in p["profile"]["sensors"])


def _truthy(v):
    return v in (1, True, "1", "pressed", "on", "true")
