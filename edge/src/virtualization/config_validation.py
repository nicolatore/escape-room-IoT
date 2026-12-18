"""Controlli sul file di configurazione della stanza (F15, rombo "JSON valido?")."""
from collections import deque
from typing import Dict, List

KINDS = {"sequence", "code", "path", "simultaneous", "states"}
MOVES = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def maze_find(rows: List[str], ch: str):
    """Coordinate [x, y] della prima cella con il carattere ch."""
    for y, r in enumerate(rows):
        x = r.find(ch)
        if x >= 0:
            return [x, y]
    return None


def maze_distances(rows: List[str], start) -> Dict[tuple, int]:
    """Passi minimi da start a ogni cella raggiungibile (visita in ampiezza)."""
    dist = {tuple(start): 0}
    q = deque([tuple(start)])
    while q:
        x, y = q.popleft()
        for dx, dy in MOVES.values():
            n = (x + dx, y + dy)
            if 0 <= n[1] < len(rows) and 0 <= n[0] < len(rows[n[1]]) and rows[n[1]][n[0]] != "#" and n not in dist:
                dist[n] = dist[(x, y)] + 1
                q.append(n)
    return dist


def maze_errors(rows) -> List[str]:
    """E6: griglia rettangolare di '#' (muro), '.' (corridoio), una 'S' (partenza), una 'E' (uscita)."""
    if not (isinstance(rows, list) and len(rows) >= 3 and all(isinstance(r, str) for r in rows)):
        return ["solution.maze deve essere una lista di righe (stringhe)"]
    errors = []
    if len({len(r) for r in rows}) != 1:
        errors.append("le righe di solution.maze devono essere lunghe uguali")
    if set("".join(rows)) - set("#.SE"):
        errors.append("solution.maze può contenere solo # . S E")
    if "".join(rows).count("S") != 1 or "".join(rows).count("E") != 1:
        errors.append("solution.maze deve avere una sola S e una sola E")
    if not errors and tuple(maze_find(rows, "E")) not in maze_distances(rows, maze_find(rows, "S")):
        errors.append("in solution.maze l'uscita E non si raggiunge dalla partenza S")
    return errors


def validate_room_config(cfg: Dict) -> List[str]:
    errors: List[str] = []
    if not isinstance(cfg, dict):
        return ["Il file deve essere un oggetto JSON"]
    room = cfg.get("room")
    if not isinstance(room, dict):
        errors.append("Manca la sezione room")
    else:
        if not isinstance(room.get("name"), str) or not room.get("name"):
            errors.append("room.name mancante")
        if not isinstance(room.get("duration_s"), int) or room["duration_s"] <= 0:
            errors.append("room.duration_s deve essere un intero positivo")
        for key, lo, hi in (("time_delta_s", 1, 600), ("freeze_s", 1, 600),
                            ("max_interventions", 0, 100), ("simultaneity_ms", 10, 5000)):
            if key in room and not (isinstance(room[key], int) and lo <= room[key] <= hi):
                errors.append(f"room.{key} deve essere un intero tra {lo} e {hi}")

    nodes = cfg.get("nodes")
    node_sensors = {}
    if not isinstance(nodes, list) or not nodes:
        errors.append("Manca la lista nodes")
    else:
        for n in nodes:
            nid = n.get("id")
            if not nid:
                errors.append("Un nodo non ha id")
                continue
            if nid in node_sensors:
                errors.append(f"Nodo {nid} ripetuto")
            node_sensors[nid] = {s.get("sensor_id") for s in n.get("sensors", [])}

    puzzles = cfg.get("puzzles")
    if not isinstance(puzzles, list) or len(puzzles) != 7:
        errors.append("Servono esattamente 7 enigmi")
        return errors
    orders = sorted(p.get("order") for p in puzzles if isinstance(p.get("order"), int))
    if orders != list(range(1, 8)):
        errors.append("Gli ordini degli enigmi devono essere 1-7, ciascuno una volta")
    seen_sensors = set()
    for p in puzzles:
        pid = p.get("id", "?")
        kind = p.get("kind")
        if kind not in KINDS:
            errors.append(f"{pid}: tipo '{kind}' sconosciuto")
        if not p.get("name"):
            errors.append(f"{pid}: nome mancante")
        sensors = p.get("sensors") or []
        if not sensors:
            errors.append(f"{pid}: nessun sensore")
        for s in sensors:
            key = (s.get("node_id"), s.get("sensor_id"))
            if s.get("sensor_id") not in node_sensors.get(s.get("node_id"), set()):
                errors.append(f"{pid}: il sensore {key[1]} non esiste sul nodo {key[0]}")
            if key in seen_sensors:
                errors.append(f"{pid}: il sensore {key[1]} è già usato da un altro enigma")
            seen_sensors.add(key)
            if kind == "states" and "required_state" not in s:
                errors.append(f"{pid}: manca required_state per {key[1]}")
        sol = p.get("solution") or {}
        if kind == "sequence" and not (isinstance(sol.get("sequence"), list) and sol["sequence"]):
            errors.append(f"{pid}: solution.sequence mancante")
        if kind == "code":
            code = sol.get("code")
            if not (isinstance(code, str) and code.isdigit()):
                errors.append(f"{pid}: solution.code deve essere una stringa di cifre")
            if not sol.get("confirm_key"):
                errors.append(f"{pid}: solution.confirm_key mancante")
        if kind == "path":
            errors.extend(f"{pid}: {e}" for e in maze_errors(sol.get("maze")))
        if kind == "simultaneous" and len(sensors) != 2:
            errors.append(f"{pid}: servono esattamente due bottoni")
        for a in p.get("actuators", []):
            if a.get("node_id") not in node_sensors:
                errors.append(f"{pid}: l'attuatore {a.get('actuator_id')} punta a un nodo inesistente")
    return errors
