"""Avvio dell'edge: MongoDB, Digital Twin, gateway MQTT, timer e API Flask.

Parte dallo scheletro FlaskServer del lab 8 e aggiunge il DT "Escape room".
"""
import json
import logging

import yaml
from flask import Flask
from flask_cors import CORS

from config.config_loader import ConfigLoader
from src.application.api import register_api_blueprints
from src.application.game_api import game_api
from src.application.mqtt_gateway import MqttGateway
from src.application.ui_routes import ui
from src.application.runtime import Ticker, build_twin, register_dt_document
from src.digital_twin.dt_factory import DTFactory
from src.services.database_service import DatabaseService
from src.virtualization.digital_replica.schema_registry import SchemaRegistry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class FlaskServer:
    def __init__(self, edge_config_path="config/edge.yaml"):
        with open(edge_config_path, encoding="utf-8") as f:
            self.edge_cfg = yaml.safe_load(f)
        self.app = Flask(__name__)
        CORS(self.app)
        self._init_components()
        register_api_blueprints(self.app)   # API del lab: /api/dt, /api/dr
        self.app.register_blueprint(game_api)  # API del game master: /api/game
        self.app.register_blueprint(ui)        # interfacce: /player e /gm

    def _init_components(self):
        schema_registry = SchemaRegistry()
        db_config = ConfigLoader.load_database_config()
        db_service = DatabaseService(
            connection_string=ConfigLoader.build_connection_string(db_config),
            db_name=db_config["settings"]["name"],
            schema_registry=schema_registry,
        )
        db_service.connect()
        dt_factory = DTFactory(db_service, schema_registry)

        mq = self.edge_cfg["mqtt"]
        self.gateway = MqttGateway(mq["host"], mq["port"], mq["prefix"], mq.get("client_id", "edge-game-engine"))
        twin, controller = build_twin(db_service, self.gateway, schema_registry=schema_registry)
        self.gateway.attach(twin, controller)

        with open(self.edge_cfg["room_config"], encoding="utf-8") as f:
            twin.load_config(json.load(f))
        register_dt_document(twin, dt_factory)

        self.ticker = Ticker(twin, self.edge_cfg.get("tick_s", 0.5))
        self.app.config.update(SCHEMA_REGISTRY=schema_registry, DB_SERVICE=db_service,
                               DT_FACTORY=dt_factory, TWIN=twin,
                               GM_TOKEN=self.edge_cfg["game_master"]["token"])

    def run(self):
        http = self.edge_cfg["http"]
        self.gateway.start()
        self.ticker.start()
        try:
            self.app.run(host=http["host"], port=http["port"], debug=False, use_reloader=False, threaded=True)
        finally:
            self.ticker.stop_event.set()
            self.gateway.stop()
            self.app.config["DB_SERVICE"].disconnect()


if __name__ == "__main__":
    FlaskServer().run()
