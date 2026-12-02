"""Export centralisé de l'ensemble des modèles SQLAlchemy du backend.

L'import de ce module enregistre toutes les tables sur Base.metadata afin
qu'Alembic et SQLAlchemy disposent du schéma relationnel complet.
"""

from app.models.analytics import CustomerSegment, SalesForecast
from app.models.assistant import AssistantPendingAction, AssistantSession, PendingActionStatus
from app.models.audit import AuditLog
from app.models.base import Base
from app.models.behavior import BehaviorEventType, UserBehaviorEvent
from app.models.catalog import Category, Product, ProductOption
from app.models.customer import Customer, CustomerAddress
from app.models.delivery import Courier, Delivery, DeliveryStatus, DeliveryZone
from app.models.engagement import CustomerFavorite, LoyaltyReward, ProductReview
from app.models.expense import Expense
from app.models.inventory import StockMovement, StockMovementType
from app.models.notification import Notification, NotificationChannel
from app.models.order import Order, OrderChannel, OrderItem, OrderStatus, ReceptionMode
from app.models.payment import Payment, PaymentMethod, PaymentStatus
from app.models.procurement import Purchase, PurchaseItem, Supplier
from app.models.promotion import DiscountType, Promotion, PromotionProduct
from app.models.recipe import Ingredient, Recipe, RecipeItem
from app.models.referral import (
    Referral,
    ReferralRewardType,
    ReferralStatus,
    WalletTransaction,
    WalletTransactionType,
)
from app.models.settings import ShopSettings
from app.models.user import Role, User, user_roles

__all__ = [
    "Base",
    "Role",
    "User",
    "user_roles",
    "Customer",
    "CustomerAddress",
    "Category",
    "Product",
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
    "AssistantSession",
    "AssistantPendingAction",
    "PendingActionStatus",
    "BehaviorEventType",
    "UserBehaviorEvent",
]
