"""Test del DT "Escape room" con MongoDB finto (mongomock), orologio finto e MQTT registrato."""
import copy
import json
import os

import mongomock
import pytest

from src.application.mqtt_gateway import route
from src.application.runtime import build_twin
from src.digital_twin.escape_room import GameError
from src.services.database_service import DatabaseService
from src.virtualization.config_validation import MOVES, maze_distances, maze_find, validate_room_config
from src.virtualization.digital_replica.schema_registry import SchemaRegistry

CONFIG = os.path.join(os.path.dirname(__file__), "..", "config", "room_config.json")


def maze_rows():
    with open(CONFIG, encoding="utf-8") as f:
        return next(p for p in json.load(f)["puzzles"] if p["id"] == "E6")["solution"]["maze"]


def maze_solution(rows):
    """Mosse più brevi dalla S alla E: si segue la distanza dall'uscita che scende."""
    dist = maze_distances(rows, maze_find(rows, "E"))
    x, y = maze_find(rows, "S")
    moves = []
    while dist[(x, y)]:
        name, (dx, dy) = next((m, d) for m, d in MOVES.items() if dist.get((x + d[0], y + d[1])) == dist[(x, y)] - 1)
        moves.append(name)
        x, y = x + dx, y + dy
    return moves


class FakeClock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def advance(self, s):
        self.t += s


class Recorder:
    def __init__(self):
        self.msgs = []

    def publish(self, topic, payload, retain=False, qos=0):
        self.msgs.append((topic, json.loads(json.dumps(payload, default=str)), retain))

    def last(self, topic):
        for t, p, _ in reversed(self.msgs):
            if t == topic:
                return p
        return None

    def all(self, topic):
        return [p for t, p, _ in self.msgs if t == topic]


@pytest.fixture
def cfg():
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def env(cfg):
    reg = SchemaRegistry()
    db = DatabaseService("mongodb://test", "test_db", reg, client_factory=mongomock.MongoClient)
    db.connect()
    pub, clock = Recorder(), FakeClock()
    twin, ctrl = build_twin(db, pub, clock, reg)
    twin.load_config(cfg)
    seq = {"N1": 0, "N2": 0}

    def ev(node, kind, sensor=None, value=None, **extra):
        seq[node] += 1
        msg = {"seq": seq[node], "type": kind, **extra}
        if sensor:
            msg.update(sensor=sensor, value=value)
        return route(twin, ctrl, f"node/{node}/event", msg)

    def tick(s=0.5):
        clock.advance(s)
        with twin.lock:
            twin.dispatch("tick", t=clock.now())

    class E:
        pass
    e = E()
    e.twin, e.ctrl, e.pub, e.clock, e.db, e.ev, e.tick = twin, ctrl, pub, clock, db, ev, tick
    e.start = lambda team="Squadra": twin.dispatch("gm_start", team=team)
    return e


def solve_all(e, upto=7):
    steps = {
        1: lambda: [e.ev("N1", "input", "rfid_1", u) for u in ("2ACCD380", "B9A16CE5")],
        2: lambda: e.ev("N2", "action", "flame_1", 1),
        3: lambda: e.ev("N1", "action", "tilt_1", "down"),
        4: lambda: [e.ev("N2", "input", "ir_1", k) for k in ("1", "8", "8", "3", "OK")],
        5: lambda: (e.ev("N2", "action", "hall_1", 1), e.ev("N2", "action", "hall_2", 1)),
        6: lambda: [e.ev("N2", "action", "joystick", m) for m in maze_solution(maze_rows())],
        7: lambda: (e.ev("N1", "action", "btn_a", 1), e.clock.advance(0.1), e.ev("N2", "action", "btn_b", 1)),
    }
    for i in range(1, upto + 1):
        e.clock.advance(30)
        steps[i]()


def test_config_valid(cfg):
    assert validate_room_config(cfg) == []


def test_config_errors(cfg):
    bad = copy.deepcopy(cfg)
    bad["puzzles"][3]["solution"]["code"] = "abc"
    bad["puzzles"][0]["sensors"][0]["sensor_id"] = "non_esiste"
    errs = validate_room_config(bad)
    assert any("E4" in x for x in errs) and any("non_esiste" in x for x in errs)


def test_full_game_won(env):
    env.start()
    assert env.twin.room["data"]["current"] == 1
    solve_all(env)
    room = env.twin.room["data"]
    assert room["status"] == "won" and room["solved"] == [1, 2, 3, 4, 5, 6, 7]
    summary = env.pub.last("game/summary")
    assert summary["result"] == "won" and len(summary["puzzles"]) == 7
    assert all(p["solved"] for p in summary["puzzles"])
    assert env.pub.last("fx/cmd")["effect"] == "victory"
    assert env.db.find_docs("matches")[0]["result"] == "won"
    # E1 apre la scatola, E2 accende il LED rosso
    cmds = env.pub.all("node/N1/cmd") + env.pub.all("node/N2/cmd")
    assert any(c["action"] == "unlock" and c["target"] == "servo_1" for c in cmds)
    assert any(c["action"] == "set" and c.get("value") == "red" for c in cmds)
    # il codice di E4 non compare mai sul display: si ricava dall'indovinello
    assert "1883" not in json.dumps(env.pub.last("game/state"))


def test_public_state_hides_solutions(env):
    env.start()
    solve_all(env, upto=3)
    env.ev("N2", "input", "ir_1", "4")
    public = env.pub.last("game/public")
    assert set(public) == {"match_id", "status", "solved", "current", "title", "remaining_s"}
    assert public["solved"] == [1, 2, 3] and public["current"] == 4
    assert env.pub.last("game/state")["input"] == "4"


def test_inactive_puzzle_ignored(env):
    env.start()
    assert env.ev("N2", "input", "ir_1", "4") is not None
    assert env.twin.puzzles["E4"]["data"]["buffer"] == []


def test_duplicate_seq_dropped(env):
    env.start()
    msg = {"seq": 99, "type": "input", "sensor": "rfid_1", "value": "2ACCD380"}
    assert route(env.twin, env.ctrl, "node/N1/event", msg) == "forwarded"
    assert route(env.twin, env.ctrl, "node/N1/event", msg) == "duplicate"
    assert env.twin.puzzles["E1"]["data"]["buffer"] == ["2ACCD380"]


def test_bruteforce_alert_after_five_errors_in_20s(env):
    env.start()
    for i in range(4):
        env.ev("N1", "input", "rfid_1", "X"); env.ev("N1", "input", "rfid_1", "Y")
        env.clock.advance(3)
    assert env.pub.last("game/alert") is None
    env.ev("N1", "input", "rfid_1", "X"); env.ev("N1", "input", "rfid_1", "Y")
    a = env.pub.last("game/alert")
    assert a["type"] == "brute_force" and a["puzzle"] == "E1"
    assert env.twin.puzzles["E1"]["data"]["errors"] == []


def test_slow_errors_no_alert(env):
    env.start()
    for i in range(6):
        for u in ("X", "Y"):
            env.ev("N1", "input", "rfid_1", u)
        env.clock.advance(6)
    assert env.pub.last("game/alert") is None


def test_wrong_code_counts_as_error(env):
    env.start()
    solve_all(env, upto=3)
    for k in ("1", "1", "1", "1", "OK"):
        env.ev("N2", "input", "ir_1", k)
    assert len(env.twin.puzzles["E4"]["data"]["errors"]) == 1
    assert env.twin.room["data"]["current"] == 4


def test_simultaneous_window(env):
    env.start()
    solve_all(env, upto=6)
    env.ev("N1", "action", "btn_a", 1)
    env.clock.advance(0.5)  # oltre i 300 ms
    env.ev("N2", "action", "btn_b", 1)
    assert env.twin.room["data"]["status"] == "running"
    env.clock.advance(0.2)
    env.ev("N1", "action", "btn_a", 1)
    assert env.twin.room["data"]["status"] == "won"


def test_maze_free_moves_and_walls(env):
    env.start()
    solve_all(env, upto=5)
    rows = maze_rows()
    sx, sy = maze_find(rows, "S")
    e6 = env.twin.puzzles["E6"]["data"]
    back = {"up": "down", "down": "up", "left": "right", "right": "left"}
    free = next(m for m, (dx, dy) in MOVES.items() if rows[sy + dy][sx + dx] != "#")
    wall = next(m for m, (dx, dy) in MOVES.items() if rows[sy + dy][sx + dx] == "#")
    env.ev("N2", "action", "joystick", wall)      # contro il muro la sonda resta ferma
    assert not e6.get("pos")
    assert env.pub.last("game/state")["maze_last"]["wall"] is True   # ma il display lo sa
    env.ev("N2", "action", "joystick", free)
    dx, dy = MOVES[free]
    assert e6["pos"] == [sx + dx, sy + dy]
    env.ev("N2", "action", "joystick", back[free])  # e può tornare indietro: nessun percorso obbligato
    assert e6["pos"] == [sx, sy]
    assert env.twin.puzzles["E6"]["data"]["status"] == "active"
    s = env.pub.last("game/state")
    assert s["maze_pos"] == [sx, sy] and len(s["maze_visited"]) == 2
    assert s["maze_last"]["wall"] is False and s["maze_last"]["dir"] == back[free]
    assert s["maze_left"] == len(maze_solution(rows))


def test_maze_config_errors(cfg):
    e6 = next(p for p in cfg["puzzles"] if p["id"] == "E6")
    e6["solution"]["maze"] = ["#####", "#S#E#", "#####"]   # uscita chiusa
    assert any("non si raggiunge" in e for e in validate_room_config(cfg))
    e6["solution"]["maze"] = ["####", "#S.E#", "####"]
    assert any("lunghe uguali" in e for e in validate_room_config(cfg))


def test_state_puzzle_already_in_place(env):
    env.start()
    # calamite messe al loro posto mentre E5 non è ancora attivo
    env.ev("N2", "action", "hall_1", 1)
    env.ev("N2", "action", "hall_2", 1)
    solve_all(env, upto=4)
    assert env.twin.puzzles["E5"]["data"]["status"] == "solved"
    assert env.twin.room["data"]["current"] == 6


def test_time_up_and_auto_hint(env):
    env.start()
    env.tick(299)
    assert env.twin.room["data"]["hints"] == []
    env.tick(2)  # oltre i 300 s di default
    hints = env.twin.room["data"]["hints"]
    assert len(hints) == 1 and hints[0]["source"] == "auto"
    env.tick(400)
    assert len(env.twin.room["data"]["hints"]) == 1  # al massimo uno per enigma
    env.tick(3600)
    assert env.twin.room["data"]["status"] == "lost"
    assert env.pub.last("game/summary")["result"] == "lost"


def test_interventions(env):
    env.start()
    end = env.twin.room["data"]["end_at"]
    r = env.twin.dispatch("spectator_intervention", intervention_id="i-1", type="time", spectator="s1", delta_s=-20)
    assert r == ["time"] and env.twin.room["data"]["end_at"] == end - 20
    assert env.twin.dispatch("spectator_intervention", intervention_id="i-1", type="time", delta_s=-20) == ["duplicate"]
    env.twin.dispatch("spectator_intervention", intervention_id="i-2", type="time", delta_s=500)
    assert env.twin.room["data"]["end_at"] == end  # limitato a ±20 s
    env.twin.dispatch("spectator_intervention", intervention_id="i-3", type="freeze")
    assert env.twin.puzzles["E1"]["data"]["status"] == "frozen"
    env.ev("N1", "input", "rfid_1", "2ACCD380")
    assert env.twin.puzzles["E1"]["data"]["buffer"] == []  # ignorato durante il blocco
    env.tick(11)
    assert env.twin.puzzles["E1"]["data"]["status"] == "active"
    env.twin.dispatch("spectator_intervention", intervention_id="i-4", type="disturb")
    assert env.pub.last("fx/cmd")["effect"] == "disturb"


def test_gm_commands(env):
    with pytest.raises(GameError):
        env.twin.dispatch("gm_hint", text="ciao")
    env.start()
    with pytest.raises(GameError):
        env.start()
    env.twin.dispatch("gm_hint", text="Guardate sotto il tavolo")
    assert env.twin.room["data"]["hints"][-1] == {"source": "gm", "puzzle": "E1", "text": "Guardate sotto il tavolo"}
    env.twin.dispatch("gm_unlock")
    assert env.twin.room["data"]["current"] == 2
    with pytest.raises(GameError):
        env.twin.load_config(json.load(open(CONFIG, encoding="utf-8")))  # non a partita in corso
    env.twin.dispatch("gm_reset")
    assert env.twin.room["data"]["status"] == "idle"
    assert all(p["data"]["status"] == "locked" for p in env.twin.puzzles.values())


def test_emergency_ends_game(env):
    env.start()
    env.ev("N1", "emergency")
    assert env.twin.room["data"]["status"] == "emergency"
    assert env.pub.last("game/alert")["level"] == "critical" or any(
        a["type"] == "emergency" for a in env.pub.all("game/alert"))
    assert env.pub.last("game/summary")["result"] == "emergency"


def test_ack_retry_then_alert(env):
    env.start()
    solve_all(env, upto=1)
    pending = env.twin.nodes["N1"]["data"]["pending_cmds"]
    unlock = [c for c in pending if c["action"] == "unlock"][0]
    for c in list(pending):
        if c["cmd_id"] != unlock["cmd_id"]:
            env.ev("N1", "ack", cmd_id=c["cmd_id"])
    n_before = len([m for m in env.pub.all("node/N1/cmd") if m["cmd_id"] == unlock["cmd_id"]])
    env.tick(1.1); env.tick(1.1)
    n_after = len([m for m in env.pub.all("node/N1/cmd") if m["cmd_id"] == unlock["cmd_id"]])
    assert n_after == n_before + 2  # due reinvii con lo stesso cmd_id
    env.tick(1.1)
    assert env.pub.last("game/alert")["type"] == "command_failed"
    assert env.twin.nodes["N1"]["data"]["pending_cmds"] == []


def test_ack_clears_pending(env):
    env.start()
    for c in list(env.twin.nodes["N2"]["data"]["pending_cmds"]):
        env.ev("N2", "ack", cmd_id=c["cmd_id"])
    assert env.twin.nodes["N2"]["data"]["pending_cmds"] == []


def test_node_offline_and_back(env):
    route(env.twin, env.ctrl, "node/N1/status", {"online": True, "battery": None})
    env.start()
    solve_all(env, upto=1)  # servo aperto
    route(env.twin, env.ctrl, "node/N1/status", {"online": False})
    assert env.pub.last("game/alert")["type"] == "node_offline"
    n = len(env.pub.all("node/N1/cmd"))
    route(env.twin, env.ctrl, "node/N1/status", {"online": True, "battery": None})
    resent = env.pub.all("node/N1/cmd")[n:]
    assert any(c["action"] == "unlock" and c["target"] == "servo_1" for c in resent)
    # dopo il riavvio il seq riparte da 1 e non viene scambiato per un duplicato
    assert route(env.twin, env.ctrl, "node/N1/event", {"seq": 1, "type": "action", "sensor": "tilt_1", "value": "down"}) == "forwarded"


def test_battery_alert_once(env):
    route(env.twin, env.ctrl, "node/N2/status", {"online": True, "battery": 80})
    route(env.twin, env.ctrl, "node/N2/status", {"online": True, "battery": 15})
    route(env.twin, env.ctrl, "node/N2/status", {"online": True, "battery": 14})
    assert [a["type"] for a in env.pub.all("game/alert")] == ["battery_low"]


def test_tamper_alert(env):
    env.ev("N1", "tamper", sensor="box_lid")
    assert env.pub.last("game/alert")["type"] == "tamper"


def test_drs_persisted(env):
    env.start()
    solve_all(env, upto=2)
    stored = env.db.find_docs("puzzle_collection", {"_id": "E2"})[0]
    assert stored["data"]["status"] == "solved"
    assert env.db.find_docs("room_collection")[0]["data"]["current"] == 3
    assert len(env.twin.digital_replicas) == 10


# --- dati per le interfacce ---------------------------------------------------

def test_display_state_fields(env):
    env.start()
    s = env.pub.last("game/state")
    assert s["puzzle_id"] == "E1" and s["duration_s"] == 3600 and s["puzzles_total"] == 7
    solve_all(env, upto=5)
    s = env.pub.last("game/state")
    assert s["puzzle_id"] == "E6" and s["maze"] == maze_rows()
    assert s["maze_pos"] == maze_find(maze_rows(), "S")
    first = maze_solution(maze_rows())[0]
    env.ev("N2", "action", "joystick", first)
    sx, sy = maze_find(maze_rows(), "S")
    assert env.pub.last("game/state")["maze_pos"] == [sx + MOVES[first][0], sy + MOVES[first][1]]


def test_wrong_code_sets_error_event(env):
    env.start()
    solve_all(env, upto=3)
    for k in ("1", "1", "1", "1", "OK"):
        env.ev("N2", "input", "ir_1", k)
    s = env.pub.last("game/state")
    assert s["last_event"]["type"] == "error" and s["last_event"]["puzzle"] == "E4"
    assert s["input"] == ""


def test_elapsed_after_win(env):
    env.start()
    solve_all(env)
    assert env.pub.last("game/state")["elapsed_s"] == 210


def test_republish_retained_on_connect(env):
    env.pub.msgs.clear()
    env.twin.republish_retained()
    retained = {t for t, _, r in env.pub.msgs if r}
    assert {"game/state", "game/public", "node/N1/config", "node/N2/config"} <= retained


# --- cloud: codice degli spettatori -------------------------------------------

def test_access_code_published_apart_from_public(env):
    env.start()
    acc = env.pub.last("game/access")
    state = env.pub.last("game/state")
    assert acc["match_id"] == state["match_id"] and len(acc["code"]) == 5
    assert acc["max_interventions"] == 3 and state["access_code"] == acc["code"]
    assert "code" not in env.pub.last("game/public") and "access_code" not in env.pub.last("game/public")
    env.twin.dispatch("gm_reset")
    assert env.pub.last("game/access")["code"] is None


def test_intervention_text_uses_spectator_name(env):
    env.start()
    env.twin.dispatch("spectator_intervention", intervention_id="i-1", type="time", spectator="Giulia", delta_s=20)
    assert env.pub.last("game/state")["last_event"]["text"] == "L'Osservatore Giulia ha rallentato il Protocollo Eclissi: +20 s"


def test_cmd_id_has_session_prefix(env):
    # i nodi scartano i cmd_id già visti: dopo un riavvio dell'edge gli id non devono
    # ripartire uguali, quindi portano un prefisso casuale scelto all'avvio
    import re
    env.start()
    cmds = env.pub.all("node/N1/cmd")
    assert cmds and all(re.fullmatch(r"c-[0-9a-f]{4}-\d{4}", c["cmd_id"]) for c in cmds)


# --- pausa quando un nodo va offline --------------------------------------------

def _online(env, *nodes):
    for n in nodes:
        route(env.twin, env.ctrl, f"node/{n}/status", {"online": True, "battery": None})


def _offline(env, node):
    route(env.twin, env.ctrl, f"node/{node}/status", {"online": False})


def test_offline_pauses_and_resumes_from_same_point(env):
    _online(env, "N1", "N2")
    env.start()
    solve_all(env, upto=2)                      # E3 attivo
    room = env.twin.room["data"]
    remaining = env.twin.remaining_s()
    activated = env.twin.puzzles["E3"]["data"]["activated_at"]
    _offline(env, "N1")
    assert room["status"] == "paused"
    assert env.pub.last("game/state")["status"] == "paused"
    assert env.pub.last("game/state")["pause_reason"] == "N1 offline"
    for _ in range(240):                         # 2 minuti di pausa: il tempo non scorre
        env.tick(0.5)
    assert env.twin.remaining_s() == remaining
    assert room["status"] == "paused"            # niente fine tempo né indizi durante la pausa
    _online(env, "N1")
    assert room["status"] == "running" and room["current"] == 3
    assert env.twin.remaining_s() == remaining
    assert env.twin.puzzles["E3"]["data"]["activated_at"] == activated + 120
    env.ev("N1", "action", "tilt_1", "down")     # si riprende esattamente da E3
    assert room["current"] == 4


def test_pause_waits_for_every_node(env):
    _online(env, "N1", "N2")
    env.start()
    _offline(env, "N1"); _offline(env, "N2")
    _online(env, "N1")
    assert env.twin.room["data"]["status"] == "paused"
    assert env.twin.room["data"]["pause_reason"] == "N2 offline"
    _online(env, "N2")
    assert env.twin.room["data"]["status"] == "running"


def test_events_during_pause_ignored_but_states_kept(env):
    _online(env, "N1", "N2")
    env.start()
    solve_all(env, upto=4)                       # E5 attivo
    _offline(env, "N1")
    env.ev("N2", "action", "hall_1", 1)
    env.ev("N2", "action", "hall_2", 1)
    assert env.twin.room["data"]["current"] == 5   # in pausa non si risolve niente
    _online(env, "N1")
    assert env.twin.room["data"]["current"] == 6   # ma alla ripresa le calamite sono a posto


def test_paused_time_not_counted_in_summary(env):
    _online(env, "N1", "N2")
    env.start()
    _offline(env, "N2"); env.clock.advance(100); _online(env, "N2")
    solve_all(env)
    s = env.pub.last("game/summary")
    assert s["result"] == "won"
    assert s["total_s"] == 7 * 30 + 0.1          # i 100 s di pausa non contano


def test_no_interventions_or_start_while_paused(env):
    _online(env, "N1", "N2")
    env.start()
    _offline(env, "N1")
    assert env.twin.dispatch("spectator_intervention", intervention_id="i1", type="time", delta_s=20) == ["ignored"]
    with pytest.raises(GameError):
        env.start()


def test_emergency_from_both_nodes_ends_game(env):
    _online(env, "N1", "N2")
    env.start()
    env.ev("N2", "emergency")
    assert env.twin.room["data"]["status"] == "paused"   # una sola segnalazione: in verifica
    env.ev("N1", "emergency")
    assert env.twin.room["data"]["status"] == "emergency"


def test_single_report_is_a_stall_not_an_emergency(env):
    # N2 vede la linea del pulsante scendere: per l'edge vuol dire "N1 spento"
    _online(env, "N1", "N2")
    env.start()
    env.ev("N2", "emergency")
    room = env.twin.room["data"]
    assert room["status"] == "paused"
    st = env.pub.last("game/state")
    assert st["pause_nodes"] == ["N1"] and st["pause_reason"] == "N1 offline"
    assert not any(a["type"] == "emergency" for a in env.pub.all("game/alert"))
    # N1 resta vivo per 15 s senza riavviarsi: era un disturbo, si riprende e N2 si ripristina
    n = len(env.pub.all("node/N2/cmd"))
    for _ in range(32):
        env.tick(0.5)
    assert room["status"] == "running"
    assert env.pub.all("node/N2/cmd")[n]["action"] == "reset"

def test_powered_off_node_is_not_an_emergency(env):
    _online(env, "N1", "N2")
    env.start()
    solve_all(env, upto=2)                       # E2 risolto: LED rosso su N2
    env.ev("N2", "emergency")                    # N1 si spegne: la linea del pulsante scende
    env.tick(5)
    _offline(env, "N1")                          # il LWT di N1 arriva qualche secondo dopo
    room = env.twin.room["data"]
    assert room["status"] == "paused"
    assert env.pub.last("game/alert")["type"] in ("emergency_cancelled", "node_offline")
    env.tick(30)
    assert room["status"] == "paused"            # niente fine partita per l'emergenza
    n = len(env.pub.all("node/N2/cmd"))
    _online(env, "N1")
    assert room["status"] == "running" and room["current"] == 3
    cmds = env.pub.all("node/N2/cmd")[n:]
    assert cmds[0]["action"] == "reset"          # N2 esce dall'emergenza...
    assert any(c["action"] == "set" and c["value"] == "red" for c in cmds[1:])  # ...e rimette il LED


def test_fast_restart_without_offline_is_not_an_emergency(env):
    # N1 si riavvia in 2-3 s: il broker non fa in tempo a mandare il suo "offline",
    # ma intanto N2 ha visto la linea del pulsante scendere
    _online(env, "N1", "N2")
    env.start()
    solve_all(env, upto=2)                       # servo aperto (E1), LED rosso (E2)
    room = env.twin.room["data"]
    env.ev("N2", "emergency")
    assert room["status"] == "paused"
    env.tick(3)
    n1, n2 = len(env.pub.all("node/N1/cmd")), len(env.pub.all("node/N2/cmd"))
    _online(env, "N1")                           # N1 di nuovo collegato, senza offline prima
    assert room["status"] == "running" and room["current"] == 3
    assert room["pending_emergency"] is None
    assert not any(a["type"] == "emergency" for a in env.pub.all("game/alert"))
    c2 = env.pub.all("node/N2/cmd")[n2:]
    assert c2[0]["action"] == "reset"
    assert any(c["action"] == "set" and c["value"] == "red" for c in c2[1:])
    c1 = env.pub.all("node/N1/cmd")[n1:]
    assert any(c["action"] == "unlock" and c["target"] == "servo_1" for c in c1)  # servo riaperto
    for _ in range(40):
        env.tick(0.5)
    assert room["status"] == "running"           # nessuna fine partita dopo i 15 s


def test_restart_resends_actuators_even_if_never_offline(env):
    _online(env, "N1", "N2")
    env.start()
    solve_all(env, upto=1)
    n = len(env.pub.all("node/N1/cmd"))
    _online(env, "N1")
    assert any(c["action"] == "unlock" for c in env.pub.all("node/N1/cmd")[n:])


# --- emergenza dalle interfacce -----------------------------------------------

def test_gm_emergency_ends_game_for_good(env):
    _online(env, "N1", "N2")
    env.start("Squadra Blu")
    solve_all(env, upto=2)
    n = len(env.pub.all("node/N1/cmd"))
    assert env.twin.dispatch("gm_emergency", t=env.clock.now()) == ["emergency"]
    room = env.twin.room["data"]
    assert room["status"] == "emergency" and room["emergency_by"] == "Game master"
    assert env.pub.last("game/state")["emergency_by"] == "Game master"
    alert = [a for a in env.pub.all("game/alert") if a["type"] == "emergency"][-1]
    assert alert["level"] == "critical" and "Game master" in alert["detail"]
    assert any(c["action"] == "unlock" for c in env.pub.all("node/N1/cmd")[n:])   # scatola aperta
    # nessuna ripresa: né il riavvio di un nodo né il tempo la fanno ripartire
    _offline(env, "N1"); _online(env, "N1")
    for _ in range(40):
        env.tick(0.5)
    assert room["status"] == "emergency"


def test_player_emergency_names_the_team(env):
    env.start("Squadra Blu")
    env.twin.dispatch("player_emergency", t=env.clock.now())
    assert env.twin.room["data"]["emergency_by"] == "Squadra Blu"
    assert "Squadra Blu" in [a for a in env.pub.all("game/alert") if a["type"] == "emergency"][-1]["detail"]


def test_player_emergency_without_team_name(env):
    env.start("")
    env.twin.dispatch("player_emergency", t=env.clock.now())
    assert env.twin.room["data"]["emergency_by"] == "giocatori"


def test_emergency_during_stall_ends_game(env):
    _online(env, "N1", "N2")
    env.start()
    _offline(env, "N2")
    env.twin.dispatch("gm_emergency", t=env.clock.now())
    assert env.twin.room["data"]["status"] == "emergency"
    _online(env, "N2")
    assert env.twin.room["data"]["status"] == "emergency"


def test_clear_history(env):
    env.start()
    solve_all(env)
    assert len(env.db.find_docs("matches")) == 1
    deleted = env.twin.clear_history()
    assert deleted == 1 and env.db.find_docs("matches") == []
    assert env.pub.last("game/history/clear") is not None
