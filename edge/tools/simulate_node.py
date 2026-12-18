"""Simulatore dei nodi N1 e N2: manda gli stessi messaggi MQTT delle schede vere.

Serve a provare l'edge prima di montare l'hardware.

  python tools/simulate_node.py                 # modalità interattiva
  python tools/simulate_node.py --demo          # gioca una partita intera

Comandi interattivi (uno per riga):
  online N1 | offline N1
  tag 2ACCD380              E1, lettore RFID su N1
  flame 1                   E2, sensore di fiamma su N2
  tilt down | tilt up       E3, tilt switch nell'oggetto su N1
  key 4 | key OK            E4, telecomando IR su N2
  hall 1 1 | hall 2 1       E5, sensori hall su N2
  move up                   E6, joystick su N2
  both                      E7, i due bottoni a 50 ms di distanza
  tamper N1                 coperchio della scatola aperto a forza
  emergency                 pulsante di emergenza
  ack N1 c-0001             conferma a mano un comando
  noack | autoack           smette di confermare i comandi (per provare F11) o riprende
"""
import argparse
import json
import time

import paho.mqtt.client as mqtt

PREFIX = "escape/room1/"
SENSORS = {"tag": ("N1", "rfid_1", "input"), "flame": ("N2", "flame_1", "action"),
           "key": ("N2", "ir_1", "input"), "move": ("N2", "joystick", "action")}


class Sim:
    def __init__(self, host, port):
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="node-simulator")
        self.client.on_message = self._on_message
        self.client.connect(host, port)
        self.client.subscribe(PREFIX + "node/+/cmd")
        self.client.subscribe(PREFIX + "fx/cmd")
        self.client.subscribe(PREFIX + "game/alert")
        self.client.loop_start()
        self.seq = {"N1": 0, "N2": 0}
        self.auto_ack = True

    def _on_message(self, client, userdata, m):
        topic = m.topic[len(PREFIX):]
        print(f"  ← {topic}: {m.payload.decode()}")
        parts = topic.split("/")
        if len(parts) == 3 and parts[2] == "cmd" and self.auto_ack:
            cmd = json.loads(m.payload)
            self.send(parts[1], "ack", cmd_id=cmd["cmd_id"])  # come farebbe la scheda vera

    def send(self, node, msg_type, sensor=None, value=None, **extra):
        self.seq[node] += 1
        msg = {"seq": self.seq[node], "type": msg_type, **extra}
        if sensor:
            msg.update(sensor=sensor, value=value)
        self.client.publish(f"{PREFIX}node/{node}/event", json.dumps(msg), qos=1)
        print(f"  → node/{node}/event {msg}")

    def status(self, node, online):
        self.client.publish(f"{PREFIX}node/{node}/status",
                            json.dumps({"online": online, "battery": None}), qos=1, retain=True)

    def command(self, line):
        w = line.split()
        if not w:
            return
        c = w[0]
        if c in ("online", "offline"):
            self.status(w[1], c == "online")
        elif c in SENSORS:
            node, sensor, kind = SENSORS[c]
            value = w[1]
            if c == "flame":
                value = int(value)
            self.send(node, kind, sensor, value)
        elif c == "tilt":
            self.send("N1", "action", "tilt_1", w[1])
        elif c == "hall":
            self.send("N2", "action", f"hall_{w[1]}", int(w[2]))
        elif c == "both":
            self.send("N1", "action", "btn_a", 1)
            time.sleep(0.05)
            self.send("N2", "action", "btn_b", 1)
        elif c == "tamper":
            self.send(w[1], "tamper", sensor="box_lid")
        elif c == "emergency":
            self.send("N1", "emergency")
            self.send("N2", "emergency")
        elif c == "ack":
            self.send(w[1], "ack", cmd_id=w[2])
        elif c in ("noack", "autoack"):
            self.auto_ack = c == "autoack"
        else:
            print("Comando sconosciuto")


def maze_moves():
    """E6: la strada più breve dalla S alla E del labirinto in config/room_config.json."""
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from src.virtualization.config_validation import MOVES, maze_distances, maze_find
    with open(os.path.join(os.path.dirname(__file__), "..", "config", "room_config.json"), encoding="utf-8") as f:
        rows = next(p for p in json.load(f)["puzzles"] if p["id"] == "E6")["solution"]["maze"]
    dist = maze_distances(rows, maze_find(rows, "E"))
    x, y = maze_find(rows, "S")
    out = []
    while dist[(x, y)]:
        name, d = next((m, d) for m, d in MOVES.items() if dist.get((x + d[0], y + d[1])) == dist[(x, y)] - 1)
        out.append(f"move {name}")
        x, y = x + d[0], y + d[1]
    return out


DEMO = (["online N1", "online N2", "tag 2ACCD380", "tag B9A16CE5",
         "flame 1", "tilt down", "key 1", "key 8", "key 8", "key 3", "key OK",
         "hall 1 1", "hall 2 1"] + maze_moves() + ["both"])

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--demo", action="store_true", help="gioca una partita (avviatela prima con POST /api/game/start)")
    args = ap.parse_args()
    sim = Sim(args.host, args.port)
    if args.demo:
        for line in DEMO:
            print(line)
            sim.command(line)
            time.sleep(0.12 if line.startswith("move") else 0.7)  # il labirinto ha più di cento mosse
        time.sleep(1)
    else:
        try:
            while True:
                sim.command(input("> "))
        except (EOFError, KeyboardInterrupt):
            pass
