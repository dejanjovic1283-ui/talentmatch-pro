"""Durable test orders and idempotent processing of verified UPC notifications."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from raiffeisen_config import RaiffeisenRuntime
from raiffeisen_gateway import RSD_CURRENCY, VerifiedNotification
from raiffeisen_models import (
    RaiffeisenCardToken,
    RaiffeisenNotifyEvent,
    RaiffeisenOrder,
)


class RaiffeisenOrderConflict(ValueError):
    """An existing idempotent order cannot be reused for another checkout."""


class RaiffeisenOrderMismatch(ValueError):
    """A verified notification does not describe the persisted order."""


@dataclass(frozen=True, slots=True)
class NotificationOutcome:
    accepted: bool
    reason: str
    duplicate: bool = False


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _existing_order(
    db: Session, user_id: int, key_hash: str, runtime: RaiffeisenRuntime
) -> RaiffeisenOrder | None:
    return db.scalar(
        select(RaiffeisenOrder).where(
            RaiffeisenOrder.user_id == user_id,
            RaiffeisenOrder.idempotency_hash == key_hash,
            RaiffeisenOrder.environment == runtime.environment,
            RaiffeisenOrder.merchant_id == runtime.merchant_id,
        )
    )


def create_test_order(
    db: Session,
    *,
    user_id: int,
    idempotency_key: str,
    runtime: RaiffeisenRuntime,
    now: datetime | None = None,
) -> tuple[RaiffeisenOrder, bool]:
    """Persist an immutable server-priced order; retries reuse the same record."""
    if type(user_id) is not int or user_id <= 0:
        raise RaiffeisenOrderConflict("Invalid authenticated user.")
    if (
        not isinstance(idempotency_key, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{16,128}", idempotency_key, re.ASCII) is None
    ):
        raise RaiffeisenOrderConflict("Invalid idempotency key.")
    instant = as_utc(now or _now())
    key_hash = _digest(idempotency_key)
    order = _existing_order(db, user_id, key_hash, runtime)
    if order is not None:
        if order.terminal_id != runtime.terminal_id:
            raise RaiffeisenOrderConflict("The idempotent order belongs to another terminal.")
        return order, False
    order = RaiffeisenOrder(
        id=secrets.token_hex(10),
        user_id=user_id,
        environment=runtime.environment,
        merchant_id=runtime.merchant_id,
        terminal_id=runtime.terminal_id,
        idempotency_hash=key_hash,
        amount_minor=runtime.test_amount_minor,
        currency=RSD_CURRENCY,
        purchase_time=instant.strftime("%y%m%d%H%M%S"),
        session_data=secrets.token_urlsafe(24),
        delay="1",
        status="created",
        created_at=instant,
        updated_at=instant,
        checkout_expires_at=instant + timedelta(minutes=15),
    )
    try:
        db.add(order)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = _existing_order(db, user_id, key_hash, runtime)
        if existing is None:
            raise
        if existing.terminal_id != runtime.terminal_id:
            raise RaiffeisenOrderConflict("The idempotent order belongs to another terminal.")
        return existing, False
    return order, True


def checkout_fields(
    order: RaiffeisenOrder,
    runtime: RaiffeisenRuntime,
    *,
    now: datetime | None = None,
) -> dict[str, str] | None:
    """Return the original signed quote only while its checkout is open."""
    if (
        order.environment != runtime.environment
        or order.merchant_id != runtime.merchant_id
        or order.terminal_id != runtime.terminal_id
    ):
        raise RaiffeisenOrderConflict("Order gateway configuration mismatch.")
    if order.status != "created" or as_utc(order.checkout_expires_at) <= as_utc(now or _now()):
        return None
    return runtime.protocol.create_checkout_fields(
        order_id=order.id,
        purchase_time=order.purchase_time,
        amount_minor=order.amount_minor,
        session_data=order.session_data,
        delay=order.delay,
    )


def _fingerprint(notification: VerifiedNotification) -> str:
    # Hash verified values only. Neither the raw token nor a raw callback body
    # is persisted as an audit payload.
    values = (
        notification.merchant_id, notification.terminal_id, notification.order_id,
        notification.purchase_time, notification.amount_minor, notification.currency,
        notification.transaction_id, notification.transaction_code,
        notification.approval_code, notification.delay, notification.session_data,
        notification.alt_currency, notification.alt_total_amount,
        _digest(notification.token) if notification.token else "",
        notification.token_expiry,
    )
    return _digest(json.dumps(values, separators=(",", ":"), ensure_ascii=True))


def _match_order(
    order: RaiffeisenOrder | None,
    notification: VerifiedNotification,
    runtime: RaiffeisenRuntime,
) -> None:
    if order is None:
        raise RaiffeisenOrderMismatch("unknown_order")
    if (
        order.environment != runtime.environment
        or order.merchant_id != notification.merchant_id
        or order.terminal_id != notification.terminal_id
        or order.merchant_id != runtime.merchant_id
        or order.terminal_id != runtime.terminal_id
        or order.amount_minor != notification.amount_minor
        or order.currency != notification.currency
        or order.purchase_time != notification.purchase_time
        or order.session_data != notification.session_data
        or order.delay != notification.delay
        or notification.alt_currency
        or notification.alt_total_amount
    ):
        raise RaiffeisenOrderMismatch("order_mismatch")


def _save_token(
    db: Session,
    order: RaiffeisenOrder,
    notification: VerifiedNotification,
    runtime: RaiffeisenRuntime,
) -> None:
    if not notification.token:
        return
    fingerprint = _digest(notification.token)
    query = select(RaiffeisenCardToken).where(
        RaiffeisenCardToken.user_id == order.user_id,
        RaiffeisenCardToken.environment == order.environment,
        RaiffeisenCardToken.merchant_id == order.merchant_id,
        RaiffeisenCardToken.token_fingerprint == fingerprint,
        RaiffeisenCardToken.token_expiry == notification.token_expiry,
    )
    if db.scalar(query) is not None:
        return
    try:
        with db.begin_nested():
            db.add(
                RaiffeisenCardToken(
                    user_id=order.user_id,
                    initial_order_id=order.id,
                    environment=order.environment,
                    merchant_id=order.merchant_id,
                    token_fingerprint=fingerprint,
                    token_ciphertext=runtime.token_cipher.encrypt(
                        notification.token.encode("ascii")
                    ).decode("ascii"),
                    token_expiry=notification.token_expiry,
                    initial_authorized_xid=notification.transaction_id,
                )
            )
            db.flush()
    except IntegrityError:
        # Another order may have registered the same card concurrently.
        if db.scalar(query) is None:
            raise


def process_notification(
    db: Session,
    *,
    notification: VerifiedNotification,
    runtime: RaiffeisenRuntime,
) -> NotificationOutcome:
    """Commit an event and state together before acknowledging the gateway.

    PostgreSQL locks the order row. Unique event constraints also provide a
    retry boundary on SQLite, where SELECT FOR UPDATE is not available.
    This function never changes users or grants paid entitlements.
    """
    fingerprint = _fingerprint(notification)
    for attempt in range(2):
        try:
            order = db.scalar(
                select(RaiffeisenOrder)
                .where(RaiffeisenOrder.id == notification.order_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            _match_order(order, notification, runtime)
            existing = db.scalar(
                select(RaiffeisenNotifyEvent).where(
                    RaiffeisenNotifyEvent.fingerprint == fingerprint
                )
            )
            if existing is not None:
                outcome = NotificationOutcome(existing.accepted, existing.reason, True)
                db.commit()
                return outcome
            event = RaiffeisenNotifyEvent(
                order_id=order.id,
                fingerprint=fingerprint,
                xid=notification.transaction_id,
                transaction_code=notification.transaction_code,
                approval_code=notification.approval_code,
                accepted=False,
                reason="pending",
            )
            db.add(event)
            db.flush()
            # On SQLite, inserting the event obtains the write lock. Refresh
            # after that insertion to avoid acting on a stale pre-lock state.
            db.refresh(order)
            accepted, reason = True, "ok"
            if notification.is_authorized:
                if order.authorized_xid and order.authorized_xid != notification.transaction_id:
                    accepted, reason = False, "different_authorization"
                elif order.status in {"canceled", "refunded"}:
                    accepted, reason = False, "closed_order"
                else:
                    if order.status != "captured":
                        order.status = "authorized"
                    order.authorized_xid = notification.transaction_id
                    order.transaction_code = notification.transaction_code
                    order.updated_at = _now()
                    _save_token(db, order, notification, runtime)
            elif order.status in {"created", "declined"}:
                order.status = "declined"
                order.transaction_code = notification.transaction_code
                order.updated_at = _now()
            event.accepted, event.reason = accepted, reason
            db.commit()
            return NotificationOutcome(accepted, reason)
        except RaiffeisenOrderMismatch:
            db.rollback()
            raise
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(RaiffeisenNotifyEvent).where(
                    RaiffeisenNotifyEvent.fingerprint == fingerprint
                )
            )
            if existing is not None:
                outcome = NotificationOutcome(existing.accepted, existing.reason, True)
                db.commit()
                return outcome
            db.rollback()
            if attempt == 1:
                raise
        except Exception:
            db.rollback()
            raise
    raise RuntimeError("Notification processing did not produce a result.")
