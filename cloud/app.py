"""Cloud della Smart Escape Room: web app degli spettatori, interventi e statistiche.

Riceve dall'edge (tramite il bridge MQTT) game/public, game/access, node/+/status e
game/summary; manda all'edge solo spectator/intervention, già validati (F12).

Avvio (dalla cartella cloud):
    mosquitto -c mosquitto/mosquitto.conf -v     # broker del cloud, porta 1884
    python app.py                                # http://<pc>:8000
"""
import datetime
import logging
import os

import yaml
from flask import Flask, redirect, send_from_directory
from pymongo import MongoClient

from src.api import api
from src.live import LiveRoom
from src.mqtt_link import MqttLink
from src.store import CloudStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")


def create_app(cfg, store, live, publish):
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=cfg["secret_key"], STORE=store, LIVE=live, PUBLISH=publish,
                      SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                      PERMANENT_SESSION_LIFETIME=datetime.timedelta(hours=6))
    app.register_blueprint(api)

    @app.route("/")
    def spectators():
        return send_from_directory(WEB, "index.html")

    @app.route("/stats")
    def stats_page():
        return redirect("/stats/")

    @app.route("/stats/")
    def stats_index():
        return send_from_directory(WEB, "stats.html")

    @app.route("/web/<path:filename>")
    def assets(filename):
        return send_from_directory(WEB, filename)

    return app


def main(config_path=os.path.join(HERE, "config", "cloud.yaml")):
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    db = MongoClient(cfg["mongo"]["uri"], serverSelectionTimeoutMS=3000)[cfg["mongo"]["db"]]
    store = CloudStore(db)
    live = LiveRoom(cfg.get("puzzles_total", 7))
    mq = cfg["mqtt"]
    link = MqttLink(mq["host"], mq["port"], mq["prefix"], live, store, mq.get("client_id", "cloud-backend"))
    app = create_app(cfg, store, live, link.publish_intervention)
    link.start()
    try:
        app.run(host=cfg["http"]["host"], port=cfg["http"]["port"], threaded=True, debug=False, use_reloader=False)
    finally:
        link.stop()


if __name__ == "__main__":
    main()
