"""Routeur REST des webhooks WhatsApp Cloud API (Meta).

Expose la vérification initiale du webhook (GET /api/webhooks/whatsapp) ainsi
que la réception sécurisée par HMAC SHA-256 des messages clients entrants
(POST /api/webhooks/whatsapp).
"""

import json

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.modules import require_module
from app.modules.assistants_whatsapp import whatsapp_service

router = APIRouter(prefix="/api/webhooks/whatsapp", tags=["Automatisation WhatsApp"], dependencies=[Depends(require_module("assistants_whatsapp"))])


@router.get("", response_class=PlainTextResponse)
def verify_whatsapp_webhook(
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
):
    """Répond au défi de vérification Meta lors de l'enregistrement du webhook."""
    if hub_mode == "subscribe" and hub_verify_token == settings.WHATSAPP_VERIFY_TOKEN:
        return PlainTextResponse(content=hub_challenge, status_code=status.HTTP_200_OK)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Jeton de vérification WhatsApp invalide")


class WhatsAppReplyItemOut(BaseModel):
    """Réponse générée pour un message client WhatsApp."""

    customer_id: int
    phone: str
    intent: str
    answer: str
    data: dict[str, Any] = {}


class WhatsAppWebhookAckOut(BaseModel):
    """Accusé de réception du webhook Meta WhatsApp."""

    status: str
    processed: int
    replies: list[WhatsAppReplyItemOut] = []


@router.post("", response_model=WhatsAppWebhookAckOut)
async def receive_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Reçoit les messages WhatsApp entrants après vérification de signature HMAC."""
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")
    if not whatsapp_service.verify_meta_signature(raw_body, signature):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Signature WhatsApp invalide")

    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Charge utile JSON invalide") from exc

    replies = whatsapp_service.process_incoming_webhook(
        db=db,
        payload=payload,
        background_tasks=background_tasks,
    )
    return {"status": "ok", "processed": len(replies), "replies": replies}

