"""Frontend order-state tests without importing Streamlit or authentication."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "raiffeisen_frontend_state", ROOT / "frontend" / "components" / "bank_test_state.py"
)
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)


def payload(**changes):
    value = {
        "order_id": "a" * 20, "status": "created", "amount_minor": 100,
        "currency": "941", "environment": "test", "authorization_received": False,
        "checkout_open": True,
        "checkout_url": "https://api.talentmatchcv.com/billing/raiffeisen/checkout/" + "a" * 20 + "?token=" + "b" * 32,
        "form_fields": {"Signature": "must-not-be-cached", "SD": "must-not-be-cached"},
    }
    value.update(changes)
    return value


class FrontendStateTests(unittest.TestCase):
    def validate(self, value, **kwargs):
        return state.validate_order_payload(
            value, public_api_base=kwargs.get("base", "https://api.talentmatchcv.com")
        )

    def test_minimal_state_does_not_cache_bank_fields_or_signature(self):
        result = self.validate(payload())
        self.assertEqual(result["order_id"], "a" * 20)
        self.assertNotIn("form_fields", result)
        self.assertNotIn("Signature", str(result))
        self.assertNotIn("must-not-be-cached", str(result))

    def test_snapshot_may_have_no_link_while_checkout_is_open(self):
        self.assertIsNone(self.validate(payload(checkout_url=None))["checkout_url"])

    def test_invalid_identity_price_currency_environment_status_or_flags_are_rejected(self):
        for changes in (
            {"order_id": "<script>"}, {"amount_minor": True}, {"amount_minor": 0},
            {"amount_minor": "100"}, {"currency": "978"}, {"environment": "production"},
            {"status": "paid"}, {"status": []}, {"authorization_received": "false"},
            {"checkout_open": "true"}, {"status": "authorized"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.validate(payload(**changes))

    def test_untrusted_or_malformed_checkout_destinations_are_rejected(self):
        good = payload()["checkout_url"]
        for url in (
            good.replace("api.talentmatchcv.com", "untrusted.example"),
            good.replace("https:", "http:"),
            good.replace("api.talentmatchcv.com", "user:pass@api.talentmatchcv.com"),
            good.replace("a" * 20, "c" * 20), good + "#fragment", good + "&x=y",
            good + "&token=" + "b" * 32, good.replace("b" * 32, "short"),
            "javascript:alert(1)", good.replace("/billing/", "/other/"), {},
            good.replace("api.talentmatchcv.com", "api.talentmatchcv.com:0"),
            good.replace("api.talentmatchcv.com", "api.talentmatchcv.com\\@untrusted.example"),
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.validate(payload(checkout_url=url))

    def test_https_public_and_http_loopback_origins_are_supported(self):
        self.assertIsNotNone(self.validate(payload())["checkout_url"])
        for base in ("http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"):
            url = payload()["checkout_url"].replace("https://api.talentmatchcv.com", base)
            self.assertIsNotNone(self.validate(payload(checkout_url=url), base=base)["checkout_url"])

    def test_status_refresh_retains_only_the_same_open_order_link(self):
        current = self.validate(payload())
        snapshot = self.validate(payload(checkout_url=None))
        merged = state.merge_order_snapshot(current, snapshot)
        self.assertEqual(merged["checkout_url"], current["checkout_url"])
        self.assertIsNone(snapshot["checkout_url"])
        for changes in ({"order_id": "c" * 20}, {"amount_minor": 101}):
            with self.assertRaises(ValueError):
                state.merge_order_snapshot(current, self.validate(payload(checkout_url=None, **changes)))

    def test_processed_or_expired_snapshot_removes_the_link(self):
        current = self.validate(payload())
        for changes in ({"checkout_open": False}, {"status": "authorized", "authorization_received": True, "checkout_open": False}):
            snapshot = self.validate(payload(checkout_url=None, **changes))
            self.assertIsNone(state.merge_order_snapshot(current, snapshot)["checkout_url"])

    def test_owner_switch_and_logout_clear_payment_state_only(self):
        session = {"token": "unrelated-auth-state", "bank_test_owner": 1, "bank_test_order": payload(), "bank_test_idempotency_key": "old"}
        state.prepare_bank_test_owner(session, 1)
        self.assertIn("bank_test_order", session)
        state.prepare_bank_test_owner(session, 2)
        self.assertEqual(session, {"token": "unrelated-auth-state", "bank_test_owner": 2})
        state.clear_bank_test_state(session)
        self.assertEqual(session, {"token": "unrelated-auth-state"})

    def test_unverified_owner_identifiers_are_rejected(self):
        for value in (None, True, 0, -1, "1"):
            with self.assertRaises(ValueError):
                state.prepare_bank_test_owner({}, value)


if __name__ == "__main__":
    unittest.main()
