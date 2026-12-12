"""Service de génération de PIN de livraison et hub WebSocket de suivi GPS.

Gère la génération des codes PIN à 6 chiffres remis aux clients, le formatage
des instantanés de suivi et la diffusion temps réel des coordonnées GPS et
changements de statut vers les abonnés WebSocket connectés sur une commande.
"""

from collections import defaultdict
import secrets
from typing import Any

from fastapi import WebSocket

from app.models import Delivery, DeliveryStatus

DEFAULT_MAX_WS_PER_ORDER = 20
DEFAULT_MAX_WS_TOTAL = 500

ALLOWED_DELIVERY_TRANSITIONS: dict[DeliveryStatus, frozenset[DeliveryStatus]] = {
    DeliveryStatus.PENDING: frozenset({DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT, DeliveryStatus.FAILED}),
    DeliveryStatus.ASSIGNED: frozenset({DeliveryStatus.PENDING, DeliveryStatus.IN_TRANSIT, DeliveryStatus.FAILED}),
    DeliveryStatus.IN_TRANSIT: frozenset({DeliveryStatus.DELIVERED, DeliveryStatus.FAILED}),
    DeliveryStatus.FAILED: frozenset({DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED}),
    DeliveryStatus.DELIVERED: frozenset(),
}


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
    """Gestionnaire borné de connexions WebSocket groupées par identifiant de commande."""

    def __init__(
        self,
        *,
        max_connections_per_order: int = DEFAULT_MAX_WS_PER_ORDER,
        max_total_connections: int = DEFAULT_MAX_WS_TOTAL,
    ) -> None:
        """Initialise le registre des abonnés WebSocket et ses limites de capacité."""
        self._connections: dict[int, set[WebSocket]] = defaultdict(set)
        self.max_connections_per_order = max_connections_per_order
        self.max_total_connections = max_total_connections

    def can_accept(self, order_id: int) -> bool:
        """Vérifie si une nouvelle connexion WebSocket respecte les plafonds par commande et global."""
        if len(self._connections.get(order_id, ())) >= self.max_connections_per_order:
            return False
        return self.active_connections_count() < self.max_total_connections

    def register(self, order_id: int, websocket: WebSocket) -> bool:
        """Enregistre un WebSocket déjà accepté si les limites de capacité le permettent."""
        if not self.can_accept(order_id):
            return False
        self._connections[order_id].add(websocket)
        return True

    async def connect(self, order_id: int, websocket: WebSocket) -> bool:
        """Accepte une connexion WebSocket et l'abonne aux mises à jour si la capacité est disponible."""
        if not self.can_accept(order_id):
            await websocket.close(code=1013)
            return False
        await websocket.accept()
        self._connections[order_id].add(websocket)
        return True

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
