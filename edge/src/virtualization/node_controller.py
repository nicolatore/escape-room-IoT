"""Controller della DR Nodo: interfaccia southbound verso N1 e N2 (flowchart F1).

Riceve i messaggi grezzi dei nodi, scarta i duplicati del QoS 1, aggiorna la DR
Nodo e inoltra l'evento alla DR Enigma giusta usando la mappa sensore -> enigma
del config. Da qui in su nessun servizio sa su quale scheda stia un sensore.
"""
import logging
from collections import deque
from typing import Dict

log = logging.getLogger(__name__)
SEEN_WINDOW = 64


class NodeController:
    def __init__(self, twin):
        self.twin = twin
        self.seen: Dict[str, deque] = {}

    def reset_seq(self, node_id: str) -> None:
        """Il nodo si è riavviato: il suo contatore seq riparte da zero."""
        self.seen[node_id] = deque(maxlen=SEEN_WINDOW)

    def handle_event(self, node_id: str, msg: Dict) -> str:
        tw = self.twin
        with tw.lock:
            node = tw.nodes.get(node_id)
            if node is None:
                log.warning("Evento da nodo sconosciuto %s", node_id)
                return "unknown_node"
            t = tw.clock.now()  # timestamp di arrivo (i nodi non hanno un orologio affidabile)
            seq = msg.get("seq")
            seen = self.seen.setdefault(node_id, deque(maxlen=SEEN_WINDOW))
            if seq is not None:
                if seq in seen:
                    return "duplicate"
                seen.append(seq)
                node["data"]["last_seq"] = seq
            node["data"]["last_seen"] = t
            tw.log_event({"node_id": node_id, **msg})

            kind = msg.get("type")
            if kind == "emergency":
                node["data"]["emergency"] = True
                tw.save(node)
                tw.dispatch("emergency", node_id=node_id, t=t)
                return "emergency"
            if kind == "tamper":
                tw.dispatch("tamper", node_id=node_id, sensor_id=msg.get("sensor"), t=t)
                return "tamper"
            if kind == "ack":
                tw.dispatch("ack", node_id=node_id, cmd_id=msg.get("cmd_id"), t=t)
                return "ack"
            if kind in ("action", "input"):
                puzzle_id = tw.sensor_map.get((node_id, msg.get("sensor")))
                if puzzle_id is None:
                    log.warning("Sensore %s di %s non associato a un enigma", msg.get("sensor"), node_id)
                    return "unmapped"
                tw.dispatch("puzzle_input", puzzle_id=puzzle_id, node_id=node_id,
                            sensor_id=msg.get("sensor"), kind=kind, value=msg.get("value"), t=t)
                return "forwarded"
            return "ignored"

    def handle_status(self, node_id: str, msg: Dict) -> None:
        tw = self.twin
        with tw.lock:
            node = tw.nodes.get(node_id)
            if node is None:
                return
            was_online = bool(node["data"].get("online"))
            # un nodo pubblica "online" solo quando si (ri)collega: se arriva mentre era già
            # online si è riavviato senza che il broker lo desse offline (riavvio veloce)
            if msg.get("online"):
                self.reset_seq(node_id)
            tw.dispatch("node_status", node_id=node_id, online=bool(msg.get("online")),
                        battery=msg.get("battery"), was_online=was_online, t=tw.clock.now())
