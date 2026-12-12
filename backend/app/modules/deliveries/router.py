"""Routeur REST et WebSocket pour les livraisons, le portail livreur et le suivi GPS.

Expose la couche HTTP/WebSocket mince et délègue l'ensemble des règles métier,
validations de cycle de vie et diffusion temps réel au service deliveries.
"""

import asyncio
from contextlib import contextmanager
import hmac
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.deps import bearer_scheme, require_permission
from app.core.database import get_db
from app.core.modules import module_registry, require_module
from app.core.rate_limit import get_client_ip, guest_order_rate_limiter
from app.models import DeliveryStatus, Order, User
from app.modules.deliveries import service as delivery_service
from app.modules.deliveries.permissions import (
    DELIVERIES_COURIERS_MANAGE,
    DELIVERIES_COURIER_PORTAL,
    DELIVERIES_DISPATCH,
    DELIVERIES_LIST,
    DELIVERIES_ZONES_MANAGE,
)
from app.modules.deliveries.schemas import (
    CourierCreate,
    CourierDeliveryOut,
    CourierOut,
    CourierUpdate,
    DeliveryConfirmRequest,
    DeliveryFailRequest,
    DeliveryOut,
    DeliveryUpdate,
    DeliveryZoneCreate,
    DeliveryZoneOut,
    DeliveryZoneUpdate,
    LocationUpdateRequest,
    TrackingSnapshotOut,
)
from app.modules.deliveries.service import (
    STAFF_TRACKING_ALL_ROLES,
    build_tracking_snapshot,
    tracking_hub,
)

router = APIRouter(tags=["Livraisons et Suivi GPS"], dependencies=[Depends(require_module("deliveries"))])

WS_AUTH_TIMEOUT_SECONDS = 10.0


@contextmanager
def _websocket_db_session(websocket: WebSocket) -> Iterator[Session]:
    """Ouvre une session SQLAlchemy éphémère (compatible overrides de test) puis la ferme immédiatement."""
    provider = websocket.app.dependency_overrides.get(get_db, get_db)
    db_gen = provider()
    db = next(db_gen)
    try:
        yield db
    finally:
        try:
            next(db_gen)
        except StopIteration:
            pass
        else:
            db_gen.close()


def _authenticate_ws_and_snapshot(
    websocket: WebSocket,
    order_id: int,
    *,
    token: str | None = None,
    guest_token: str | None = None,
) -> dict[str, Any] | None:
    """Authentifie une connexion WebSocket et construit son snapshot dans une session DB éphémère."""
    if guest_token is not None:
        rate_key = f"guest_track:{get_client_ip(websocket)}"
        try:
            guest_order_rate_limiter.check(rate_key, detail="Trop de tentatives d'accès au suivi invité.")
        except HTTPException:
            return None
        with _websocket_db_session(websocket) as db:
            order = db.get(Order, order_id)
            if (
                order is not None
                and order.delivery is not None
                and order.guest_access_token
                and hmac.compare_digest(guest_token.strip(), order.guest_access_token)
            ):
                return build_tracking_snapshot(order.delivery, event="snapshot")
        guest_order_rate_limiter.record_failure(rate_key)
        return None

    if not token:
        return None

    with _websocket_db_session(websocket) as db:
        order = db.get(Order, order_id)
        if order is None or order.delivery is None:
            return None
        if not delivery_service.authorize_tracking_token(db, token, order):
            return None
        return build_tracking_snapshot(order.delivery, event="snapshot")


@router.get("/api/deliveries/zones", response_model=list[DeliveryZoneOut])
def list_delivery_zones(
    response: Response,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Liste publiquement les zones de livraison actives et leurs tarifs (paginé)."""
    items, total = delivery_service.list_public_zones(db, skip=skip, limit=limit)
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/api/deliveries/zones/admin", response_model=list[DeliveryZoneOut])
def list_admin_delivery_zones(
    response: Response,
    active_only: bool = False,
    q: str | None = Query(default=None, max_length=120),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Liste complète des zones de livraison (actives et inactives) réservée au personnel."""
    items, total = delivery_service.list_admin_zones(
        db,
        active_only=active_only,
        q=q,
        skip=skip,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/api/deliveries/zones", response_model=DeliveryZoneOut, status_code=status.HTTP_201_CREATED)
def create_delivery_zone(
    payload: DeliveryZoneCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Crée une nouvelle zone tarifaire de livraison avec unicité insensible à la casse."""
    return delivery_service.create_delivery_zone(db, payload, admin_user_id=admin.id)


@router.patch("/api/deliveries/zones/{zone_id}", response_model=DeliveryZoneOut)
def update_delivery_zone(
    zone_id: int,
    payload: DeliveryZoneUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Met à jour le tarif ou le statut d'une zone de livraison sous verrou SQL."""
    return delivery_service.update_delivery_zone(db, zone_id, payload, admin_user_id=admin.id)


@router.delete("/api/deliveries/zones/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_delivery_zone(
    zone_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(DELIVERIES_ZONES_MANAGE)),
):
    """Supprime définitivement une zone de livraison jamais référencée (409 sinon)."""
    delivery_service.delete_delivery_zone(db, zone_id, admin_user_id=admin.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/api/deliveries/couriers", response_model=list[CourierOut])
def list_couriers(
    response: Response,
    active_only: bool = True,
    q: str | None = Query(default=None, max_length=120),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Liste les livreurs enregistrés avec recherche textuelle et pagination bornée."""
    items, total = delivery_service.list_couriers(
        db,
        active_only=active_only,
        q=q,
        skip=skip,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return items


@router.post("/api/deliveries/couriers", response_model=CourierOut, status_code=status.HTTP_201_CREATED)
def create_courier(
    payload: CourierCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Enregistre un nouveau livreur en validant l'unicité, le téléphone E.164 et le rôle utilisateur."""
    return delivery_service.create_courier(db, payload, staff_user_id=staff.id)


@router.patch("/api/deliveries/couriers/{courier_id}", response_model=CourierOut)
def update_courier(
    courier_id: int,
    payload: CourierUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Met à jour les informations d'un livreur sous verrou SQL."""
    return delivery_service.update_courier(db, courier_id, payload, staff_user_id=staff.id)


@router.delete("/api/deliveries/couriers/{courier_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_courier(
    courier_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIERS_MANAGE)),
):
    """Supprime définitivement un livreur jamais associé à une livraison (409 sinon)."""
    delivery_service.delete_courier(db, courier_id, staff_user_id=staff.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/api/deliveries/courier/mine", response_model=list[CourierDeliveryOut])
def list_my_assigned_deliveries(
    response: Response,
    status_filter: DeliveryStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Liste les livraisons assignées au compte livreur connecté (sans exposer le PIN client)."""
    items, total = delivery_service.list_courier_assigned_deliveries(
        db,
        staff=staff,
        status_filter=status_filter,
        skip=skip,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/api/deliveries/order/{order_id}/tracking", response_model=TrackingSnapshotOut)
def get_order_tracking(
    order_id: int,
    request: Request,
    guest_token: str | None = Query(default=None, max_length=128, description="Jeton de suivi pour une commande invité"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    """Retourne l'état et la dernière position GPS d'une livraison pour le client, l'invité ou le staff autorisé."""
    if guest_token is not None:
        rate_key = f"guest_track:{get_client_ip(request)}"
        guest_order_rate_limiter.check(rate_key, detail="Trop de tentatives d'accès au suivi invité.")
        order = db.get(Order, order_id)
        if (
            order is not None
            and order.delivery is not None
            and order.guest_access_token
            and hmac.compare_digest(guest_token.strip(), order.guest_access_token)
        ):
            return build_tracking_snapshot(order.delivery, event="snapshot")
        guest_order_rate_limiter.record_failure(rate_key)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentification requise")

    resolved = delivery_service.resolve_tracking_actor(db, credentials.credentials)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    actor_type, actor = resolved
    order = db.get(Order, order_id)
    if actor_type == "staff" and isinstance(actor, User) and (set(actor.role_codes) & STAFF_TRACKING_ALL_ROLES):
        if order is None or order.delivery is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Livraison introuvable pour cette commande")
        return build_tracking_snapshot(order.delivery, event="snapshot")

    if (
        order is None
        or order.delivery is None
        or not delivery_service.is_actor_authorized_for_order_tracking(db, actor_type, actor, order)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès non autorisé à ce suivi")

    return build_tracking_snapshot(order.delivery, event="snapshot")


@router.websocket("/api/ws/deliveries/{order_id}")
async def websocket_order_tracking(
    websocket: WebSocket,
    order_id: int,
    token: str | None = Query(default=None, description="Jeton JWT optionnel si non envoyé par message auth"),
    guest_token: str | None = Query(default=None, max_length=128, description="Jeton de suivi invité optionnel"),
):
    """Flux WebSocket diffusant en temps réel la position GPS et les statuts d'une livraison.

    Libère la session base de données immédiatement après l'authentification et la
    construction du snapshot initial. Accepte un jeton JWT ou un jeton invité
    via le premier message JSON {'type': 'auth', 'token'|'guest_token': '...'}.
    """
    if not module_registry.is_enabled("deliveries"):
        await websocket.close(code=1008)
        return

    if not tracking_hub.can_accept(order_id):
        await websocket.close(code=1013)
        return

    initial_snapshot: dict[str, Any] | None = None
    if token is not None or guest_token is not None:
        initial_snapshot = _authenticate_ws_and_snapshot(
            websocket, order_id, token=token, guest_token=guest_token
        )
        if initial_snapshot is None:
            await websocket.close(code=1008)
            return
        if not await tracking_hub.connect(order_id, websocket):
            return
    else:
        await websocket.accept()
        try:
            auth_msg = await asyncio.wait_for(websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SECONDS)
        except Exception:
            await websocket.close(code=1008)
            return
        if not isinstance(auth_msg, dict) or auth_msg.get("type") != "auth":
            await websocket.close(code=1008)
            return
        msg_token = str(auth_msg["token"]) if auth_msg.get("token") else None
        msg_guest = str(auth_msg["guest_token"]) if auth_msg.get("guest_token") else None
        initial_snapshot = _authenticate_ws_and_snapshot(
            websocket, order_id, token=msg_token, guest_token=msg_guest
        )
        if initial_snapshot is None:
            await websocket.close(code=1008)
            return
        if not tracking_hub.register(order_id, websocket):
            await websocket.close(code=1013)
            return

    try:
        await websocket.send_json(initial_snapshot)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        tracking_hub.disconnect(order_id, websocket)
    except Exception:
        tracking_hub.disconnect(order_id, websocket)


@router.get("/api/deliveries", response_model=list[DeliveryOut])
def list_deliveries(
    response: Response,
    status_filter: DeliveryStatus | None = None,
    courier_id: int | None = Query(default=None, gt=0),
    zone_id: int | None = Query(default=None, gt=0),
    order_id: int | None = Query(default=None, gt=0),
    q: str | None = Query(default=None, max_length=120),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Liste les livraisons filtrées et paginées avec masquage PIN hors admin/commercial."""
    items, total = delivery_service.list_deliveries(
        db,
        status_filter=status_filter,
        courier_id=courier_id,
        zone_id=zone_id,
        order_id=order_id,
        q=q,
        skip=skip,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return [delivery_service.serialize_staff_delivery(d, staff) for d in items]


@router.get("/api/deliveries/{delivery_id}", response_model=DeliveryOut)
def get_delivery_detail(
    delivery_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_LIST)),
):
    """Retourne le détail back-office d'une livraison avec masquage PIN hors admin/commercial."""
    delivery = delivery_service.get_delivery_or_404(db, delivery_id)
    return delivery_service.serialize_staff_delivery(delivery, staff)


@router.patch("/api/deliveries/{delivery_id}", response_model=DeliveryOut)
async def update_delivery(
    delivery_id: int,
    payload: DeliveryUpdate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_DISPATCH)),
):
    """Met à jour une livraison sous verrou SQL en appliquant la machine à états et l'audit."""
    delivery = delivery_service.update_delivery(db, delivery_id, payload, staff=staff)
    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="updated"))
    return delivery_service.serialize_staff_delivery(delivery, staff)


@router.post("/api/deliveries/{delivery_id}/start", response_model=CourierDeliveryOut)
async def start_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Démarre la livraison (en_cours) sous verrou SQL, met la commande en livraison et notifie les abonnés."""
    delivery = delivery_service.start_delivery(db, delivery_id, staff=staff)
    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="started"))
    return delivery


@router.post("/api/deliveries/{delivery_id}/location", response_model=TrackingSnapshotOut)
async def push_delivery_location(
    delivery_id: int,
    payload: LocationUpdateRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Enregistre la position GPS du livreur en cours de tournée et la diffuse en temps réel."""
    delivery, snapshot = delivery_service.push_delivery_location(db, delivery_id, payload, staff=staff)
    await tracking_hub.broadcast(delivery.order_id, snapshot)
    return snapshot


@router.post("/api/deliveries/{delivery_id}/confirm", response_model=CourierDeliveryOut)
async def confirm_delivery(
    delivery_id: int,
    payload: DeliveryConfirmRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Confirme la remise au client sous verrou SQL après contrôle strict de l'état et du code PIN."""
    delivery = delivery_service.confirm_delivery(db, delivery_id, payload, staff=staff)
    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="delivered"))
    return delivery


@router.post("/api/deliveries/{delivery_id}/fail", response_model=CourierDeliveryOut)
async def fail_delivery(
    delivery_id: int,
    payload: DeliveryFailRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(DELIVERIES_COURIER_PORTAL)),
):
    """Permet au livreur assigné de déclarer un échec de livraison avec motif journalisé et diffusé."""
    delivery = delivery_service.fail_delivery(db, delivery_id, payload, staff=staff)
    await tracking_hub.broadcast(delivery.order_id, build_tracking_snapshot(delivery, event="failed"))
    return delivery
