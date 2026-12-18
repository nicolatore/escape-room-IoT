"""Collegamento del backend al broker del cloud.

In ingresso (dal bridge dell'edge): game/public, game/access, node/+/status, game/summary,
game/history/clear (il game master cancella lo storico delle partite).
In uscita (verso l'edge, tramite il bridge): spectator/intervention, già validati.
"""
import json
import logging

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


def route(live, store, topic, payload):
    """Instrada un messaggio già decodificato (usata anche dai test)."""
    if topic == "game/public":
        live.set_public(payload)
        store.learn_puzzle_name(payload.get("title"))
    elif topic == "game/access":
        live.set_access(payload)
    elif topic == "game/summary":
        store.save_summary(payload)
    elif topic == "game/history/clear":
        store.clear_history(keep_match=live.match_id())
    else:
        parts = topic.split("/")
        if len(parts) == 3 and parts[0] == "node" and parts[2] == "status":
            live.set_node(parts[1], bool(payload.get("online")))


class MqttLink:
    def __init__(self, host, port, prefix, live, store, client_id="cloud-backend"):
        self.host, self.port, self.prefix = host, port, prefix
        self.live, self.store = live, store
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=10)

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    def publish_intervention(self, payload):
        self.client.publish(self.prefix + "spectator/intervention", json.dumps(payload), qos=1)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        log.info("Connesso al broker del cloud (%s)", reason_code)
        for t in ("game/public", "game/access", "game/summary", "game/history/clear", "node/+/status"):
            client.subscribe(self.prefix + t, qos=1)

    def _on_message(self, client, userdata, message):
        topic = message.topic[len(self.prefix):] if message.topic.startswith(self.prefix) else message.topic
        try:
            payload = json.loads(message.payload.decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            log.warning("Messaggio non JSON su %s", message.topic)
            return
        try:
            route(self.live, self.store, topic, payload)
        except Exception:
            log.exception("Errore gestendo %s", message.topic)
