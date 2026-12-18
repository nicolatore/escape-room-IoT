"""Gateway MQTT dell'edge: collega il broker locale al DT.

In ingresso: node/+/event, node/+/status, spectator/intervention.
In uscita: node/<id>/cmd, node/<id>/config, fx/cmd, game/state, game/public,
game/access, game/alert, game/summary, game/history/clear. Tutti i topic stanno sotto il prefisso del config.
"""
import json
import logging

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)


class MqttGateway:
    def __init__(self, host, port, prefix, client_id="edge-game-engine"):
        self.host, self.port, self.prefix = host, port, prefix
        self.twin = None
        self.controller = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=10)

    # interfaccia "publisher" usata dal DT
    def publish(self, topic, payload, retain=False, qos=0):
        self.client.publish(self.prefix + topic, json.dumps(payload, default=str), qos=qos, retain=retain)

    def attach(self, twin, controller):
        self.twin, self.controller = twin, controller

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=15)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        log.info("Connesso al broker MQTT (%s)", reason_code)
        for t in ("node/+/event", "node/+/status", "spectator/intervention"):
            client.subscribe(self.prefix + t, qos=1)
        if self.twin is not None:
            self.twin.republish_retained()  # stato e config di nuovo disponibili per display e nodi

    def _on_message(self, client, userdata, message):
        topic = message.topic[len(self.prefix):] if message.topic.startswith(self.prefix) else message.topic
        try:
            payload = json.loads(message.payload.decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            log.warning("Messaggio non JSON su %s", message.topic)
            return
        try:
            route(self.twin, self.controller, topic, payload)
        except Exception:
            log.exception("Errore gestendo %s", message.topic)


def route(twin, controller, topic, payload):
    """Instrada un messaggio già decodificato (usata anche dai test)."""
    parts = topic.split("/")
    if len(parts) == 3 and parts[0] == "node" and parts[2] == "event":
        return controller.handle_event(parts[1], payload)
    if len(parts) == 3 and parts[0] == "node" and parts[2] == "status":
        return controller.handle_status(parts[1], payload)
    if topic == "spectator/intervention":
        with twin.lock:
            fields = {k: payload.get(k) for k in ("intervention_id", "type", "spectator", "delta_s")}
            return twin.dispatch("spectator_intervention", **fields)
    return None
