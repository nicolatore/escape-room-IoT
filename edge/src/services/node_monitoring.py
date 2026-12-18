"""Servizio Monitoraggio nodi: stato e batteria (F16, FR7) e comandi con conferma (F11)."""
import itertools
import secrets

from src.services.event_service import EventService


class NodeMonitoring(EventService):
    def __init__(self):
        super().__init__()
        self._ids = itertools.count(1)
        # Prefisso casuale a ogni avvio dell'edge. I nodi scartano i cmd_id già visti
        # (ritrasmissioni): senza prefisso, dopo un riavvio dell'edge "c-0003" poteva
        # coincidere con un comando della sessione prima e il nodo rispondeva solo con l'ack,
        # senza eseguire (es. il servo di E1 non si apriva).
        self._session = secrets.token_hex(2)

    # --- comandi con ack (F11) --------------------------------------------

    def send_command(self, tw, node_id, action, target=None, **extra):
        node = tw.nodes.get(node_id)
        if node is None:
            return None
        cmd = {"cmd_id": f"c-{self._session}-{next(self._ids):04d}", "action": action, "target": target, **extra}
        tw.publish(f"node/{node_id}/cmd", cmd, qos=1)
        node["data"].setdefault("pending_cmds", []).append(
            {**cmd, "sent_at": tw.clock.now(), "attempts": 1})
        if target and action in ("unlock", "lock", "set"):
            node["data"].setdefault("actuator_states", {})[target] = {
                k: v for k, v in cmd.items() if k != "cmd_id"}
        if action == "reset":
            node["data"]["actuator_states"] = {}
            node["data"]["emergency"] = False
        tw.save(node)
        return cmd["cmd_id"]

    def on_ack(self, tw, node_id, cmd_id, t):
        node = tw.nodes.get(node_id)
        if node is None:
            return None
        pending = node["data"].get("pending_cmds", [])
        node["data"]["pending_cmds"] = [c for c in pending if c["cmd_id"] != cmd_id]
        tw.save(node)
        return "confirmed"

    def on_tick(self, tw, t):
        cfg = tw.room["profile"]["ack"] if tw.room else {"timeout_s": 1, "attempts": 3}
        for node_id, node in tw.nodes.items():
            keep, changed = [], False
            for c in node["data"].get("pending_cmds", []):
                if t - c["sent_at"] < cfg["timeout_s"]:
                    keep.append(c)
                    continue
                changed = True
                if c["attempts"] < cfg["attempts"]:
                    cmd = {k: v for k, v in c.items() if k not in ("sent_at", "attempts")}
                    tw.publish(f"node/{node_id}/cmd", cmd, qos=1)  # stesso cmd_id
                    keep.append({**c, "sent_at": t, "attempts": c["attempts"] + 1})
                else:
                    tw.alert("command_failed",
                             f"{node_id} non ha confermato il comando {c['action']}",
                             node=node_id, cmd_id=c["cmd_id"])
            if changed:
                node["data"]["pending_cmds"] = keep
                tw.save(node)

    # --- stato dei nodi (F16) ---------------------------------------------

    def on_node_status(self, tw, node_id, online, battery, was_online, t):
        node = tw.nodes[node_id]
        d = node["data"]
        d["online"] = online
        if not online:
            tw.save(node)
            tw.alert("node_offline", f"{node_id} offline", node=node_id)
            return "offline"
        d["last_seen"] = t
        # il nodo è tornato o si è riavviato (anche senza passare da offline):
        # gli rimandiamo lo stato degli attuatori, che al riavvio ha perso
        for state in list(d.get("actuator_states", {}).values()):
            extra = {k: v for k, v in state.items() if k not in ("action", "target")}
            self.send_command(tw, node_id, state["action"], state["target"], **extra)
        if battery is not None:
            d["measurements"] = (d.get("measurements", []) +
                                 [{"measure_type": "battery", "value": float(battery), "timestamp": t}])[-50:]
            low = float(battery) < node["profile"]["battery_threshold"]
            if low and not d.get("battery_alerted"):
                tw.alert("battery_low", f"Batteria di {node_id} al {battery} %", node=node_id)
            d["battery_alerted"] = low
        tw.save(node)
        return "online"
