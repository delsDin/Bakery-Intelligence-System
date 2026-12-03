"""Service de génération de PIN de livraison et hub WebSocket de suivi GPS.

Gère la génération des codes PIN à 6 chiffres remis aux clients, le formatage
des instantanés de suivi et la diffusion temps réel des coordonnées GPS et
changements de statut vers les abonnés WebSocket connectés sur une commande.
"""

from collections import defaultdict
import secrets
from typing import Any

from fastapi import WebSocket

from app.models import Delivery


def generate_delivery_pin() -> str:
    """Génère un code PIN numérique aléatoire à 6 chiffres."""
    return f"{secrets.randbelow(900000) + 100000}"


def build_tracking_snapshot(delivery: Delivery, event: str = "snapshot") -> dict[str, Any]:
    """Construit la charge utile JSON de suivi temps réel pour une livraison."""
    return {
        "event": event,
        "order_id": delivery.order_id,
        "delivery_id": delivery.id,
        "status": delivery.status.value,
        "courier_name": delivery.courier_name,
        "zone": delivery.zone,
        "latitude": delivery.last_latitude,
        "longitude": delivery.last_longitude,
        "last_location_at": delivery.last_location_at.isoformat() if delivery.last_location_at else None,
        "confirmed_at": delivery.confirmed_at.isoformat() if delivery.confirmed_at else None,
        "proof_image_url": delivery.proof_image_url,
    }


class DeliveryTrackingHub:
    """Gestionnaire de connexions WebSocket groupées par identifiant de commande."""

    def __init__(self) -> None:
        self._connections: dict[int, set[WebSocket]] = defaultdict(set)

    async def connect(self, order_id: int, websocket: WebSocket) -> None:
        """Accepte une connexion WebSocket et l'abonne aux mises à jour de la commande."""
        await websocket.accept()
        self._connections[order_id].add(websocket)

    def disconnect(self, order_id: int, websocket: WebSocket) -> None:
        """Désabonne une connexion WebSocket fermée."""
        bucket = self._connections.get(order_id)
        if bucket is not None:
            bucket.discard(websocket)
            if not bucket:
                self._connections.pop(order_id, None)

    def active_connections_count(self) -> int:
        """Retourne le nombre total de connexions WebSocket actives."""
        return sum(len(bucket) for bucket in self._connections.values())

    async def broadcast(self, order_id: int, payload: dict[str, Any]) -> None:
        """Diffuse un événement JSON à tous les abonnés actifs d'une commande."""
        bucket = list(self._connections.get(order_id, ()))
        dead: list[WebSocket] = []
        for ws in bucket:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(order_id, ws)


tracking_hub = DeliveryTrackingHub()

