"""Additive order, notification and encrypted-token records for UPC billing."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from db import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RaiffeisenOrder(Base):
    __tablename__ = "raiffeisen_orders"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "environment", "merchant_id", "idempotency_hash",
            name="uq_rb_order_idempotency",
        ),
        CheckConstraint(
            "amount_minor > 0 AND amount_minor <= 999999999999",
            name="ck_rb_order_amount",
        ),
        CheckConstraint("currency = '941'", name="ck_rb_order_currency"),
        CheckConstraint(
            "environment IN ('test', 'production')", name="ck_rb_order_environment"
        ),
        CheckConstraint(
            "status IN ('created', 'authorized', 'declined', 'captured', 'refunded', 'canceled')",
            name="ck_rb_order_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True
    )
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(15), nullable=False)
    terminal_id: Mapped[str] = mapped_column(String(8), nullable=False)
    idempotency_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    purchase_time: Mapped[str] = mapped_column(String(12), nullable=False)
    session_data: Mapped[str] = mapped_column(String(99), nullable=False)
    delay: Mapped[str] = mapped_column(String(1), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="created", nullable=False)
    authorized_xid: Mapped[str | None] = mapped_column(String(28))
    transaction_code: Mapped[str | None] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
    checkout_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RaiffeisenNotifyEvent(Base):
    __tablename__ = "raiffeisen_notify_events"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True
    )
    order_id: Mapped[str] = mapped_column(
        ForeignKey("raiffeisen_orders.id"), nullable=False, index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    xid: Mapped[str] = mapped_column(String(28), nullable=False)
    transaction_code: Mapped[str] = mapped_column(String(3), nullable=False)
    approval_code: Mapped[str] = mapped_column(String(6), nullable=False)
    accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )


class RaiffeisenCardToken(Base):
    __tablename__ = "raiffeisen_card_tokens"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "environment", "merchant_id", "token_fingerprint", "token_expiry",
            name="uq_rb_card_token",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True
    )
    initial_order_id: Mapped[str] = mapped_column(
        ForeignKey("raiffeisen_orders.id"), nullable=False
    )
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(15), nullable=False)
    token_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    token_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    token_expiry: Mapped[str] = mapped_column(String(6), nullable=False)
    initial_authorized_xid: Mapped[str] = mapped_column(String(28), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
