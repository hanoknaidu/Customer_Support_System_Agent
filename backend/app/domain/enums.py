"""Domain enumerations. Values match the CHECK constraints of `_DB/schema.sql` exactly."""

from __future__ import annotations

from enum import StrEnum


class LoyaltyTier(StrEnum):
    STANDARD = "standard"
    SILVER = "silver"
    GOLD = "gold"
    PLATINUM = "platinum"


class CustomerStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CLOSED = "closed"
    LOCKED = "locked"
    FRAUD_HOLD = "fraud_hold"


class StaffRole(StrEnum):
    AGENT = "agent"
    SENIOR_AGENT = "senior_agent"
    SUPERVISOR = "supervisor"
    PRIVACY_OFFICER = "privacy_officer"


class ReturnPolicyClass(StrEnum):
    STANDARD = "standard"
    ELECTRONICS = "electronics"
    HYGIENE = "hygiene"
    PERISHABLE = "perishable"
    APPAREL = "apparel"
    FURNITURE = "furniture"
    JEWELRY = "jewelry"
    VEHICLE_PARTS = "vehicle_parts"
    KITCHEN = "kitchen"


class WarrantyLabel(StrEnum):
    FULL = "full"
    LIMITED = "limited"


class ProductLifecycle(StrEnum):
    ACTIVE = "active"
    DISCONTINUED = "discontinued"
    RECALLED = "recalled"


class PaymentMethodType(StrEnum):
    CARD = "card"
    PAYPAL = "paypal"
    APPLE_PAY = "apple_pay"
    GOOGLE_PAY = "google_pay"
    GIFT_CARD = "gift_card"
    STORE_CREDIT = "store_credit"


class CardBrand(StrEnum):
    VISA = "visa"
    MASTERCARD = "mastercard"
    AMEX = "amex"
    DISCOVER = "discover"


class DiscountType(StrEnum):
    PERCENT = "percent"
    FIXED = "fixed"


class GiftCardStatus(StrEnum):
    ACTIVE = "active"
    REDEEMED = "redeemed"
    EXPIRED = "expired"
    DISABLED = "disabled"


class OrderStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    RETURNED = "returned"
    EXCEPTION = "exception"


class ShippingMethod(StrEnum):
    STANDARD = "standard"
    EXPEDITED = "expedited"
    OVERNIGHT = "overnight"


class OrderChannel(StrEnum):
    WEB = "web"
    MOBILE = "mobile"
    PHONE = "phone"


class CarrierName(StrEnum):
    UPS = "UPS"
    USPS = "USPS"
    FEDEX = "FedEx"
    DHL = "DHL"


class ShipmentStatus(StrEnum):
    LABEL_CREATED = "label_created"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    EXCEPTION = "exception"
    RETURNED_TO_SENDER = "returned_to_sender"
    LOST = "lost"


class TxnType(StrEnum):
    AUTHORIZATION = "authorization"
    CAPTURE = "capture"
    REFUND = "refund"
    VOID = "void"


class PaymentStatus(StrEnum):
    PENDING = "pending"
    SETTLED = "settled"
    FAILED = "failed"
    VOIDED = "voided"


class ReturnReason(StrEnum):
    CHANGE_OF_MIND = "change_of_mind"
    WRONG_SIZE = "wrong_size"
    DEFECTIVE = "defective"
    DAMAGED = "damaged"
    WRONG_ITEM = "wrong_item"
    MISSING_ITEM = "missing_item"
    NOT_AS_DESCRIBED = "not_as_described"
    OTHER = "other"


STORE_FAULT_REASONS = frozenset(
    {ReturnReason.DEFECTIVE, ReturnReason.DAMAGED, ReturnReason.WRONG_ITEM, ReturnReason.MISSING_ITEM,
     ReturnReason.NOT_AS_DESCRIBED}
)


class Fault(StrEnum):
    CUSTOMER = "customer"
    STORE = "store"


class ReturnStatus(StrEnum):
    REQUESTED = "requested"
    LABEL_SENT = "label_sent"
    IN_TRANSIT = "in_transit"
    RECEIVED = "received"
    INSPECTED = "inspected"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


OPEN_RETURN_STATUSES = frozenset(
    {ReturnStatus.REQUESTED, ReturnStatus.LABEL_SENT, ReturnStatus.IN_TRANSIT, ReturnStatus.RECEIVED,
     ReturnStatus.INSPECTED}
)
RECEIVED_RETURN_STATUSES = frozenset({ReturnStatus.RECEIVED, ReturnStatus.INSPECTED, ReturnStatus.COMPLETED})


class ReturnResolution(StrEnum):
    REFUND = "refund"
    EXCHANGE = "exchange"
    STORE_CREDIT = "store_credit"
    REPLACEMENT = "replacement"


class ShippingPayer(StrEnum):
    CUSTOMER = "customer"
    STORE = "store"


class ItemCondition(StrEnum):
    NEW = "new"
    OPENED = "opened"
    USED = "used"
    DAMAGED = "damaged"


class RefundMethod(StrEnum):
    ORIGINAL_PAYMENT = "original_payment"
    STORE_CREDIT = "store_credit"
    GIFT_CARD = "gift_card"


class RefundStatus(StrEnum):
    PENDING = "pending"
    ISSUED = "issued"
    POSTED = "posted"
    FAILED = "failed"


class ApprovedByType(StrEnum):
    AI_AGENT = "ai_agent"
    STAFF = "staff"
    SYSTEM = "system"


class ClaimType(StrEnum):
    DAMAGED = "damaged"
    DEFECTIVE = "defective"
    WRONG_ITEM = "wrong_item"
    MISSING_ITEM = "missing_item"
    MISSING_PART = "missing_part"


class ClaimStatus(StrEnum):
    OPEN = "open"
    AWAITING_PHOTOS = "awaiting_photos"
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


class ClaimResolution(StrEnum):
    REPLACEMENT = "replacement"
    REFUND = "refund"
    STORE_CREDIT = "store_credit"


class DisputeReason(StrEnum):
    FRAUDULENT = "fraudulent"
    NOT_RECEIVED = "not_received"
    NOT_AS_DESCRIBED = "not_as_described"
    DUPLICATE = "duplicate"
    OTHER = "other"


class DisputeStatus(StrEnum):
    OPEN = "open"
    UNDER_REVIEW = "under_review"
    WON = "won"
    LOST = "lost"
    WITHDRAWN = "withdrawn"


OPEN_DISPUTE_STATUSES = frozenset({DisputeStatus.OPEN, DisputeStatus.UNDER_REVIEW})


class PrivacyRequestType(StrEnum):
    ACCESS = "access"
    DELETE = "delete"
    CORRECT = "correct"
    OPT_OUT_SALE = "opt_out_sale"
    LIMIT_SENSITIVE = "limit_sensitive"


class PrivacyRequestStatus(StrEnum):
    RECEIVED = "received"
    VERIFYING = "verifying"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    DENIED = "denied"


class StoreCreditReason(StrEnum):
    GOODWILL_DELAY = "goodwill_delay"
    GIFT_RETURN = "gift_return"
    RETURN_REFUND = "return_refund"
    MANUAL = "manual"
    REDEMPTION = "redemption"


class WarrantyKind(StrEnum):
    MANUFACTURER = "manufacturer"
    PROTECTION_PLAN = "protection_plan"


class WarrantyStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    CLAIMED = "claimed"
    VOID = "void"


class WarrantyClaimStatus(StrEnum):
    SUBMITTED = "submitted"
    ASSESSING = "assessing"
    APPROVED = "approved"
    REJECTED = "rejected"
    REPAIRED = "repaired"
    REPLACED = "replaced"
    REFUNDED = "refunded"


class TicketChannel(StrEnum):
    CHAT = "chat"
    EMAIL = "email"
    PHONE = "phone"
    SOCIAL = "social"


class TicketCategory(StrEnum):
    REFUNDS = "refunds"
    RETURNS = "returns"
    SHIPPING = "shipping"
    DELAYS = "delays"
    DAMAGED = "damaged"
    PAYMENTS = "payments"
    ACCOUNT = "account"
    WARRANTY = "warranty"
    PROMOTIONS = "promotions"
    ORDER_MANAGEMENT = "order_management"
    OTHER = "other"


class TicketStatus(StrEnum):
    OPEN = "open"
    PENDING = "pending"
    PENDING_APPROVAL = "pending_approval"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class AssignedTo(StrEnum):
    BOT = "bot"
    HUMAN = "human"


class Sentiment(StrEnum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"
    ABUSIVE = "abusive"


class MessageSender(StrEnum):
    CUSTOMER = "customer"
    AGENT = "agent"
    BOT = "bot"


class AgentActionType(StrEnum):
    RETRIEVE = "retrieve"
    TOOL_CALL = "tool_call"
    DECISION = "decision"
    GUARDRAIL = "guardrail"
    REPLY = "reply"
    ESCALATE = "escalate"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class AgentActionStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    PENDING_APPROVAL = "pending_approval"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ApprovalType(StrEnum):
    REFUND = "refund"
    CANCELLATION_REFUND = "cancellation_refund"
    DAMAGE_REMEDY = "damage_remedy"
    OTHER = "other"


# ---------------------------------------------------------------- agent orchestration ----
class SessionStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"


class ChatRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    ESCALATED = "escalated"
    FAILED = "failed"


class RunTrigger(StrEnum):
    CHAT = "chat"
    CONFIRMATION = "confirmation"


class StepType(StrEnum):
    GUARDRAIL = "guardrail"
    INTENT = "intent"
    KB_RETRIEVAL = "kb_retrieval"
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    DECISION = "decision"
    VALIDATION = "validation"
    CONFIRMATION = "confirmation"
    ESCALATION = "escalation"
    RESPONSE = "response"
    ERROR = "error"


class StepStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class ToolOutcome(StrEnum):
    SUCCESS = "success"
    CLIENT_ERROR = "client_error"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"
    CIRCUIT_OPEN = "circuit_open"
    INVALID_INPUT = "invalid_input"
    DENIED = "denied"


class ActionType(StrEnum):
    RETURN = "return"
    REFUND = "refund"
    CANCELLATION = "cancellation"
    DELAY_CREDIT = "delay_credit"


class PendingActionStatus(StrEnum):
    PENDING = "pending"
    EXECUTED = "executed"
    DECLINED = "declined"
    EXPIRED = "expired"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    DENIED = "denied"
    FAILED = "failed"
