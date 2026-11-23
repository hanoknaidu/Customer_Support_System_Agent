"""Identity, catalog, payment-method and promotion tables (ported 1:1 from `_DB/schema.sql`)."""

from __future__ import annotations

from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, created_at, enum_type, flag, money, pk, updated_at
from app.domain import enums as E


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (sa.Index("uq_customers_email_lower", sa.func.lower(sa.text("email")), unique=True),)

    customer_id: Mapped[int] = pk()
    email: Mapped[str] = mapped_column(sa.String(320), nullable=False)
    first_name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(sa.String(40))
    password_hash: Mapped[str | None] = mapped_column(sa.String(255))
    marketing_opt_in: Mapped[bool] = flag()
    loyalty_tier: Mapped[E.LoyaltyTier] = mapped_column(
        enum_type(E.LoyaltyTier), nullable=False, server_default=E.LoyaltyTier.STANDARD.value)
    status: Mapped[E.CustomerStatus] = mapped_column(
        enum_type(E.CustomerStatus), nullable=False, server_default=E.CustomerStatus.ACTIVE.value)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    addresses: Mapped[list[Address]] = relationship(back_populates="customer", lazy="raise")


class Address(Base):
    __tablename__ = "addresses"

    address_id: Mapped[int] = pk()
    customer_id: Mapped[int] = mapped_column(
        sa.ForeignKey("customers.customer_id", ondelete="CASCADE"), nullable=False, index=True)
    label: Mapped[str | None] = mapped_column(sa.String(40))
    recipient_name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    line1: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    line2: Mapped[str | None] = mapped_column(sa.String(200))
    city: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(10), nullable=False)
    postal_code: Mapped[str] = mapped_column(sa.String(20), nullable=False)
    country: Mapped[str] = mapped_column(sa.String(2), nullable=False, server_default="US")
    phone: Mapped[str | None] = mapped_column(sa.String(40))
    is_default_shipping: Mapped[bool] = flag()
    is_default_billing: Mapped[bool] = flag()
    created_at: Mapped[datetime] = created_at()

    customer: Mapped[Customer] = relationship(back_populates="addresses", lazy="raise")


class SupportStaff(Base):
    __tablename__ = "support_staff"
    __table_args__ = (
        sa.Index("uq_support_staff_email_lower", sa.func.lower(sa.text("email")), unique=True),
        sa.CheckConstraint("approval_limit_cents >= 0", name="approval_limit_nonneg"),
    )

    staff_id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    email: Mapped[str] = mapped_column(sa.String(320), nullable=False)
    role: Mapped[E.StaffRole] = mapped_column(enum_type(E.StaffRole), nullable=False)
    approval_limit_cents: Mapped[int] = money()
    is_active: Mapped[bool] = flag(default=True)
    created_at: Mapped[datetime] = created_at()


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        sa.CheckConstraint("default_warranty_months >= 0", name="warranty_nonneg"),
        sa.CheckConstraint("restocking_fee_pct BETWEEN 0 AND 100", name="restocking_pct"),
    )

    category_id: Mapped[int] = pk()
    slug: Mapped[str] = mapped_column(sa.String(80), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(sa.ForeignKey("categories.category_id", ondelete="SET NULL"))
    return_policy_class: Mapped[E.ReturnPolicyClass] = mapped_column(
        enum_type(E.ReturnPolicyClass), nullable=False, server_default=E.ReturnPolicyClass.STANDARD.value)
    default_returnable: Mapped[bool] = flag(default=True)
    default_warranty_months: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    restocking_fee_pct: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = created_at()


class Brand(Base):
    __tablename__ = "brands"

    brand_id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False, unique=True)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        sa.CheckConstraint("price_cents >= 0", name="price_nonneg"),
        sa.CheckConstraint("stock_quantity >= 0", name="stock_nonneg"),
        sa.CheckConstraint("restocking_fee_pct BETWEEN 0 AND 100", name="restocking_pct"),
        sa.CheckConstraint("warranty_months >= 0", name="warranty_nonneg"),
    )

    product_id: Mapped[int] = pk()
    sku: Mapped[str] = mapped_column(sa.String(64), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text)
    category_id: Mapped[int] = mapped_column(sa.ForeignKey("categories.category_id"), nullable=False, index=True)
    brand: Mapped[str | None] = mapped_column(sa.String(120))
    brand_id: Mapped[int | None] = mapped_column(sa.ForeignKey("brands.brand_id"), index=True)
    price_cents: Mapped[int] = money(default=None)
    currency: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="USD")
    stock_quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    weight_grams: Mapped[int | None] = mapped_column(sa.Integer)
    is_returnable: Mapped[bool] = flag(default=True)
    is_final_sale: Mapped[bool] = flag()
    is_hazmat: Mapped[bool] = flag()
    is_perishable: Mapped[bool] = flag()
    hygiene_restricted: Mapped[bool] = flag()
    requires_data_wipe: Mapped[bool] = flag()
    restocking_fee_pct: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    warranty_months: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    warranty_type: Mapped[E.WarrantyLabel | None] = mapped_column(enum_type(E.WarrantyLabel, "warranty_label"))
    is_bulky: Mapped[bool] = flag()
    lifecycle_status: Mapped[E.ProductLifecycle] = mapped_column(
        enum_type(E.ProductLifecycle), nullable=False, server_default=E.ProductLifecycle.ACTIVE.value)
    restock_eta: Mapped[date | None] = mapped_column(sa.Date)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    category: Mapped[Category] = relationship(lazy="raise")
    variants: Mapped[list[ProductVariant]] = relationship(lazy="raise", order_by="ProductVariant.variant_id")


class ProductVariant(Base):
    __tablename__ = "product_variants"

    variant_id: Mapped[int] = pk()
    product_id: Mapped[int] = mapped_column(
        sa.ForeignKey("products.product_id", ondelete="CASCADE"), nullable=False, index=True)
    sku: Mapped[str] = mapped_column(sa.String(64), nullable=False, unique=True)
    variant_name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    price_cents: Mapped[int] = money(default=None)
    stock_quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = created_at()


class Warehouse(Base):
    __tablename__ = "warehouses"

    warehouse_id: Mapped[int] = pk()
    code: Mapped[str] = mapped_column(sa.String(16), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    city: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    state: Mapped[str] = mapped_column(sa.String(10), nullable=False)


class Inventory(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        sa.CheckConstraint("qty_on_hand >= 0", name="on_hand_nonneg"),
        sa.CheckConstraint("qty_reserved >= 0", name="reserved_nonneg"),
    )

    product_id: Mapped[int] = mapped_column(
        sa.ForeignKey("products.product_id", ondelete="CASCADE"), primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(sa.ForeignKey("warehouses.warehouse_id"), primary_key=True,
                                              index=True)
    qty_on_hand: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    qty_reserved: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    restock_eta: Mapped[date | None] = mapped_column(sa.Date)


class Carrier(Base):
    __tablename__ = "carriers"

    carrier_id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(sa.String(40), nullable=False, unique=True)
    tracking_url: Mapped[str] = mapped_column(sa.String(500), nullable=False)


class PaymentMethod(Base):
    """Tokenized only: brand + last4. The schema has no column that could hold a full PAN."""

    __tablename__ = "payment_methods"
    __table_args__ = (
        sa.CheckConstraint("last4 IS NULL OR length(last4) = 4", name="last4_len"),
        sa.CheckConstraint("exp_month IS NULL OR exp_month BETWEEN 1 AND 12", name="exp_month"),
        sa.CheckConstraint("exp_year IS NULL OR exp_year BETWEEN 2000 AND 2100", name="exp_year"),
    )

    payment_method_id: Mapped[int] = pk()
    customer_id: Mapped[int] = mapped_column(
        sa.ForeignKey("customers.customer_id", ondelete="CASCADE"), nullable=False, index=True)
    type: Mapped[E.PaymentMethodType] = mapped_column(enum_type(E.PaymentMethodType), nullable=False)
    brand: Mapped[E.CardBrand | None] = mapped_column(enum_type(E.CardBrand))
    last4: Mapped[str | None] = mapped_column(sa.String(4))
    exp_month: Mapped[int | None] = mapped_column(sa.Integer)
    exp_year: Mapped[int | None] = mapped_column(sa.Integer)
    is_default: Mapped[bool] = flag()
    created_at: Mapped[datetime] = created_at()


class Promotion(Base):
    __tablename__ = "promotions"
    __table_args__ = (sa.Index("uq_promotions_code_lower", sa.func.lower(sa.text("code")), unique=True),)

    promotion_id: Mapped[int] = pk()
    code: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text)
    discount_type: Mapped[E.DiscountType] = mapped_column(enum_type(E.DiscountType), nullable=False)
    discount_value: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    min_order_cents: Mapped[int] = money()
    starts_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    usage_limit: Mapped[int | None] = mapped_column(sa.Integer)
    per_customer_limit: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="1")
    is_active: Mapped[bool] = flag(default=True)
    created_at: Mapped[datetime] = created_at()


class GiftCard(Base):
    __tablename__ = "gift_cards"
    __table_args__ = (sa.Index("uq_gift_cards_code_lower", sa.func.lower(sa.text("code")), unique=True),)

    gift_card_id: Mapped[int] = pk()
    code: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    initial_balance_cents: Mapped[int] = money(default=None)
    balance_cents: Mapped[int] = money(default=None)
    status: Mapped[E.GiftCardStatus] = mapped_column(
        enum_type(E.GiftCardStatus), nullable=False, server_default=E.GiftCardStatus.ACTIVE.value)
    purchaser_customer_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("customers.customer_id", ondelete="SET NULL"))
    issued_at: Mapped[datetime] = created_at()
    expires_at: Mapped[date | None] = mapped_column(sa.Date)
    created_at: Mapped[datetime] = created_at()
