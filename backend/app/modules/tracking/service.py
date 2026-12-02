"""Service métier de collecte et d'analyse comportementale des utilisateurs.

Enregistre les événements de navigation, clics, recherches et temps de
consultation, rattache les sessions anonymes aux comptes clients lors de leur
identification, et agrège les indicateurs d'engagement et d'entonnoir.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from app.models import (
    BehaviorEventType,
    Category,
    Customer,
    Product,
    Promotion,
    UserBehaviorEvent,
)
from app.modules.tracking.schemas import BehaviorEventCreate


def _serialize_metadata(metadata: dict[str, Any] | None) -> str | None:
    if not metadata:
        return None
    raw = json.dumps(metadata, ensure_ascii=False)
    return raw[:2000]


def _sanitize_fk_ids(db: Session, payload: BehaviorEventCreate) -> tuple[int | None, int | None, int | None]:
    """Vérifie l'existence des clés étrangères optionnelles pour éviter les erreurs d'intégrité."""
    product_id = payload.product_id if payload.product_id and db.get(Product, payload.product_id) else None
    category_id = payload.category_id if payload.category_id and db.get(Category, payload.category_id) else None
    promotion_id = payload.promotion_id if payload.promotion_id and db.get(Promotion, payload.promotion_id) else None
    return product_id, category_id, promotion_id


def record_behavior_event(
    db: Session,
    payload: BehaviorEventCreate,
    customer_id: int | None = None,
) -> UserBehaviorEvent:
    """Enregistre un événement comportemental unitaire en base de données."""
    product_id, category_id, promotion_id = _sanitize_fk_ids(db, payload)
    event = UserBehaviorEvent(
        session_id=payload.session_id.strip(),
        customer_id=customer_id,
        event_type=payload.event_type,
        page_path=payload.page_path.strip() if payload.page_path else None,
        element_id=payload.element_id.strip() if payload.element_id else None,
        product_id=product_id,
        category_id=category_id,
        promotion_id=promotion_id,
        search_query=payload.search_query.strip() if payload.search_query else None,
        duration_ms=payload.duration_ms,
        scroll_depth_pct=payload.scroll_depth_pct,
        referrer=payload.referrer.strip() if payload.referrer else None,
        metadata_json=_serialize_metadata(payload.metadata),
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def record_behavior_batch(
    db: Session,
    events: list[BehaviorEventCreate],
    customer_id: int | None = None,
) -> int:
    """Enregistre un lot d'événements comportementaux dans une seule transaction."""
    product_ids = {e.product_id for e in events if e.product_id is not None}
    category_ids = {e.category_id for e in events if e.category_id is not None}
    promotion_ids = {e.promotion_id for e in events if e.promotion_id is not None}

    valid_products = (
        set(db.scalars(select(Product.id).where(Product.id.in_(product_ids))).all()) if product_ids else set()
    )
    valid_categories = (
        set(db.scalars(select(Category.id).where(Category.id.in_(category_ids))).all()) if category_ids else set()
    )
    valid_promotions = (
        set(db.scalars(select(Promotion.id).where(Promotion.id.in_(promotion_ids))).all()) if promotion_ids else set()
    )

    records: list[UserBehaviorEvent] = []
    for item in events:
        records.append(
            UserBehaviorEvent(
                session_id=item.session_id.strip(),
                customer_id=customer_id,
                event_type=item.event_type,
                page_path=item.page_path.strip() if item.page_path else None,
                element_id=item.element_id.strip() if item.element_id else None,
                product_id=item.product_id if item.product_id in valid_products else None,
                category_id=item.category_id if item.category_id in valid_categories else None,
                promotion_id=item.promotion_id if item.promotion_id in valid_promotions else None,
                search_query=item.search_query.strip() if item.search_query else None,
                duration_ms=item.duration_ms,
                scroll_depth_pct=item.scroll_depth_pct,
                referrer=item.referrer.strip() if item.referrer else None,
                metadata_json=_serialize_metadata(item.metadata),
            )
        )

    db.add_all(records)
    db.commit()
    return len(records)


def link_session_to_customer(db: Session, session_id: str, customer_id: int) -> int:
    """Rattache rétroactivement les événements anonymes d'une session à un client."""
    cleaned = session_id.strip()
    if not cleaned:
        return 0
    res = cast(
        CursorResult[Any],
        db.execute(
            update(UserBehaviorEvent)
            .where(
                UserBehaviorEvent.session_id == cleaned,
                UserBehaviorEvent.customer_id.is_(None),
            )
            .values(customer_id=customer_id)
        ),
    )
    db.commit()
    return int(res.rowcount or 0)


def anonymize_customer_behavior(db: Session, customer_id: int) -> int:
    """Dissocie et anonymise les événements comportementaux d'un client (droit à l'oubli)."""
    res = cast(
        CursorResult[Any],
        db.execute(
            update(UserBehaviorEvent)
            .where(UserBehaviorEvent.customer_id == customer_id)
            .values(
                customer_id=None,
                search_query=None,
                metadata_json=None,
            )
        ),
    )
    db.commit()
    return int(res.rowcount or 0)


def get_behavior_analytics_summary(
    db: Session,
    days: int = 30,
    top_n: int = 10,
) -> dict[str, Any]:
    """Agrège les indicateurs d'activité, d'attention et de conversion sur la période."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    events = list(
        db.scalars(
            select(UserBehaviorEvent).where(UserBehaviorEvent.created_at >= since)
        ).all()
    )

    sessions = {e.session_id for e in events}
    identified_customers = {e.customer_id for e in events if e.customer_id is not None}
    events_by_type = Counter(e.event_type.value for e in events)

    product_views: Counter[int] = Counter()
    product_dwell_ms: dict[int, list[int]] = defaultdict(list)
    clicked_elements: Counter[str] = Counter()
    searches: Counter[str] = Counter()

    funnel_sessions: dict[str, set[str]] = {
        "product_view": set(),
        "add_to_cart": set(),
        "checkout_start": set(),
        "order_completed": set(),
    }

    for ev in events:
        if ev.event_type == BehaviorEventType.PRODUCT_VIEW and ev.product_id is not None:
            product_views[ev.product_id] += 1
            funnel_sessions["product_view"].add(ev.session_id)
            if ev.duration_ms is not None:
                product_dwell_ms[ev.product_id].append(ev.duration_ms)
        elif ev.event_type == BehaviorEventType.PRODUCT_DWELL and ev.product_id is not None:
            if ev.duration_ms is not None:
                product_dwell_ms[ev.product_id].append(ev.duration_ms)
        elif ev.event_type == BehaviorEventType.CLICK and ev.element_id:
            clicked_elements[ev.element_id] += 1
        elif ev.event_type == BehaviorEventType.SEARCH and ev.search_query:
            searches[ev.search_query.lower()] += 1
        elif ev.event_type == BehaviorEventType.ADD_TO_CART:
            funnel_sessions["add_to_cart"].add(ev.session_id)
        elif ev.event_type == BehaviorEventType.CHECKOUT_START:
            funnel_sessions["checkout_start"].add(ev.session_id)
        elif ev.event_type == BehaviorEventType.ORDER_COMPLETED:
            funnel_sessions["order_completed"].add(ev.session_id)

    all_product_ids = set(product_views.keys()) | set(product_dwell_ms.keys())
    products_map: dict[int, str] = {}
    if all_product_ids:
        for prod in db.scalars(select(Product).where(Product.id.in_(all_product_ids))).all():
            products_map[prod.id] = prod.name

    top_viewed = [
        {
            "product_id": pid,
            "product_name": products_map.get(pid, f"Produit #{pid}"),
            "views_count": count,
        }
        for pid, count in product_views.most_common(top_n)
    ]

    engaged_rows: list[dict[str, Any]] = []
    for pid, durations in product_dwell_ms.items():
        if not durations:
            continue
        total_ms = sum(durations)
        avg_ms = round(total_ms / len(durations), 1)
        engaged_rows.append(
            {
                "product_id": pid,
                "product_name": products_map.get(pid, f"Produit #{pid}"),
                "dwell_samples": len(durations),
                "avg_duration_ms": avg_ms,
                "total_duration_ms": total_ms,
                "views_count": product_views.get(pid, 0),
            }
        )
    engaged_rows.sort(key=lambda r: (r["total_duration_ms"], r["avg_duration_ms"]), reverse=True)

    pv_count = len(funnel_sessions["product_view"])
    atc_count = len(funnel_sessions["add_to_cart"])
    chk_count = len(funnel_sessions["checkout_start"])
    ord_count = len(funnel_sessions["order_completed"])

    return {
        "period_days": days,
        "total_events": len(events),
        "unique_sessions": len(sessions),
        "identified_customers": len(identified_customers),
        "events_by_type": dict(events_by_type),
        "top_viewed_products": top_viewed,
        "top_engaged_products": engaged_rows[:top_n],
        "top_clicked_elements": [
            {"element_id": el, "clicks_count": cnt} for el, cnt in clicked_elements.most_common(top_n)
        ],
        "top_searches": [
            {"query": q, "count": cnt} for q, cnt in searches.most_common(top_n)
        ],
        "conversion_funnel": {
            "product_view_sessions": pv_count,
            "add_to_cart_sessions": atc_count,
            "checkout_start_sessions": chk_count,
            "order_completed_sessions": ord_count,
            "view_to_cart_rate_pct": round((atc_count / pv_count) * 100, 2) if pv_count else 0.0,
            "cart_to_order_rate_pct": round((ord_count / atc_count) * 100, 2) if atc_count else 0.0,
        },
    }


def get_customer_behavior_profile(
    db: Session,
    customer: Customer,
    days: int = 90,
) -> dict[str, Any]:
    """Construit le profil d'intérêt comportemental d'un client spécifique."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    events = list(
        db.scalars(
            select(UserBehaviorEvent)
            .where(
                UserBehaviorEvent.customer_id == customer.id,
                UserBehaviorEvent.created_at >= since,
            )
            .order_by(UserBehaviorEvent.created_at.desc())
        ).all()
    )

    product_views: Counter[int] = Counter()
    product_dwell_ms: dict[int, int] = defaultdict(int)
    recent_searches: list[str] = []
    recent_clicks: list[str] = []

    for ev in events:
        if ev.product_id is not None:
            if ev.event_type == BehaviorEventType.PRODUCT_VIEW:
                product_views[ev.product_id] += 1
            if ev.duration_ms is not None:
                product_dwell_ms[ev.product_id] += ev.duration_ms
        if ev.event_type == BehaviorEventType.SEARCH and ev.search_query and ev.search_query not in recent_searches:
            recent_searches.append(ev.search_query)
        if ev.event_type == BehaviorEventType.CLICK and ev.element_id and len(recent_clicks) < 15:
            recent_clicks.append(ev.element_id)

    product_ids = set(product_views.keys()) | set(product_dwell_ms.keys())
    products_map: dict[int, str] = {}
    if product_ids:
        for prod in db.scalars(select(Product).where(Product.id.in_(product_ids))).all():
            products_map[prod.id] = prod.name

    interests = [
        {
            "product_id": pid,
            "product_name": products_map.get(pid, f"Produit #{pid}"),
            "views_count": product_views.get(pid, 0),
            "total_duration_ms": product_dwell_ms.get(pid, 0),
        }
        for pid in product_ids
    ]
    interests.sort(key=lambda r: (r["total_duration_ms"], r["views_count"]), reverse=True)

    return {
        "customer_id": customer.id,
        "customer_name": f"{customer.first_name} {customer.last_name}",
        "period_days": days,
        "total_events": len(events),
        "product_interests": interests[:10],
        "recent_searches": recent_searches[:10],
        "recent_clicks": recent_clicks,
    }

