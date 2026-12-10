"""API HTTP del cloud: spettatori (FR12, FR13 con F12) e statistiche (FR11)."""
import json
import re
import uuid

from flask import Blueprint, Response, current_app, jsonify, request, session, stream_with_context

api = Blueprint("api", __name__, url_prefix="/api")

NICKNAME = re.compile(r"^[\w àèéìòùÀÈÉÌÒÙ'.-]{2,20}$")

# Interventi della web app → messaggio per l'edge (F13). Il tempo usa il ±Δ del config.
INTERVENTIONS = {
    "hint": lambda lim: {"type": "hint"},
    "time_plus": lambda lim: {"type": "time", "delta_s": lim["time_delta_s"]},
    "time_minus": lambda lim: {"type": "time", "delta_s": -lim["time_delta_s"]},
    "disturb": lambda lim: {"type": "disturb"},
    "freeze": lambda lim: {"type": "freeze"},
}


def _live():
    return current_app.config["LIVE"]


def _store():
    return current_app.config["STORE"]


def _err(msg, status):
    return jsonify({"error": msg}), status


def _me():
    """Lo spettatore della sessione, se è ancora nella partita in corso."""
    sid = session.get("sid")
    if not sid:
        return None
    doc = _store().spectator(sid)
    if not doc or doc["match_id"] != _live().match_id():
        return None  # partita finita o nuova partita: va rifatto l'ingresso con il nuovo codice
    return doc


def _me_json(doc):
    mx = _live().public_view()["limits"]["max_interventions"]
    return {"joined": True, "nickname": doc["nickname"], "match_id": doc["match_id"],
            "used": doc["used"], "remaining": max(0, mx - doc["used"]), "max": mx}


# --- ingresso --------------------------------------------------------------

@api.route("/join", methods=["POST"])
def join():
    body = request.get_json(silent=True) or {}
    nickname = str(body.get("nickname", "")).strip()
    if not NICKNAME.match(nickname):
        return _err("Nome non valido: da 2 a 20 caratteri, lettere, numeri e spazi", 400)
    live = _live()
    if not live.match_id():
        return _err("Nessuna partita in corso", 409)
    if not live.check_code(body.get("code")):
        return _err("Codice non valido", 403)
    doc = _store().join(live.match_id(), nickname)
    session.clear()
    session["sid"] = doc["_id"]
    session.permanent = True
    return jsonify(_me_json(doc))


@api.route("/me", methods=["GET"])
def me():
    doc = _me()
    return jsonify(_me_json(doc) if doc else {"joined": False})


@api.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"joined": False})


# --- diretta (FR12) ----------------------------------------------------------

@api.route("/live", methods=["GET"])
def live_state():
    return jsonify(_live().public_view())


@api.route("/stream", methods=["GET"])
def stream():
    """Server-Sent Events: un messaggio a ogni cambio di game/public, un ping ogni 15 s."""
    live = _live()

    @stream_with_context
    def gen():
        seen = None
        while True:
            if seen is None or live.wait_change(seen, timeout=15):
                view = live.public_view()
                seen = view["version"]
                yield f"data: {json.dumps(view)}\n\n"
            else:
                yield ": ping\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- interventi (F12) --------------------------------------------------------

@api.route("/intervention", methods=["POST"])
def intervention():
    doc = _me()
    if doc is None:
        return _err("Entra con il codice della partita", 401)
    live = _live()
    if not live.running():
        return _err("Nessuna partita in corso", 409)
    kind = str((request.get_json(silent=True) or {}).get("type", ""))
    if kind not in INTERVENTIONS:
        return _err("Intervento sconosciuto", 400)
    limits = live.public_view()["limits"]
    updated = _store().use_intervention(doc["_id"], limits["max_interventions"])
    if updated is None:
        return _err("Hai finito gli interventi per questa partita", 429)
    msg = {"intervention_id": "i-" + uuid.uuid4().hex[:10], "spectator": doc["nickname"],
           **INTERVENTIONS[kind](limits)}
    current_app.config["PUBLISH"](msg)
    _store().log_intervention({**msg, "kind": kind, "match_id": doc["match_id"], "spectator_id": doc["_id"]})
    return jsonify({**_me_json(updated), "sent": kind})


# --- statistiche (FR11) ------------------------------------------------------

@api.route("/stats", methods=["GET"])
def stats():
    return jsonify(_store().stats())
