"""Administrator-only entry point for the bank-hosted UPC test checkout."""

from __future__ import annotations

from decimal import Decimal
import re
from uuid import uuid4

import streamlit as st
from requests.exceptions import RequestException

from auth_utils import (
    BACKEND_URL, api_get, api_post, get_config, get_profile,
    is_admin_user, is_logged_in,
)
from components.bank_test_state import (
    clear_bank_test_state, merge_order_snapshot, prepare_bank_test_owner,
    validate_order_payload,
)
from components.sidebar import render_sidebar
from components.ui import apply_global_styles


st.set_page_config(page_title="Bank Test | TalentMatch Pro", page_icon="🏦", layout="wide")
apply_global_styles()
render_sidebar()

if not is_logged_in():
    clear_bank_test_state(st.session_state)
    st.info("Sign in with your administrator account to open Bank Test.")
    st.stop()
if not is_admin_user():
    clear_bank_test_state(st.session_state)
    st.error("Bank Test is available to administrators only.")
    st.stop()

profile = get_profile()
owner_id = profile.get("id") if isinstance(profile, dict) else None
try:
    prepare_bank_test_owner(st.session_state, owner_id)
except ValueError:
    clear_bank_test_state(st.session_state)
    st.error("Refresh your signed-in profile before using Bank Test.")
    st.stop()

public_api_base = str(get_config("PUBLIC_API_URL", BACKEND_URL)).rstrip("/")

st.title("Bank Test")
st.caption("Raiffeisen / UPC · administrator tools · test environment")
st.info("Use only the test card details provided by the bank. This page does not activate a Pro subscription.")


def read_response(response) -> dict:
    if response.status_code not in {200, 201}:
        messages = {
            401: "Your session needs to be refreshed. Sign in again.",
            403: "Administrator access is required.",
            404: "Test billing is disabled or this order is not available to your account.",
            409: "This test checkout cannot be reused. Start a new test explicitly.",
            429: "Too many requests. Wait briefly before retrying.",
            503: "The test gateway is not configured or is temporarily unavailable.",
        }
        raise ValueError(messages.get(response.status_code, "The test order request could not be completed."))
    return validate_order_payload(response.json(), public_api_base=public_api_base)


def refresh_order(order_id: str) -> None:
    fresh = read_response(api_get("/billing/raiffeisen/orders/" + order_id))
    if fresh["order_id"] != order_id:
        raise ValueError("The server returned a different test order.")
    current = st.session_state.get("bank_test_order")
    if current is not None and current["order_id"] != order_id:
        current = None
    st.session_state["bank_test_order"] = merge_order_snapshot(current, fresh)


return_order = st.query_params.get("order")
if (
    isinstance(return_order, str) and re.fullmatch(r"[a-f0-9]{20}", return_order)
    and st.session_state.get("bank_test_return_loaded") != return_order
):
    try:
        refresh_order(return_order)
        st.session_state["bank_test_return_loaded"] = return_order
    except (RequestException, ValueError, TypeError):
        st.warning("The returned order could not be loaded. Refresh after signing in with its administrator account.")

order = st.session_state.get("bank_test_order")
if order is None:
    consent = st.checkbox(
        "I will use only the bank's test card details.", key="bank_test_consent"
    )
    if st.button("Create test checkout", type="primary", disabled=not consent):
        key = st.session_state.get("bank_test_idempotency_key")
        if key is None:
            key = uuid4().hex
            st.session_state["bank_test_idempotency_key"] = key
        try:
            st.session_state["bank_test_order"] = read_response(api_post(
                "/billing/raiffeisen/orders", json={"idempotency_key": key}
            ))
            st.rerun()
        except (RequestException, ValueError, TypeError) as exc:
            st.error(str(exc) if isinstance(exc, ValueError) else "The test gateway could not be reached. Retry the same checkout.")
else:
    st.code(order["order_id"], language=None)
    amount = format(Decimal(order["amount_minor"]) / Decimal(100), ".2f")
    left, right = st.columns(2)
    left.metric("Test amount", f"RSD {amount}")
    right.metric("Recorded status", order["status"])
    if order["status"] == "authorized":
        st.success("The signed bank notification confirms preauthorization.")
        st.warning("Capture is a separate step. This result does not activate Pro.")
    elif order["status"] == "declined":
        st.warning("The signed bank notification records a declined test authorization.")
    elif order["status"] == "created":
        st.caption("No completed authorization has been recorded yet. Bank notifications can arrive after the browser return.")
    if order.get("checkout_url") and order["checkout_open"]:
        st.link_button("Open bank test checkout", order["checkout_url"], type="primary")
        st.caption("Checkout opens in a new tab. Return here to refresh the recorded status.")
    elif order["status"] == "created" and not order["checkout_open"]:
        st.warning("The test checkout link has expired.")
    if st.button("Refresh order status"):
        try:
            refresh_order(order["order_id"])
            st.rerun()
        except (RequestException, ValueError, TypeError) as exc:
            st.error(str(exc) if isinstance(exc, ValueError) else "Order status could not be refreshed. Try again.")
    if st.button("Start a new test"):
        clear_bank_test_state(st.session_state)
        prepare_bank_test_owner(st.session_state, owner_id)
        st.query_params.pop("order", None)
        st.rerun()

st.caption("The bank processes card details on its own test checkout. Only an authenticated administrator can read an order's recorded status here.")
