"""Export centralisé des modèles SQLAlchemy déclarés par chaque module métier.

L'import de ce module enregistre toutes les tables sur Base.metadata afin
qu'Alembic et SQLAlchemy disposent du schéma relationnel complet.
"""

from app.models.base import Base
from app.modules.analytics_ml.models import CustomerSegment, SalesForecast
from app.modules.assistants_whatsapp.models import (
    AssistantConversationMessage,
    AssistantEscalationRecipient,
    AssistantHumanHandoff,
    AssistantPendingAction,
    AssistantSession,
    PendingActionStatus,
    WhatsAppInboundMessage,
)
from app.modules.catalog.models import Category, Product, ProductImage, ProductOption
from app.modules.core_auth.models import AuditLog, Role, ShopSettings, User, user_roles
from app.modules.customers.models import Customer, CustomerAddress, Notification, NotificationChannel
from app.modules.deliveries.models import Courier, Delivery, DeliveryStatus, DeliveryZone
from app.modules.engagement.models import CustomerFavorite, LoyaltyReward, ProductReview
from app.modules.orders.models import Order, OrderChannel, OrderItem, OrderStatus, ReceptionMode
from app.modules.payments.models import Payment, PaymentMethod, PaymentStatus
from app.modules.procurement_finance.models import Expense, Purchase, PurchaseItem, Supplier
from app.modules.production_inventory.models import (
    Ingredient,
    ProductionBatch,
    ProductionBatchStatus,
    ProductionDailyCapacity,
    ProductionSlot,
    ProductionStep,
    ProductionStepStatus,
    Recipe,
    RecipeItem,
    StockMovement,
    StockMovementType,
)
from app.modules.promotions.models import DiscountType, Promotion, PromotionProduct
from app.modules.referrals.models import (
    Referral,
    ReferralRewardType,
    ReferralStatus,
    WalletTransaction,
    WalletTransactionType,
)
from app.modules.tracking.models import BehaviorEventType, UserBehaviorEvent

__all__ = [
    "Base",
    "Role",
    "User",
    "user_roles",
    "Customer",
    "CustomerAddress",
    "Category",
    "Product",
    "ProductImage",
    "ProductOption",
    "Ingredient",
    "Recipe",
    "RecipeItem",
    "Order",
    "OrderItem",
    "OrderChannel",
    "OrderStatus",
    "ReceptionMode",
    "Payment",
    "PaymentMethod",
    "PaymentStatus",
    "Promotion",
    "PromotionProduct",
    "DiscountType",
    "Delivery",
    "DeliveryStatus",
    "DeliveryZone",
    "Courier",
    "StockMovement",
    "StockMovementType",
    "ProductionDailyCapacity",
    "ProductionBatch",
    "ProductionBatchStatus",
    "ProductionStep",
    "ProductionStepStatus",
    "ProductionSlot",
    "Expense",
    "Notification",
    "NotificationChannel",
    "AuditLog",
    "Supplier",
    "Purchase",
    "PurchaseItem",
    "CustomerFavorite",
    "ProductReview",
    "LoyaltyReward",
    "ShopSettings",
    "CustomerSegment",
    "SalesForecast",
    "Referral",
    "ReferralRewardType",
    "ReferralStatus",
    "WalletTransaction",
    "WalletTransactionType",
    "AssistantConversationMessage",
    "AssistantEscalationRecipient",
    "AssistantHumanHandoff",
    "AssistantSession",
    "AssistantPendingAction",
    "PendingActionStatus",
    "WhatsAppInboundMessage",
    "BehaviorEventType",
    "UserBehaviorEvent",
]
