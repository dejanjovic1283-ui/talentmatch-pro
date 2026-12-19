"""Streamlit 1.63 AppTest coverage with offline authentication and API fixtures."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest
from streamlit.logger import set_log_level


FRONTEND = Path(__file__).resolve().parents[1]
if str(FRONTEND) not in sys.path:
    sys.path.insert(0, str(FRONTEND))
PAGE = FRONTEND / "pages" / "bank_test.py"


def order_payload(**changes):
    result = {
        "order_id": "a" * 20, "status": "created", "amount_minor": 100,
        "currency": "941", "environment": "test", "authorization_received": False,
        "checkout_open": True,
        "checkout_url": "https://api.talentmatchcv.com/billing/raiffeisen/checkout/" + "a" * 20 + "?token=" + "b" * 32,
    }
    result.update(changes)
    return result


def response(payload=None, code=200):
    result = Mock(status_code=code)
    result.json.return_value = deepcopy(payload)
    return result


class BankTestUITests(unittest.TestCase):
    def setUp(self):
        set_log_level("ERROR")
        auth = types.ModuleType("auth_utils")
        auth.BACKEND_URL = "https://api.talentmatchcv.com"
        auth.get_config = Mock(side_effect=lambda _name, default="": default)
        auth.is_logged_in = Mock(return_value=True)
        auth.is_admin_user = Mock(return_value=True)
        auth.get_profile = Mock(return_value={"id": 1, "is_admin": True})
        auth.api_get = Mock(return_value=response(order_payload(checkout_url=None)))
        auth.api_post = Mock(return_value=response(order_payload(), code=201))
        sidebar = types.ModuleType("components.sidebar")
        sidebar.render_sidebar = Mock()
        ui = types.ModuleType("components.ui")
        ui.apply_global_styles = Mock()
        self.modules = patch.dict(sys.modules, {
            "auth_utils": auth, "components.sidebar": sidebar, "components.ui": ui,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.auth = auth
        self.app = AppTest.from_file(str(PAGE), default_timeout=10)

    def run_page(self):
        self.app.run()
        self.assertEqual(len(self.app.exception), 0)
        return self.app

    def button(self, label):
        return next(button for button in self.app.button if button.label == label)

    def create_checkout(self):
        self.run_page()
        self.app.checkbox[0].check().run()
        self.button("Create test checkout").click().run()
        self.assertEqual(len(self.app.exception), 0)

    def test_logged_out_and_non_admin_users_cannot_reach_creation(self):
        for logged_in, is_admin in ((False, False), (True, False)):
            self.auth.is_logged_in.return_value = logged_in
            self.auth.is_admin_user.return_value = is_admin
            self.app = AppTest.from_file(str(PAGE))
            self.app.session_state["bank_test_order"] = order_payload()
            self.run_page()
            self.assertEqual(len(self.app.button), 0)
            self.assertNotIn("bank_test_order", self.app.session_state)
        self.auth.api_get.assert_not_called()
        self.auth.api_post.assert_not_called()

    def test_test_card_acknowledgement_is_required_before_creation(self):
        self.run_page()
        self.assertTrue(self.button("Create test checkout").disabled)
        self.auth.api_post.assert_not_called()
        self.app.checkbox[0].check().run()
        self.assertFalse(self.button("Create test checkout").disabled)
        self.button("Create test checkout").click().run()
        self.assertEqual(self.auth.api_post.call_count, 1)
        call = self.auth.api_post.call_args
        self.assertEqual(call.args, ("/billing/raiffeisen/orders",))
        self.assertEqual(set(call.kwargs["json"]), {"idempotency_key"})
        self.assertEqual(self.app.session_state["bank_test_order"]["status"], "created")
        self.assertEqual(len(self.app.get("link_button")), 1)

    def test_failed_creation_retry_reuses_the_same_idempotency_key(self):
        self.auth.api_post.side_effect = [response(code=503), response(order_payload(), code=200)]
        self.run_page()
        self.app.checkbox[0].check().run()
        self.button("Create test checkout").click().run()
        self.assertEqual(len(self.app.error), 1)
        self.button("Create test checkout").click().run()
        calls = self.auth.api_post.call_args_list
        self.assertEqual(calls[0].kwargs["json"], calls[1].kwargs["json"])
        self.assertEqual(self.app.session_state["bank_test_order"]["order_id"], "a" * 20)

    def test_refresh_is_get_only_and_processed_order_loses_its_link(self):
        self.create_checkout()
        self.auth.api_get.return_value = response(order_payload(
            status="authorized", authorization_received=True, checkout_open=False, checkout_url=None,
        ))
        self.button("Refresh order status").click().run()
        self.assertEqual(self.auth.api_post.call_count, 1)
        self.auth.api_get.assert_called_once_with("/billing/raiffeisen/orders/" + "a" * 20)
        self.assertEqual(len(self.app.get("link_button")), 0)
        self.assertIn("Capture is a separate step", self.app.warning[0].value)
        self.assertNotIn("is_pro", self.app.session_state.filtered_state)

    def test_return_order_hint_loads_owned_status_without_creating_an_order(self):
        self.app.query_params["order"] = "a" * 20
        self.run_page()
        self.auth.api_get.assert_called_once_with("/billing/raiffeisen/orders/" + "a" * 20)
        self.auth.api_post.assert_not_called()
        self.run_page()
        self.assertEqual(self.auth.api_get.call_count, 1)

    def test_failed_owner_scoped_return_lookup_never_uses_untrusted_state(self):
        self.app.query_params["order"] = "c" * 20
        self.auth.api_get.return_value = response(code=404)
        self.run_page()
        self.assertNotIn("bank_test_order", self.app.session_state)
        self.assertEqual(len(self.app.warning), 1)
        self.auth.api_post.assert_not_called()

    def test_owner_switch_clears_cached_link_and_requires_new_test_acknowledgement(self):
        self.create_checkout()
        self.auth.get_profile.return_value = {"id": 2, "is_admin": True}
        self.run_page()
        self.assertNotIn("bank_test_order", self.app.session_state)
        self.assertFalse(self.app.checkbox[0].value)
        self.assertEqual(self.app.session_state["bank_test_owner"], 2)
        self.assertEqual(self.auth.api_post.call_count, 1)

    def test_new_test_is_an_explicit_action_with_a_new_idempotency_key(self):
        self.create_checkout()
        first_key = self.auth.api_post.call_args.kwargs["json"]["idempotency_key"]
        self.button("Start a new test").click().run()
        self.assertFalse(self.app.checkbox[0].value)
        self.app.checkbox[0].check().run()
        self.button("Create test checkout").click().run()
        second_key = self.auth.api_post.call_args.kwargs["json"]["idempotency_key"]
        self.assertNotEqual(first_key, second_key)

    def test_untrusted_browser_destination_is_not_rendered(self):
        self.auth.api_post.return_value = response(order_payload(
            checkout_url=order_payload()["checkout_url"].replace("api.talentmatchcv.com", "untrusted.example")
        ))
        self.create_checkout()
        self.assertNotIn("bank_test_order", self.app.session_state)
        self.assertEqual(len(self.app.get("link_button")), 0)
        self.assertEqual(len(self.app.error), 1)


if __name__ == "__main__":
    unittest.main()
