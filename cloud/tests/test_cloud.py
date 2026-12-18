"""Test del cloud con MongoDB finto (mongomock) e MQTT registrato."""
import os
import sys

import mongomock
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import create_app  # noqa: E402
from src.live import LiveRoom  # noqa: E402
from src.mqtt_link import route  # noqa: E402
from src.store import CloudStore  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    clock = FakeClock()
    live = LiveRoom(7, clock=clock)
    store = CloudStore(mongomock.MongoClient()["test"])
    sent = []
    app = create_app({"secret_key": "test"}, store, live, sent.append)

    class E:
        pass
    e = E()
    e.live, e.store, e.sent, e.clock, e.app = live, store, sent, clock, app
    e.msg = lambda topic, payload: route(live, store, topic, payload)
    e.client = app.test_client
    return e


def start_match(e, match="m-1", code="ABCDE"):
    e.msg("game/access", {"match_id": match, "code": code, "max_interventions": 3, "time_delta_s": 20, "freeze_s": 10})
    e.msg("game/public", {"match_id": match, "status": "running", "solved": [], "current": 1,
                          "title": "E1 · Tag colorati", "remaining_s": 3600})


def test_public_view_has_no_code(env):
    start_match(env)
    data = env.client().get("/api/live").get_json()
    assert data["status"] == "running" and data["title"] == "E1 · Tag colorati"
    assert "ABCDE" not in str(data)


def test_remaining_runs_on_cloud(env):
    start_match(env)
    env.clock.t += 30
    assert env.client().get("/api/live").get_json()["remaining_s"] == 3570


def test_join_requires_right_code(env):
    c = env.client()
    assert c.post("/api/join", json={"code": "ABCDE", "nickname": "Giulia"}).status_code == 409
    start_match(env)
    assert c.post("/api/join", json={"code": "XXXXX", "nickname": "Giulia"}).status_code == 403
    assert c.post("/api/join", json={"code": "abcde", "nickname": "G"}).status_code == 400
    r = c.post("/api/join", json={"code": "abcde", "nickname": "Giulia"})
    assert r.status_code == 200 and r.get_json()["remaining"] == 3
    assert c.get("/api/me").get_json()["nickname"] == "Giulia"


def test_intervention_flow_and_limit(env):
    start_match(env)
    c = env.client()
    assert c.post("/api/intervention", json={"type": "hint"}).status_code == 401
    c.post("/api/join", json={"code": "ABCDE", "nickname": "Giulia"})
    assert c.post("/api/intervention", json={"type": "boom"}).status_code == 400
    r = c.post("/api/intervention", json={"type": "time_minus"})
    assert r.status_code == 200 and r.get_json()["remaining"] == 2
    assert env.sent[-1]["type"] == "time" and env.sent[-1]["delta_s"] == -20
    assert env.sent[-1]["spectator"] == "Giulia" and env.sent[-1]["intervention_id"].startswith("i-")
    c.post("/api/intervention", json={"type": "freeze"})
    c.post("/api/intervention", json={"type": "hint"})
    r = c.post("/api/intervention", json={"type": "disturb"})
    assert r.status_code == 429 and len(env.sent) == 3
    assert env.store.db.interventions.count_documents({}) == 3


def test_same_nickname_keeps_counter(env):
    start_match(env)
    a, b = env.client(), env.client()
    a.post("/api/join", json={"code": "ABCDE", "nickname": "Giulia"})
    a.post("/api/intervention", json={"type": "hint"})
    r = b.post("/api/join", json={"code": "ABCDE", "nickname": "giulia "})
    assert r.get_json()["remaining"] == 2


def test_not_running_and_new_match(env):
    start_match(env)
    c = env.client()
    c.post("/api/join", json={"code": "ABCDE", "nickname": "Giulia"})
    env.msg("game/public", {"match_id": "m-1", "status": "won", "solved": [1, 2, 3, 4, 5, 6, 7], "remaining_s": 100})
    assert c.post("/api/intervention", json={"type": "hint"}).status_code == 409
    start_match(env, match="m-2", code="FGHJK")
    assert c.get("/api/me").get_json() == {"joined": False}          # nuova partita, nuovo codice
    assert c.post("/api/intervention", json={"type": "hint"}).status_code == 401


def test_summary_dedup_and_stats(env):
    env.msg("game/public", {"status": "running", "title": "E1 · Tag colorati"})
    s1 = {"match_id": "m-1", "team": "Rossi", "result": "won", "total_s": 1500.0, "interventions": 2,
          "puzzles": [{"id": "E1", "time_s": 100, "hints": 1, "solved": True},
                      {"id": "E2", "time_s": 60, "hints": 0, "solved": True}]}
    s2 = {"match_id": "m-2", "team": "Blu", "result": "lost", "total_s": 3600.0, "interventions": 0,
          "puzzles": [{"id": "E1", "time_s": 200, "hints": 2, "solved": True},
                      {"id": "E2", "time_s": None, "hints": 1, "solved": False}]}
    env.msg("game/summary", s1)
    env.msg("game/summary", s1)  # duplicato del QoS 1
    env.msg("game/summary", s2)
    st = env.client().get("/api/stats").get_json()
    assert st["matches"] == 2 and st["won"] == 1 and st["win_rate"] == 0.5
    assert st["leaderboard"][0]["team"] == "Rossi" and st["leaderboard"][0]["hints"] == 1
    e1 = next(p for p in st["puzzles"] if p["id"] == "E1")
    assert e1["avg_time_s"] == 150 and e1["name"] == "Tag colorati" and e1["solve_rate"] == 1
    e2 = next(p for p in st["puzzles"] if p["id"] == "E2")
    assert e2["solve_rate"] == 0.5


def test_room_online_from_node_status(env):
    env.msg("node/N1/status", {"online": True})
    env.msg("node/N2/status", {"online": False})
    assert env.client().get("/api/live").get_json()["room_online"] is False
    env.msg("node/N2/status", {"online": True})
    assert env.client().get("/api/live").get_json()["room_online"] is True


def test_clear_history_keeps_open_match(env):
    env.msg("game/summary", {"match_id": "m-0", "team": "Vecchi", "result": "won", "total_s": 900, "puzzles": []})
    env.store.join("m-0", "Ugo")
    start_match(env, match="m-1")
    env.store.join("m-1", "Ada")
    assert env.client().get("/api/stats").get_json()["matches"] == 1
    env.msg("game/history/clear", {"t": 1})
    stats = env.client().get("/api/stats").get_json()
    assert stats["matches"] == 0 and stats["leaderboard"] == [] and stats["recent"] == []
    assert env.store.db.spectators.count_documents({"match_id": "m-0"}) == 0
    assert env.store.db.spectators.count_documents({"match_id": "m-1"}) == 1
