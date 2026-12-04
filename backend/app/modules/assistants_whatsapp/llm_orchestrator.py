"""Orchestrateur hybride multi-LLM et bascule automatique pour l'assistant WhatsApp.

Gère plusieurs fournisseurs d'API LLM (Gemini, OpenAI, Anthropic, et fournisseur
personnalisé compatible OpenAI) avec bascule manuelle (paramètres ShopSettings),
bascule automatique en cascade entre fournisseurs via coupe-circuit par
fournisseur, et repli transparent vers l'assistant métier intégré au backend.
"""

import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.http_client import post_json
from app.models import Customer, Product, ShopSettings
from app.modules.assistants_whatsapp import assistant_service

logger = logging.getLogger("bakery_api")

SUPPORTED_LLM_PROVIDERS: tuple[str, ...] = ("gemini", "openai", "anthropic", "custom")


class ProviderCircuitBreaker:
    """Coupe-circuit thread-safe par fournisseur LLM avec compteurs d'observabilité."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 300.0) -> None:
        self._lock = threading.Lock()
        self._failure_threshold = failure_threshold
        self._cooldown_seconds = cooldown_seconds
        self.reset()

    def reset(self) -> None:
        """Réinitialise les compteurs et ferme tous les circuits."""
        with self._lock:
            self._consecutive_failures: dict[str, int] = {p: 0 for p in SUPPORTED_LLM_PROVIDERS}
            self._open_until: dict[str, float] = {p: 0.0 for p in SUPPORTED_LLM_PROVIDERS}
            self._llm_calls_total = 0
            self._llm_success_total = 0
            self._llm_provider_switches_total = 0
            self._rule_fallbacks_total = 0
            self._last_provider_used: str | None = None
            self._last_fallback_reason: str | None = None

    def is_open(self, provider: str) -> bool:
        """Indique si le circuit d'un fournisseur est actuellement ouvert."""
        with self._lock:
            return time.monotonic() < self._open_until.get(provider, 0.0)

    def record_call(self) -> None:
        """Incrémente le compteur global d'appels LLM."""
        with self._lock:
            self._llm_calls_total += 1

    def record_success(self, provider: str, *, switched: bool = False) -> None:
        """Réinitialise le compteur d'échecs d'un fournisseur après un appel réussi."""
        with self._lock:
            self._consecutive_failures[provider] = 0
            self._open_until[provider] = 0.0
            self._llm_success_total += 1
            if switched:
                self._llm_provider_switches_total += 1
            self._last_provider_used = provider

    def record_failure(self, provider: str, reason: str) -> bool:
        """Enregistre un échec et ouvre le circuit si le seuil est atteint."""
        with self._lock:
            count = self._consecutive_failures.get(provider, 0) + 1
            self._consecutive_failures[provider] = count
            self._last_fallback_reason = f"{provider}: {reason}"
            if count >= self._failure_threshold:
                self._open_until[provider] = time.monotonic() + self._cooldown_seconds
                return True
            return False

    def record_rule_fallback(self, reason: str) -> None:
        """Enregistre une bascule automatique vers l'assistant métier intégré."""
        with self._lock:
            self._rule_fallbacks_total += 1
            self._last_fallback_reason = reason

    def snapshot(self) -> dict[str, Any]:
        """Retourne l'état des circuits et compteurs d'orchestration."""
        now = time.monotonic()
        with self._lock:
            circuits = {
                p: {
                    "state": "open" if now < self._open_until.get(p, 0.0) else "closed",
                    "consecutive_failures": self._consecutive_failures.get(p, 0),
                    "cooldown_remaining_seconds": round(max(0.0, self._open_until.get(p, 0.0) - now), 1),
                }
                for p in SUPPORTED_LLM_PROVIDERS
            }
            return {
                "llm_calls_total": self._llm_calls_total,
                "llm_success_total": self._llm_success_total,
                "llm_provider_switches_total": self._llm_provider_switches_total,
                "rule_fallbacks_total": self._rule_fallbacks_total,
                "last_provider_used": self._last_provider_used,
                "last_fallback_reason": self._last_fallback_reason,
                "circuits": circuits,
            }


llm_circuit_breaker = ProviderCircuitBreaker()


def is_provider_configured(provider: str) -> bool:
    """Indique si un fournisseur LLM dispose des variables d'environnement requises."""
    p = provider.lower()
    if p == "gemini":
        return bool(settings.GEMINI_API_KEY.strip() and settings.GEMINI_MODEL.strip())
    if p == "openai":
        return bool(settings.OPENAI_API_KEY.strip() and settings.OPENAI_MODEL.strip())
    if p == "anthropic":
        return bool(settings.ANTHROPIC_API_KEY.strip() and settings.ANTHROPIC_MODEL.strip())
    if p == "custom":
        return bool(
            settings.CUSTOM_LLM_API_KEY.strip()
            and settings.CUSTOM_LLM_MODEL.strip()
            and settings.CUSTOM_LLM_API_BASE_URL.strip()
        )
    return False


def _get_provider_model(provider: str) -> str:
    """Retourne le nom de modèle configuré pour un fournisseur."""
    p = provider.lower()
    if p == "gemini":
        return settings.GEMINI_MODEL
    if p == "openai":
        return settings.OPENAI_MODEL
    if p == "anthropic":
        return settings.ANTHROPIC_MODEL
    if p == "custom":
        return settings.CUSTOM_LLM_MODEL
    return ""


def _build_candidate_providers(cfg: ShopSettings | None) -> list[str]:
    """Construit la liste ordonnée des fournisseurs LLM configurés à tenter."""
    primary = (cfg.whatsapp_llm_primary_provider if cfg else "gemini").strip().lower()
    raw_order = (
        cfg.whatsapp_llm_fallback_order
        if (cfg and cfg.whatsapp_llm_fallback_order)
        else ",".join(SUPPORTED_LLM_PROVIDERS)
    )
    ordered: list[str] = []
    if primary in SUPPORTED_LLM_PROVIDERS:
        ordered.append(primary)
    for token in raw_order.split(","):
        name = token.strip().lower()
        if name in SUPPORTED_LLM_PROVIDERS and name not in ordered:
            ordered.append(name)
    return [p for p in ordered if is_provider_configured(p)]


def _build_grounded_system_prompt(db: Session, cfg: ShopSettings | None) -> str:
    """Construit l'instruction système bornée sur les données réelles de l'atelier."""
    shop_name = cfg.shop_name if cfg else "Atelier Pâtisserie"
    products = list(
        db.scalars(
            select(Product)
            .where(Product.is_active.is_(True), Product.is_available.is_(True))
            .order_by(Product.is_featured.desc(), Product.id.asc())
            .limit(20)
        ).all()
    )
    catalog_str = (
        ", ".join(f"{p.name} ({float(p.base_price):.0f} FCFA)" for p in products)
        if products
        else "Catalogue vide"
    )
    return (
        f"Tu es l'assistant WhatsApp de '{shop_name}'. "
        f"Catalogue réel disponible : {catalog_str}. "
        "Ne jamais inventer un prix, un produit ou une confirmation de commande. "
        "Réponds UNIQUEMENT en JSON valide de la forme : "
        '{"normalized_command": "<commande claire pour le moteur métier ou null>", "direct_reply": "<réponse courte en français ou null>"}. '
        "Si le client veut commander, consulter le catalogue, un prix, une promo, un suivi, payer ou annuler, "
        "renseigne 'normalized_command' (ex: 'Je veux commander 2 Tarte Citron') et mets 'direct_reply' à null."
    )


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extrait un objet JSON structuré depuis la sortie texte d'un LLM."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(line for line in lines if not line.strip().startswith("```")).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def call_llm_provider(
    provider: str,
    *,
    system_prompt: str,
    user_message: str,
    timeout_seconds: float = 8.0,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Appelle un fournisseur LLM spécifique et retourne (succes, json_extrait, erreur)."""
    p = provider.lower()
    if p == "gemini":
        clean_model = settings.GEMINI_MODEL.strip()
        if clean_model.startswith("models/"):
            clean_model = clean_model[len("models/") :]
        if ":" in clean_model:
            clean_model = clean_model.split(":", 1)[0]
        url = (
            f"{settings.GEMINI_API_BASE_URL.rstrip('/')}/models/"
            f"{clean_model}:generateContent?key={settings.GEMINI_API_KEY}"
        )
        ok, _code, body, err = post_json(
            url,
            payload={
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_message}]}],
                "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
            },
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if not ok or not body:
            return False, None, err or "Échec Gemini"
        candidates = body.get("candidates") or []
        try:
            text = candidates[0]["content"]["parts"][0]["text"]
        except (IndexError, KeyError, TypeError):
            return False, None, "Réponse Gemini mal formée"
        parsed = _extract_json_object(str(text))
        return (True, parsed, None) if parsed is not None else (False, None, "JSON Gemini invalide")

    if p in ("openai", "custom"):
        base_url = settings.OPENAI_API_BASE_URL if p == "openai" else settings.CUSTOM_LLM_API_BASE_URL
        api_key = settings.OPENAI_API_KEY if p == "openai" else settings.CUSTOM_LLM_API_KEY
        model = settings.OPENAI_MODEL if p == "openai" else settings.CUSTOM_LLM_MODEL
        url = f"{base_url.rstrip('/')}/chat/completions"
        ok, _code, body, err = post_json(
            url,
            payload={
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
            },
            headers={"Authorization": f"Bearer {api_key}"},
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if not ok or not body:
            return False, None, err or f"Échec {p}"
        try:
            text = body["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError):
            return False, None, f"Réponse {p} mal formée"
        parsed = _extract_json_object(str(text))
        return (True, parsed, None) if parsed is not None else (False, None, f"JSON {p} invalide")

    if p == "anthropic":
        url = f"{settings.ANTHROPIC_API_BASE_URL.rstrip('/')}/messages"
        ok, _code, body, err = post_json(
            url,
            payload={
                "model": settings.ANTHROPIC_MODEL,
                "max_tokens": 400,
                "temperature": 0.1,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_message}],
            },
            headers={
                "x-api-key": settings.ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
            },
            timeout_seconds=timeout_seconds,
            max_retries=1,
        )
        if not ok or not body:
            return False, None, err or "Échec Anthropic"
        try:
            text = body["content"][0]["text"]
        except (IndexError, KeyError, TypeError):
            return False, None, "Réponse Anthropic mal formée"
        parsed = _extract_json_object(str(text))
        return (True, parsed, None) if parsed is not None else (False, None, "JSON Anthropic invalide")

    return False, None, f"Fournisseur LLM inconnu : {provider}"


def get_engine_status(db: Session) -> dict[str, Any]:
    """Retourne l'état complet des moteurs d'assistant WhatsApp sans exposer de secrets."""
    cfg = db.get(ShopSettings, 1)
    llm_enabled = cfg.whatsapp_llm_enabled if cfg is not None else False
    rule_enabled = cfg.whatsapp_rule_assistant_enabled if cfg is not None else True
    primary = cfg.whatsapp_llm_primary_provider if cfg is not None else "gemini"
    fallback_order = (
        cfg.whatsapp_llm_fallback_order
        if (cfg is not None and cfg.whatsapp_llm_fallback_order)
        else ",".join(SUPPORTED_LLM_PROVIDERS)
    )
    timeout_s = cfg.whatsapp_llm_timeout_seconds if cfg is not None else 8

    if llm_enabled and rule_enabled:
        active_mode = "hybrid_auto"
    elif llm_enabled:
        active_mode = "llm_only"
    elif rule_enabled:
        active_mode = "rule_based_only"
    else:
        active_mode = "disabled"

    cb_state = llm_circuit_breaker.snapshot()
    providers_info = {
        p: {
            "configured": is_provider_configured(p),
            "model": _get_provider_model(p),
            **cb_state["circuits"][p],
        }
        for p in SUPPORTED_LLM_PROVIDERS
    }
    return {
        "active_mode": active_mode,
        "whatsapp_llm_enabled": llm_enabled,
        "whatsapp_rule_assistant_enabled": rule_enabled,
        "primary_provider": primary,
        "fallback_order": [tok.strip() for tok in fallback_order.split(",") if tok.strip()],
        "timeout_seconds": timeout_s,
        "providers": providers_info,
        "metrics": {
            "llm_calls_total": cb_state["llm_calls_total"],
            "llm_success_total": cb_state["llm_success_total"],
            "llm_provider_switches_total": cb_state["llm_provider_switches_total"],
            "rule_fallbacks_total": cb_state["rule_fallbacks_total"],
            "last_provider_used": cb_state["last_provider_used"],
            "last_fallback_reason": cb_state["last_fallback_reason"],
        },
    }


def answer_whatsapp_customer_hybrid(
    db: Session,
    *,
    question: str,
    customer: Customer,
) -> dict[str, Any] | None:
    """Orchestre la réponse client WhatsApp entre APIs LLM multi-fournisseurs et assistant métier.

    Retourne None uniquement si les deux moteurs sont désactivés par l'administrateur.
    """
    cfg = db.get(ShopSettings, 1)
    llm_enabled = cfg.whatsapp_llm_enabled if cfg is not None else False
    rule_enabled = cfg.whatsapp_rule_assistant_enabled if cfg is not None else True
    timeout_seconds = float(cfg.whatsapp_llm_timeout_seconds if cfg is not None else 8)

    if not llm_enabled and not rule_enabled:
        return None

    if llm_enabled:
        candidates = _build_candidate_providers(cfg)
        system_prompt = _build_grounded_system_prompt(db, cfg)
        primary = (cfg.whatsapp_llm_primary_provider if cfg else "gemini").strip().lower()
        failure_reasons: list[str] = []

        for provider in candidates:
            if llm_circuit_breaker.is_open(provider):
                failure_reasons.append(f"{provider}: circuit_open")
                continue

            llm_circuit_breaker.record_call()
            ok, parsed, err = call_llm_provider(
                provider,
                system_prompt=system_prompt,
                user_message=question,
                timeout_seconds=timeout_seconds,
            )
            if ok and parsed is not None:
                llm_circuit_breaker.record_success(provider, switched=(provider != primary))
                normalized_cmd = parsed.get("normalized_command")
                direct_reply = parsed.get("direct_reply")

                if isinstance(normalized_cmd, str) and normalized_cmd.strip():
                    reply = assistant_service.answer_customer_question(
                        db=db,
                        question=normalized_cmd.strip(),
                        customer=customer,
                        channel="whatsapp",
                    )
                    reply["data"] = {
                        **reply.get("data", {}),
                        "engine_used": "llm",
                        "llm_provider": provider,
                    }
                    return reply

                if isinstance(direct_reply, str) and direct_reply.strip():
                    return {
                        "assistant": "customer",
                        "intent": "llm_direct_reply",
                        "answer": direct_reply.strip(),
                        "data": {"engine_used": "llm", "llm_provider": provider},
                        "suggestions": ["Quels sont vos produits disponibles ?"],
                    }

                llm_circuit_breaker.record_failure(provider, "empty_structured_output")
                failure_reasons.append(f"{provider}: empty_structured_output")
            else:
                reason = err or "provider_error"
                llm_circuit_breaker.record_failure(provider, reason)
                failure_reasons.append(f"{provider}: {reason}")
                logger.warning("whatsapp_llm_provider_failed", extra={"provider": provider, "reason": reason})

        fallback_reason = "; ".join(failure_reasons) if failure_reasons else "no_configured_llm_provider"
        if rule_enabled:
            llm_circuit_breaker.record_rule_fallback(fallback_reason)
            reply = assistant_service.answer_customer_question(
                db=db,
                question=question,
                customer=customer,
                channel="whatsapp",
            )
            reply["data"] = {
                **reply.get("data", {}),
                "engine_used": "rule_based_fallback",
                "fallback_reason": fallback_reason,
            }
            return reply

        return {
            "assistant": "customer",
            "intent": "assistant_unavailable",
            "answer": (
                "Notre assistant intelligent est momentanément indisponible. "
                "Un membre de l'atelier prendra le relais rapidement."
            ),
            "data": {"engine_used": "unavailable", "fallback_reason": fallback_reason},
            "suggestions": [],
        }

    # Mode assistant métier intégré uniquement
    reply = assistant_service.answer_customer_question(
        db=db,
        question=question,
        customer=customer,
        channel="whatsapp",
    )
    reply["data"] = {**reply.get("data", {}), "engine_used": "rule_based"}
    return reply

