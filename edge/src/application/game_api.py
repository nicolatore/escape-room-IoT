"""API HTTP del game master (F14, F15): raggiungibili solo dalla LAN, con token.

Unica eccezione senza token: il pulsante di emergenza del display giocatori (FR10).
"""
import hmac
from functools import wraps

from flask import Blueprint, current_app, jsonify, request

from src.digital_twin.escape_room import GameError

game_api = Blueprint("game_api", __name__, url_prefix="/api/game")


def _twin():
    return current_app.config["TWIN"]


def gm_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = current_app.config["GM_TOKEN"]
        given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not given or not hmac.compare_digest(given, expected):
            return jsonify({"error": "Credenziali del game master non valide"}), 401
        try:
            return view(*args, **kwargs)
        except GameError as e:
            return jsonify({"error": str(e), "details": e.details}), e.status
    return wrapper


def _command(event, **payload):
    tw = _twin()
    with tw.lock:
        results = tw.dispatch(event, **payload)
        return jsonify({"result": results[0] if results else None, "state": tw.game_state()})


@game_api.route("/start", methods=["POST"])
@gm_only
def start():
    body = request.get_json(silent=True) or {}
    return _command("gm_start", team=str(body.get("team", ""))[:60])


@game_api.route("/hint", methods=["POST"])
@gm_only
def hint():
    text = str((request.get_json(silent=True) or {}).get("text", "")).strip()
    if not text:
        return jsonify({"error": "Testo dell'indizio mancante"}), 400
    return _command("gm_hint", text=text[:300])


@game_api.route("/unlock", methods=["POST"])
@gm_only
def unlock():
    return _command("gm_unlock")


@game_api.route("/reset", methods=["POST"])
@gm_only
def reset():
    return _command("gm_reset")


@game_api.route("/config", methods=["POST"])
@gm_only
def config():
    cfg = request.get_json(silent=True)
    if cfg is None:
        return jsonify({"error": "Il corpo deve essere JSON"}), 400
    version = _twin().load_config(cfg)
    return jsonify({"version": version}), 200


@game_api.route("/stats/clear", methods=["POST"])
@gm_only
def clear_stats():
    """Pulsante "Clear statistiche": cancella tutto lo storico delle partite (edge e cloud)."""
    tw = _twin()
    with tw.lock:
        return jsonify({"deleted": tw.clear_history()})


@game_api.route("/emergency", methods=["POST"])
def emergency():
    """Pulsante di emergenza sul display giocatori: niente token, deve funzionare sempre."""
    tw = _twin()
    with tw.lock:
        results = tw.dispatch("player_emergency", t=tw.clock.now())
        return jsonify({"result": results[0] if results else None, "status": tw.room["data"].get("status")})


@game_api.route("/emergency/gm", methods=["POST"])
@gm_only
def gm_emergency():
    """Pulsante di emergenza della dashboard del game master."""
    return _command("gm_emergency", t=_twin().clock.now())


@game_api.route("/state", methods=["GET"])
@gm_only
def state():
    tw = _twin()
    with tw.lock:
        return jsonify({
            "state": tw.game_state(),
            "puzzles": [{"id": p["_id"], "name": p["profile"]["name"], "node": sorted({s["node_id"] for s in p["profile"]["sensors"]}),
                         "status": p["data"].get("status"), "hints_used": p["data"].get("hints_used", 0),
                         "activated_at": p["data"].get("activated_at"), "solved_at": p["data"].get("solved_at")}
                        for p in sorted(tw.puzzles.values(), key=lambda x: x["profile"]["order"])],
            "nodes": [{"id": n["_id"], "board": n["profile"]["board"], "online": n["data"].get("online"),
                       "last_seen": n["data"].get("last_seen"), "pending_cmds": len(n["data"].get("pending_cmds", []))}
                      for n in tw.nodes.values()],
            "alerts": tw.alerts[-20:],
            "interventions": list(tw.room["data"].get("interventions", []))[-20:] if tw.room else [],
            "config_version": tw.room["metadata"].get("config_version") if tw.room else None,
            "server_time": tw.clock.now(),  # la dashboard calcola i "secondi fa" con l'orologio dell'edge
        })
