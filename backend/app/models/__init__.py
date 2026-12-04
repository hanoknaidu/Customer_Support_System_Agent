"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.models.after_sales import (
    Claim,
    PaymentDispute,
    PrivacyRequest,
    Refund,
    Return,
    ReturnItem,
    StoreCredit,
    Warranty,
    WarrantyClaim,
)
from app.models.agent import (
    AgentMessage,
    AgentPendingAction,
    AgentRun,
    AgentRunStep,
    AgentSession,
    AgentToolInvocation,
)
from app.models.catalog import (
    Address,
    Brand,
    Carrier,
    Category,
    Customer,
    GiftCard,
    Inventory,
    PaymentMethod,
    Product,
    ProductVariant,
    Promotion,
    SupportStaff,
    Warehouse,
)
from app.models.kb import KbChunk
from app.models.orders import (
    Order,
    OrderItem,
    OrderPromotion,
    OrderStatusHistory,
    Payment,
    Shipment,
    ShipmentEvent,
    ShipmentItem,
)
from app.models.platform import AuditLog, IdempotencyRecord
from app.models.support import AgentAction, Approval, SupportTicket, TicketMessage

__all__ = [
    "Address", "AgentAction", "AgentMessage", "AgentPendingAction", "AgentRun", "AgentRunStep", "AgentSession",
    "AgentToolInvocation", "Approval", "AuditLog", "Brand", "Carrier", "Category", "Claim", "Customer",
    "GiftCard", "IdempotencyRecord", "Inventory", "KbChunk", "Order", "OrderItem", "OrderPromotion", "OrderStatusHistory",
    "Payment", "PaymentDispute", "PaymentMethod", "PrivacyRequest", "Product", "ProductVariant", "Promotion",
    "Refund", "Return", "ReturnItem", "Shipment", "ShipmentEvent", "ShipmentItem", "StoreCredit",
    "SupportStaff", "SupportTicket", "TicketMessage", "Warehouse", "Warranty", "WarrantyClaim",
]

from app.models import sequences  # noqa: E402,F401  (registers business-number sequences)
