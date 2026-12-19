"""Validate test checkout responses and scope browser state to its owner."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
import re
from urllib.parse import parse_qsl, urlsplit


STATE_PREFIX = "bank_test_"
ORDER_STATUSES = frozenset({"created", "authorized", "declined", "captured", "refunded", "canceled"})


def clear_bank_test_state(state: MutableMapping) -> None:
    for key in list(state):
        if isinstance(key, str) and key.startswith(STATE_PREFIX):
            del state[key]


def prepare_bank_test_owner(state: MutableMapping, user_id: int) -> None:
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("A verified user identifier is required.")
    if state.get(STATE_PREFIX + "owner") != user_id:
        clear_bank_test_state(state)
        state[STATE_PREFIX + "owner"] = user_id


def _browser_origin(value: str) -> tuple[str, str, int]:
    if (
        not isinstance(value, str) or not value or len(value) > 2048
        or "\\" in value or any(ord(c) < 33 or ord(c) == 127 for c in value)
    ):
        raise ValueError("Invalid checkout URL.")
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname
        or parts.username is not None or parts.password is not None
        or "%" in parts.netloc
    ):
        raise ValueError("Invalid checkout URL.")
    if parts.scheme == "http" and parts.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Public checkout URLs require HTTPS.")
    port = parts.port
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid checkout port.")
    return parts.scheme, parts.hostname.lower(), port or (443 if parts.scheme == "https" else 80)


def validate_order_payload(payload: object, *, public_api_base: str) -> dict:
    if not isinstance(payload, Mapping):
        raise ValueError("Invalid test order response.")
    order_id = payload.get("order_id")
    status = payload.get("status")
    amount = payload.get("amount_minor")
    if (
        not isinstance(order_id, str) or re.fullmatch(r"[a-f0-9]{20}", order_id) is None
        or not isinstance(status, str) or status not in ORDER_STATUSES
        or type(amount) is not int or not 1 <= amount <= 999_999_999_999
        or payload.get("currency") != "941" or payload.get("environment") != "test"
        or type(payload.get("authorization_received")) is not bool
        or type(payload.get("checkout_open")) is not bool
        or (payload["checkout_open"] and status != "created")
    ):
        raise ValueError("Invalid test order response.")
    checkout_url = payload.get("checkout_url")
    if checkout_url is not None:
        expected_origin = _browser_origin(public_api_base)
        base = urlsplit(public_api_base)
        if base.path not in {"", "/"} or base.query or base.fragment:
            raise ValueError("Invalid public API origin.")
        if not payload["checkout_open"] or _browser_origin(checkout_url) != expected_origin:
            raise ValueError("Invalid checkout destination.")
        parts = urlsplit(checkout_url)
        query = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=2)
        if (
            parts.path != "/billing/raiffeisen/checkout/" + order_id or parts.fragment
            or len(query) != 1 or query[0][0] != "token"
            or re.fullmatch(r"[A-Za-z0-9_-]{32}", query[0][1]) is None
        ):
            raise ValueError("Invalid checkout destination.")
    return {
        "order_id": order_id,
        "status": status,
        "amount_minor": amount,
        "currency": "941",
        "environment": "test",
        "authorization_received": payload["authorization_received"],
        "checkout_open": payload["checkout_open"],
        "checkout_url": checkout_url,
    }


def merge_order_snapshot(current: dict | None, fresh: dict) -> dict:
    """A read-only status refresh may retain the same still-open checkout link."""
    merged = dict(fresh)
    if current is not None:
        for field in ("order_id", "amount_minor", "currency", "environment"):
            if current[field] != fresh[field]:
                raise ValueError("The test order identity changed.")
        if fresh["checkout_open"] and fresh.get("checkout_url") is None:
            merged["checkout_url"] = current.get("checkout_url")
    if not fresh["checkout_open"]:
        merged["checkout_url"] = None
    return merged
