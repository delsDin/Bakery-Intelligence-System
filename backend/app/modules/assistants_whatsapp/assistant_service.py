"""Service d'assistants intelligents distincts pour les clients et le personnel.

Fournit deux moteurs d'assistance en lecture seule strictement isolés :
1. Assistant client : répond sur le catalogue, les prix, les promotions actives,
   les zones de livraison, les horaires, les recommandations et (si le client
   est authentifié) ses propres commandes, soldes et récompenses fidélité.
2. Assistant personnel : répond aux membres de l'atelier selon leurs rôles
   cumulables (chiffre d'affaires, commandes en attente, alertes stock, besoins
   de production, clients RFM, prévisions et performance des promotions).
"""

from datetime import datetime, timezone
from decimal import Decimal
import unicodedata
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.modules import module_registry
from app.models import (
    Customer,
    Delivery,
    DeliveryStatus,
    DeliveryZone,
    Expense,
    Ingredient,
    LoyaltyReward,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Product,
    Promotion,
    ShopSettings,
    User,
)
from app.modules.analytics_ml import ml_service
from app.modules.assistants_whatsapp import (
    actions_service as assistant_actions_service,
    customer_operations_service,
    knowledge_service,
)
from app.modules.production_inventory import service as inventory_service

EXCLUDED_STATUSES: tuple[OrderStatus, ...] = (OrderStatus.CANCELLED, OrderStatus.REFUSED)


def _normalize_text(text: str) -> str:
    """Supprime les accents et met la question en minuscules pour la détection d'intention."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    """Indique si au moins un mot clé apparaît dans le texte normalisé."""
    return any(kw in text for kw in keywords)


def answer_customer_question(
    db: Session,
    question: str,
    customer: Customer | None = None,
    channel: str = "web",
) -> dict[str, Any]:
    """Traite une question ou une commande conversationnelle d'un visiteur ou client.

    Ne divulgue jamais de données internes (marges, coûts, stocks, dépenses)
    ni d'informations appartenant à d'autres clients.
    """
    order_flow_reply = assistant_actions_service.try_handle_customer_order_flow(
        db=db,
        question=question,
        customer=customer,
        channel=channel,
    )
    if order_flow_reply is not None:
        return order_flow_reply

    reply = answer_customer_info_or_operation(db=db, question=question, customer=customer)
    reminder = assistant_actions_service.get_pending_step_prompt(db=db, customer=customer, channel=channel)
    if reminder and reminder not in reply["answer"]:
        reply = {**reply, "answer": f"{reply['answer']}\n\n{reminder}"}
    return reply


def _resolve_public_product_image_url(image_url: str | None) -> str | None:
    """Résout l'URL publique HTTP/HTTPS d'une image produit si disponible."""
    raw = (image_url or "").strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if not base:
        return None
    path = raw if raw.startswith("/") else f"/{raw}"
    return f"{base}{path}"


def build_product_photo_reply(
    db: Session,
    product_query: str,
    customer: Customer | None = None,
    channel: str = "whatsapp",
) -> dict[str, Any]:
    """Construit une réponse incluant la photo d'un produit du catalogue si disponible."""
    norm_q = _normalize_text(product_query)
    matched = assistant_actions_service._find_matching_product(db, norm_q)
    if matched is None:
        reply: dict[str, Any] = {
            "assistant": "customer",
            "intent": "product_photo_not_found",
            "answer": "Je n'ai pas trouvé ce produit dans notre catalogue. Quel produit souhaitez-vous voir en photo ?",
            "data": {"media_images": []},
            "suggestions": ["Quels sont vos produits disponibles ?"],
        }
    else:
        public_url = _resolve_public_product_image_url(matched.image_url)
        caption = f"{matched.name} : à partir de {float(matched.base_price):.0f} FCFA"
        if public_url is None:
            reply = {
                "assistant": "customer",
                "intent": "product_photo_unavailable",
                "answer": (
                    f"Nous n'avons pas encore de photo disponible pour {matched.name} "
                    f"(à partir de {float(matched.base_price):.0f} FCFA)."
                ),
                "data": {"product_id": matched.id, "product_name": matched.name, "media_images": []},
                "suggestions": [f"Je veux commander 1 {matched.name}"],
            }
        else:
            reply = {
                "assistant": "customer",
                "intent": "product_photo",
                "answer": f"Voici la photo de notre {matched.name} (à partir de {float(matched.base_price):.0f} FCFA).",
                "data": {
                    "product_id": matched.id,
                    "product_name": matched.name,
                    "media_images": [{"url": public_url, "caption": caption}],
                },
                "suggestions": [f"Je veux commander 1 {matched.name}"],
            }

    reminder = assistant_actions_service.get_pending_step_prompt(db=db, customer=customer, channel=channel)
    if reminder and reminder not in reply["answer"]:
        reply = {**reply, "answer": f"{reply['answer']}\n\n{reminder}"}
    return reply


def answer_customer_info_or_operation(
    db: Session,
    question: str,
    customer: Customer | None = None,
) -> dict[str, Any]:
    """Répond aux questions d'information et opérations étendues sans casser un brouillon en cours."""
    extended_reply = customer_operations_service.try_handle_extended_customer_operation(
        db=db,
        question=question,
        customer=customer,
    )
    if extended_reply is not None:
        return extended_reply

    norm_photo = _normalize_text(question)
    if _contains_any(norm_photo, ("photo", "image", "montre", "voir le ", "voir la ", "apercu")):
        return build_product_photo_reply(db=db, product_query=question, customer=customer)

    if _contains_any(
        norm_photo,
        ("allergen", "allergie", "gluten", "lactose", "halal", "alcool", "conserv", "frigo", "mariage", "bapteme", "parts"),
    ):
        kb_docs = knowledge_service.search_knowledge(question, top_k=1)
        if kb_docs:
            return {
                "assistant": "customer",
                "intent": "knowledge_answer",
                "answer": knowledge_service.format_knowledge_excerpt(kb_docs),
                "data": {"knowledge_slugs": [d.slug for d in kb_docs]},
                "suggestions": ["Quels sont vos produits disponibles ?", "Parler à un conseiller humain"],
            }

    norm = _normalize_text(question)

    # 1. Suivi des commandes personnelles et soldes
    if _contains_any(norm, ("ma commande", "mes commandes", "suivi", "solde", "acompte", "payer", "reste a payer")):
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "customer_orders_auth_required",
                "answer": (
                    "Pour consulter le suivi de vos commandes ou votre solde restant, "
                    "veuillez vous connecter à votre espace client avec votre numéro de téléphone."
                ),
                "data": {"requires_login": True},
                "suggestions": [
                    "Quels sont vos produits disponibles ?",
                    "Quelles sont les promotions en cours ?",
                    "Quels sont vos frais et zones de livraison ?",
                ],
            }

        orders = list(
            db.scalars(
                select(Order)
                .where(Order.customer_id == customer.id)
                .order_by(Order.created_at.desc())
                .limit(5)
            ).all()
        )
        if not orders:
            return {
                "assistant": "customer",
                "intent": "customer_orders",
                "answer": "Vous n'avez encore passé aucune commande chez nous. Découvrez notre catalogue pour commencer.",
                "data": {"orders": [], "total_balance_due": 0.0},
                "suggestions": [
                    "Que me recommandez-vous ?",
                    "Quelles sont les promotions actives ?",
                ],
            }

        total_due = sum(
            (o.balance_due for o in orders if o.status not in EXCLUDED_STATUSES),
            Decimal("0.00"),
        )
        latest = orders[0]
        summary = (
            f"Vous avez {len(orders)} commande(s) récente(s). "
            f"La dernière ({latest.reference}) est au statut '{latest.status.value}' "
            f"pour un total de {float(latest.total_amount):.0f} FCFA "
            f"(solde restant sur cette commande : {float(latest.balance_due):.0f} FCFA)."
        )
        return {
            "assistant": "customer",
            "intent": "customer_orders",
            "answer": summary,
            "data": {
                "total_balance_due": float(total_due),
                "orders": [
                    {
                        "reference": o.reference,
                        "status": o.status.value,
                        "total_amount": float(o.total_amount),
                        "balance_due": float(o.balance_due),
                    }
                    for o in orders
                ],
            },
            "suggestions": [
                "Où en sont mes récompenses de fidélité ?",
                "Que me recommandez-vous ?",
            ],
        }

    # 2. Programme de fidélité et récompenses
    if _contains_any(norm, ("fidelite", "recompense", "points", "cadeau")):
        cfg = db.get(ShopSettings, 1)
        threshold = cfg.loyalty_orders_threshold if cfg else 5
        reward_desc = cfg.loyalty_reward_description if cfg else "Un coffret de 6 cupcakes offert"
        if customer is None:
            return {
                "assistant": "customer",
                "intent": "loyalty_info",
                "answer": (
                    f"Notre programme de fidélité offre '{reward_desc}' toutes les {threshold} commandes terminées. "
                    "Connectez-vous pour consulter votre progression personnelle."
                ),
                "data": {"threshold": threshold, "reward_description": reward_desc},
                "suggestions": ["Quels sont vos produits ?", "Quelles sont les promotions en cours ?"],
            }

        completed_count = db.scalar(
            select(func.count(Order.id)).where(
                Order.customer_id == customer.id,
                Order.status == OrderStatus.COMPLETED,
            )
        ) or 0
        rewards = list(
            db.scalars(select(LoyaltyReward).where(LoyaltyReward.customer_id == customer.id)).all()
        )
        remainder = completed_count % threshold
        remaining = threshold - remainder if (remainder > 0 or completed_count == 0) else threshold
        return {
            "assistant": "customer",
            "intent": "customer_loyalty",
            "answer": (
                f"Vous avez {completed_count} commande(s) terminée(s) et {len(rewards)} récompense(s) débloquée(s). "
                f"Il vous reste {remaining} commande(s) pour obtenir : {reward_desc}."
            ),
            "data": {
                "completed_orders_count": completed_count,
                "threshold": threshold,
                "orders_until_next_reward": remaining,
                "rewards_count": len(rewards),
            },
            "suggestions": ["Où en sont mes commandes ?", "Que me recommandez-vous ?"],
        }

    # 3. Promotions actives
    if _contains_any(norm, ("promo", "reduction", "remise", "offre", "code")):
        now = datetime.now(timezone.utc)
        promos = (
            list(
                db.scalars(
                    select(Promotion)
                    .where(
                        Promotion.is_public.is_(True),
                        Promotion.is_active.is_(True),
                        Promotion.start_date <= now,
                        Promotion.end_date >= now,
                        or_(Promotion.max_uses.is_(None), Promotion.current_uses < Promotion.max_uses),
                    )
                    .order_by(Promotion.end_date.asc())
                ).all()
            )
            if module_registry.is_enabled("promotions")
            else []
        )
        if not promos:
            return {
                "assistant": "customer",
                "intent": "promotions",
                "answer": "Aucune promotion n'est active pour le moment, mais de nouvelles offres arrivent régulièrement.",
                "data": {"promotions": []},
                "suggestions": ["Quels sont vos produits ?", "Quels sont vos horaires ?"],
            }
        details = "\n".join(
            f"- {p.name} (code {p.code})" if p.code else f"- {p.name}" for p in promos[:5]
        )
        return {
            "assistant": "customer",
            "intent": "promotions",
            "answer": f"Nous avons {len(promos)} offre(s) active(s) :\n{details}",
            "data": {
                "promotions": [
                    {
                        "name": p.name,
                        "code": p.code,
                        "discount_type": p.discount_type.value,
                        "discount_value": float(p.discount_value),
                    }
                    for p in promos
                ]
            },
            "suggestions": ["Quels sont vos produits ?", "Comment fonctionne la livraison ?"],
        }

    # 4. Livraison, zones, tarifs et délais
    if _contains_any(norm, ("livraison", "livrer", "zone", "frais", "retrait", "delai", "horaire", "ouvert", "adresse", "contact")):
        deliveries_enabled = module_registry.is_enabled("deliveries")
        zones = (
            list(
                db.scalars(
                    select(DeliveryZone).where(DeliveryZone.is_active.is_(True)).order_by(DeliveryZone.name)
                ).all()
            )
            if deliveries_enabled
            else []
        )
        cfg = db.get(ShopSettings, 1)
        opening = cfg.opening_hours if cfg and cfg.opening_hours else "Horaires disponibles sur la page contact"
        min_hours = cfg.min_order_hours if cfg else 24
        if not deliveries_enabled:
            answer = (
                f"Le retrait à l'atelier est disponible (la livraison est actuellement désactivée).\n"
                f"Délai minimum de commande : {min_hours}h.\n"
                f"Horaires : {opening}."
            )
        else:
            zone_summary = (
                "\n" + "\n".join(f"- {z.name} : {float(z.fee):.0f} FCFA" for z in zones[:6])
                if zones
                else " tarification sur demande selon votre adresse."
            )
            answer = (
                f"Vous pouvez choisir le retrait à l'atelier ou la livraison.\n"
                f"Zones desservies :{zone_summary}\n"
                f"Délai minimum de commande : {min_hours}h.\n"
                f"Horaires : {opening}."
            )
        return {
            "assistant": "customer",
            "intent": "delivery_and_info",
            "answer": answer,
            "data": {
                "min_order_hours": min_hours,
                "opening_hours": opening,
                "zones": [{"name": z.name, "fee": float(z.fee), "estimated_minutes": z.estimated_minutes} for z in zones],
            },
            "suggestions": ["Quels sont vos produits ?", "Quelles sont les promotions en cours ?"],
        }

    # 5. Recommandations personnalisées ou meilleures ventes
    if _contains_any(norm, ("recommande", "conseil", "idee", "populaire", "meilleur", "sugger")):
        if customer is not None:
            recs = ml_service.recommend_for_customer(db=db, customer_id=customer.id, limit=4)
        else:
            recs = ml_service._bestseller_fallback_products(db=db, exclude_ids=set(), limit=4)
        if not recs:
            return {
                "assistant": "customer",
                "intent": "recommendations",
                "answer": "Notre catalogue est en cours de mise à jour. Revenez bientôt pour découvrir nos créations.",
                "data": {"products": []},
                "suggestions": ["Quels sont vos horaires ?"],
            }
        names = "\n".join(f"- {r['product_name']} : {r['base_price']:.0f} FCFA" for r in recs)
        return {
            "assistant": "customer",
            "intent": "recommendations",
            "answer": f"Voici nos suggestions pour vous :\n{names}",
            "data": {"products": recs},
            "suggestions": ["Quelles sont les promotions actives ?", "Quels sont vos délais de livraison ?"],
        }

    # 6. Recherche dans le catalogue produits (prix, disponibilité, personnalisation)
    if _contains_any(norm, ("produit", "gateau", "cake", "cupcake", "tarte", "prix", "tarif", "catalogue", "disponible", "personnalis")):
        all_products = list(
            db.scalars(
                select(Product)
                .where(Product.is_active.is_(True), Product.is_available.is_(True))
                .order_by(Product.is_featured.desc(), Product.id.desc())
            ).all()
        )
        matched = [p for p in all_products if _normalize_text(p.name) in norm or any(w in _normalize_text(p.name) for w in norm.split() if len(w) >= 4)]
        display = matched[:5] if matched else all_products[:5]
        if not display:
            return {
                "assistant": "customer",
                "intent": "catalog_search",
                "answer": "Aucun produit disponible n'a été trouvé pour le moment.",
                "data": {"products": []},
                "suggestions": ["Quels sont vos horaires ?"],
            }
        listing = "\n".join(f"- {p.name} : à partir de {float(p.base_price):.0f} FCFA" for p in display)
        return {
            "assistant": "customer",
            "intent": "catalog_search",
            "answer": f"Voici les produits disponibles :\n{listing}\n\nVous pouvez les personnaliser depuis leur fiche produit.",
            "data": {
                "products": [
                    {
                        "id": p.id,
                        "name": p.name,
                        "base_price": float(p.base_price),
                        "min_prep_hours": p.min_prep_hours,
                    }
                    for p in display
                ]
            },
            "suggestions": ["Quelles sont les promotions actives ?", "Quels sont vos frais de livraison ?"],
        }

    # Repli par défaut (aide générale client)
    return {
        "assistant": "customer",
        "intent": "general_help",
        "answer": (
            "Je suis l'assistant de l'atelier pâtisserie. Je peux vous renseigner sur notre catalogue et nos prix, "
            "les promotions en cours, la livraison, les délais, votre programme de fidélité ou le suivi de vos commandes."
        ),
        "data": {},
        "suggestions": [
            "Quels sont vos produits disponibles ?",
            "Quelles sont les promotions actives ?",
            "Quels sont vos frais et zones de livraison ?",
        ],
    }


def _staff_has_role(staff: User, *allowed: str) -> bool:
    """Vérifie si un membre du personnel dispose du rôle admin ou d'un rôle autorisé."""
    roles = staff.role_codes
    return "admin" in roles or bool(roles & set(allowed))


def answer_staff_question(
    db: Session,
    question: str,
    staff: User,
) -> dict[str, Any]:
    """Traite une question analytique ou une proposition d'action pour le personnel selon ses rôles RBAC."""
    proposed = assistant_actions_service.try_propose_staff_action(db=db, question=question, staff=staff)
    if proposed is not None:
        return proposed

    norm = _normalize_text(question)

    # 1. Alertes de stock et rupture
    if _contains_any(norm, ("stock", "rupture", "alerte", "reapprovisionn", "manque")):
        if not _staff_has_role(staff, "production", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne donne pas accès aux données de stock.",
                "data": {"authorized": False},
                "suggestions": ["Combien de commandes sont en attente ?"],
            }
        alerts = list(
            db.scalars(
                select(Ingredient)
                .where(Ingredient.current_stock <= Ingredient.min_stock_alert)
                .order_by(Ingredient.current_stock.asc())
            ).all()
        )
        if not alerts:
            return {
                "assistant": "staff",
                "intent": "stock_alerts",
                "answer": "Aucune alerte de stock actuellement : tous les ingrédients sont au-dessus de leur seuil minimum.",
                "data": {"alerts": []},
                "suggestions": ["Quels sont les besoins en ingrédients pour la production ?"],
            }
        summary = ", ".join(f"{a.name} ({float(a.current_stock)} {a.unit})" for a in alerts[:6])
        return {
            "assistant": "staff",
            "intent": "stock_alerts",
            "answer": f"Attention : {len(alerts)} ingrédient(s) sous le seuil d'alerte : {summary}.",
            "data": {
                "alerts": [
                    {
                        "ingredient_id": a.id,
                        "name": a.name,
                        "current_stock": float(a.current_stock),
                        "min_stock_alert": float(a.min_stock_alert),
                        "unit": a.unit,
                    }
                    for a in alerts
                ]
            },
            "suggestions": [
                "Quels sont les achats d'ingrédients prévus sur 7 jours ?",
                "Quels sont les besoins en ingrédients pour la production ?",
            ],
        }

    # 2. Prévisions (ventes ou matières premières)
    if _contains_any(norm, ("prevision", "prevoir", "futur", "semaine prochaine", "achats prevus")):
        if _contains_any(norm, ("ingredient", "matiere", "achat", "farine", "beurre", "chocolat")):
            if not _staff_has_role(staff, "production", "stocks_finances"):
                return {
                    "assistant": "staff",
                    "intent": "forbidden",
                    "answer": "Votre rôle ne permet pas de consulter les prévisions de matières premières.",
                    "data": {"authorized": False},
                    "suggestions": ["Quelles sont les prévisions de ventes sur 7 jours ?"],
                }
            ing_preds = ml_service.forecast_ingredient_needs(db=db, horizon_days=7)
            if not ing_preds:
                return {
                    "assistant": "staff",
                    "intent": "ingredient_forecast",
                    "answer": "Pas assez d'historique de commandes ou de recettes pour prévoir les besoins en matières premières.",
                    "data": {"ingredients": []},
                    "suggestions": ["Quelles sont les alertes de stock ?"],
                }
            to_buy = [i for i in ing_preds if i["recommended_purchase_quantity"] > 0]
            total_cost = sum(i["estimated_purchase_cost"] for i in to_buy)
            return {
                "assistant": "staff",
                "intent": "ingredient_forecast",
                "answer": (
                    f"Sur les 7 prochains jours (marge de sécurité 10 % incluse), "
                    f"{len(to_buy)} ingrédient(s) nécessitent un achat pour un coût estimé de {total_cost:.0f} FCFA."
                ),
                "data": {"horizon_days": 7, "estimated_total_cost": round(total_cost, 2), "ingredients": ing_preds[:8]},
                "suggestions": ["Quelles sont les alertes de stock ?", "Quelles sont les prévisions de ventes ?"],
            }

        if not _staff_has_role(staff, "admin", "commercial", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter les prévisions de ventes.",
                "data": {"authorized": False},
                "suggestions": [],
            }
        sales_preds = ml_service.forecast_product_sales(db=db, horizon_days=7, persist=False)
        if not sales_preds:
            return {
                "assistant": "staff",
                "intent": "sales_forecast",
                "answer": "Aucun historique de ventes suffisant pour établir une prévision sur 7 jours.",
                "data": {"forecasts": []},
                "suggestions": ["Quel est le chiffre d'affaires du mois ?"],
            }
        total_rev = sum(f["predicted_revenue"] for f in sales_preds)
        top = sales_preds[0]
        return {
            "assistant": "staff",
            "intent": "sales_forecast",
            "answer": (
                f"Prévision sur 7 jours : chiffre d'affaires estimé à {total_rev:.0f} FCFA "
                f"(produit en tête : {top['product_name']} avec {top['predicted_units']} unités prévues, "
                f"confiance : {top['confidence_level']})."
            ),
            "data": {"horizon_days": 7, "predicted_total_revenue": round(total_rev, 2), "forecasts": sales_preds[:6]},
            "suggestions": ["Quels sont les achats d'ingrédients prévus sur 7 jours ?"],
        }

    # 3. Besoins de production immédiats
    if _contains_any(norm, ("production", "fabriquer", "preparer", "besoin", "recette")):
        if not _staff_has_role(staff, "production", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas d'accéder aux besoins de production.",
                "data": {"authorized": False},
                "suggestions": ["Combien de commandes sont en attente ?"],
            }
        needs = inventory_service.compute_production_ingredient_needs(db)
        shortages = [n for n in needs if n["is_shortage"]]
        return {
            "assistant": "staff",
            "intent": "production_needs",
            "answer": (
                f"La production en cours requiert {len(needs)} ingrédient(s), "
                f"dont {len(shortages)} en situation de rupture potentielle."
            ),
            "data": {"needs": needs, "shortages_count": len(shortages)},
            "suggestions": ["Quelles sont les alertes de stock ?", "Combien de commandes sont en attente ?"],
        }

    # 4. Segmentation RFM et alertes churn
    if _contains_any(norm, ("segment", "rfm", "churn", "client fidele", "risque", "inactif", "meilleur client")):
        if not _staff_has_role(staff, "commercial"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter la segmentation commerciale des clients.",
                "data": {"authorized": False},
                "suggestions": ["Quelles sont les alertes de stock ?"],
            }
        segments = ml_service.compute_rfm_segments(db=db, persist=False)
        churn_alerts = [s for s in segments if s["churn_alert"]]
        champions = [s for s in segments if s["segment_label"] == "Champions"]
        return {
            "assistant": "staff",
            "intent": "rfm_segments",
            "answer": (
                f"{len(segments)} client(s) segmenté(s) : {len(champions)} Champion(s) "
                f"et {len(churn_alerts)} alerte(s) de migration vers un segment à risque."
            ),
            "data": {"total_segmented": len(segments), "champions_count": len(champions), "churn_alerts": churn_alerts[:5]},
            "suggestions": ["Quelle est la performance des promotions ?", "Quel est le chiffre d'affaires du mois ?"],
        }

    # 5. Performance des promotions
    if _contains_any(norm, ("promo", "campagne", "remise")):
        if not _staff_has_role(staff, "commercial", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne permet pas de consulter l'évaluation des promotions.",
                "data": {"authorized": False},
                "suggestions": ["Quels sont les besoins de production ?"],
            }
        promo_eval = ml_service.evaluate_promotions_performance(db=db)
        return {
            "assistant": "staff",
            "intent": "promotions_performance",
            "answer": (
                f"{len(promo_eval['campaigns'])} campagne(s) analysée(s). "
                f"Panier moyen de référence hors promotion : {promo_eval['baseline_avg_order_value']:.0f} FCFA."
            ),
            "data": promo_eval,
            "suggestions": ["Quel est le chiffre d'affaires du mois ?", "Quelle est la segmentation RFM des clients ?"],
        }

    # 6. Finances, chiffre d'affaires, encaissements, dépenses et soldes
    if _contains_any(norm, ("chiffre", "vente", "revenu", "ca ", "finance", "depense", "encaissement", "solde", "marge", "rentab")):
        if not _staff_has_role(staff, "commercial", "stocks_finances"):
            return {
                "assistant": "staff",
                "intent": "forbidden",
                "answer": "Votre rôle ne donne pas accès aux indicateurs financiers.",
                "data": {"authorized": False},
                "suggestions": ["Quels sont les besoins de production ?", "Quelles sont les alertes de stock ?"],
            }
        now = datetime.now(timezone.utc)
        start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        rev_month = db.scalar(
            select(func.coalesce(func.sum(Order.total_amount), Decimal("0.00"))).where(
                Order.status.notin_(EXCLUDED_STATUSES),
                Order.created_at >= start_of_month,
            )
        )
        paid_total = db.scalar(
            select(func.coalesce(func.sum(Payment.amount), Decimal("0.00"))).where(
                Payment.status == PaymentStatus.CONFIRMED
            )
        )
        balance_due = db.scalar(
            select(func.coalesce(func.sum(Order.balance_due), Decimal("0.00"))).where(
                Order.status.notin_(EXCLUDED_STATUSES)
            )
        )
        can_see_expenses = _staff_has_role(staff, "stocks_finances")
        total_expenses = (
            db.scalar(select(func.coalesce(func.sum(Expense.amount), Decimal("0.00"))))
            if can_see_expenses
            else None
        )
        expense_part = f" Dépenses enregistrées : {float(total_expenses or 0):.0f} FCFA." if can_see_expenses else ""
        return {
            "assistant": "staff",
            "intent": "financial_summary",
            "answer": (
                f"Chiffre d'affaires du mois : {float(rev_month or 0):.0f} FCFA. "
                f"Encaissements confirmés : {float(paid_total or 0):.0f} FCFA. "
                f"Soldes clients restants : {float(balance_due or 0):.0f} FCFA.{expense_part}"
            ),
            "data": {
                "revenue_month": float(rev_month or 0),
                "payments_received": float(paid_total or 0),
                "customer_balance_due": float(balance_due or 0),
                "total_expenses": float(total_expenses) if total_expenses is not None else None,
            },
            "suggestions": [
                "Combien de commandes sont en attente ?",
                "Quelles sont les prévisions de ventes sur 7 jours ?",
            ],
        }

    # 7. Commandes en attente et livraisons en cours (accessible à tous les rôles staff)
    if _contains_any(norm, ("commande", "attente", "livraison", "en cours", "statut")):
        pending_orders = db.scalar(
            select(func.count(Order.id)).where(
                Order.status.in_(
                    [OrderStatus.NEW, OrderStatus.CONFIRMED, OrderStatus.PENDING_PRODUCTION, OrderStatus.IN_PREPARATION]
                )
            )
        ) or 0
        pending_deliveries = (
            db.scalar(
                select(func.count(Delivery.id)).where(
                    Delivery.status.in_([DeliveryStatus.PENDING, DeliveryStatus.ASSIGNED, DeliveryStatus.IN_TRANSIT])
                )
            )
            or 0
            if module_registry.is_enabled("deliveries")
            else 0
        )
        return {
            "assistant": "staff",
            "intent": "orders_overview",
            "answer": (
                f"Il y a actuellement {pending_orders} commande(s) en attente ou en préparation "
                f"et {pending_deliveries} livraison(s) en cours ou à effectuer."
            ),
            "data": {"pending_orders": pending_orders, "pending_deliveries": pending_deliveries},
            "suggestions": [
                "Quels sont les besoins de production ?",
                "Quel est le chiffre d'affaires du mois ?",
            ],
        }

    # Repli par défaut (aide back-office adaptée)
    return {
        "assistant": "staff",
        "intent": "staff_help",
        "answer": (
            "Je suis l'assistant interne de l'atelier. Posez-moi une question sur les commandes en attente, "
            "les besoins de production, les alertes de stock, le chiffre d'affaires, les soldes clients, "
            "les segments RFM, les promotions ou les prévisions à 7 jours."
        ),
        "data": {"roles": sorted(staff.role_codes)},
        "suggestions": [
            "Combien de commandes sont en attente ?",
            "Quelles sont les alertes de stock ?",
            "Quel est le chiffre d'affaires du mois ?",
        ],
    }

