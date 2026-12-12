"""Catalogue des modules métier autonomes du moteur backend.

Chaque sous-package sous app.modules regroupe ses modèles, schémas, services,
routeurs, permissions, manifeste et documentation métier. L'enregistrement des
manifestes est déclenché explicitement par register_all_modules() afin d'éviter
tout import circulaire entre modèles SQLAlchemy et routeurs FastAPI.
"""

from app.core.modules import ModuleManifest, module_registry


def register_all_modules() -> tuple[ModuleManifest, ...]:
    """Charge et enregistre tous les manifestes métier et leurs permissions."""
    from app.modules.analytics_ml.manifest import MANIFEST as ANALYTICS_ML_MANIFEST
    from app.modules.assistants_whatsapp.manifest import MANIFEST as ASSISTANTS_WHATSAPP_MANIFEST
    from app.modules.catalog.manifest import MANIFEST as CATALOG_MANIFEST
    from app.modules.core_auth.manifest import MANIFEST as CORE_AUTH_MANIFEST
    from app.modules.customers.manifest import MANIFEST as CUSTOMERS_MANIFEST
    from app.modules.deliveries.manifest import MANIFEST as DELIVERIES_MANIFEST
    from app.modules.engagement.manifest import MANIFEST as ENGAGEMENT_MANIFEST
    from app.modules.orders.manifest import MANIFEST as ORDERS_MANIFEST
    from app.modules.payments.manifest import MANIFEST as PAYMENTS_MANIFEST
    from app.modules.procurement_finance.manifest import MANIFEST as PROCUREMENT_FINANCE_MANIFEST
    from app.modules.production_inventory.manifest import MANIFEST as PRODUCTION_INVENTORY_MANIFEST
    from app.modules.promotions.manifest import MANIFEST as PROMOTIONS_MANIFEST
    from app.modules.referrals.manifest import MANIFEST as REFERRALS_MANIFEST
    from app.modules.tracking.manifest import MANIFEST as TRACKING_MANIFEST

    all_manifests: tuple[ModuleManifest, ...] = (
        CORE_AUTH_MANIFEST,
        CUSTOMERS_MANIFEST,
        CATALOG_MANIFEST,
        ORDERS_MANIFEST,
        PAYMENTS_MANIFEST,
        PROMOTIONS_MANIFEST,
        PRODUCTION_INVENTORY_MANIFEST,
        PROCUREMENT_FINANCE_MANIFEST,
        DELIVERIES_MANIFEST,
        ENGAGEMENT_MANIFEST,
        REFERRALS_MANIFEST,
        TRACKING_MANIFEST,
        ANALYTICS_ML_MANIFEST,
        ASSISTANTS_WHATSAPP_MANIFEST,
    )
    for manifest in all_manifests:
        module_registry.register(manifest)
    return all_manifests
