"""Base comune dei sei servizi del DT: smista un evento al metodo on_<evento>.

Rispetta l'interfaccia BaseService.execute(data, ...) dello scheletro del lab:
`data` porta il DT ("twin"), il nome dell'evento e il suo contenuto.
"""
from typing import Any, Dict

from src.services.base import BaseService


class EventService(BaseService):
    def execute(self, data: Dict, dr_type: str = None, attribute: str = None) -> Any:
        handler = getattr(self, f"on_{data.get('event')}", None)
        if handler is None:
            return None
        return handler(data["twin"], **data.get("payload", {}))
