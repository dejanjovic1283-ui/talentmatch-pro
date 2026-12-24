"""Notification rejection diagnostics must preserve verification and privacy."""

from __future__ import annotations

import base64
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

import raiffeisen_api
import test_raiffeisen_billing as billing_fixture
from models import User
from raiffeisen_api import create_raiffeisen_router, get_raiffeisen_runtime
from raiffeisen_gateway import RaiffeisenProtocolError
from raiffeisen_models import RaiffeisenCardToken, RaiffeisenNotifyEvent


class NotifyDiagnosticsTests(billing_fixture.BillingFixture):
    post_notify = billing_fixture.BillingAPITests.post_notify

    def setUp(self):
        super().setUp()
        self.app = FastAPI()

        def database_dependency():
            with self.sessions() as db:
                yield db

        def admin_dependency(db=Depends(database_dependency)):
            return db.get(User, self.users[0].id)

        @self.app.middleware("http")
        async def attach_request_id(request: Request, call_next):
            request.state.request_id = request.headers.get(
                "X-Request-ID", "rb-notify-test-0001"
            )
            return await call_next(request)

        self.app.include_router(create_raiffeisen_router(
            database_dependency=database_dependency,
            admin_dependency=admin_dependency,
        ))
        self.app.dependency_overrides[get_raiffeisen_runtime] = lambda: self.runtime
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def assert_rejected(self, fields, reason):
        with self.assertLogs("talentmatch.raiffeisen", level="WARNING") as captured:
            response = self.post_notify(fields)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.text, "Invalid notification.\n")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(len(captured.records), 1)
        record = captured.records[0]
        self.assertIn("reason=" + reason + " ", record.getMessage())
        self.assertEqual(record.event, "raiffeisen_notify_rejected")
        self.assertEqual(record.request_id, "rb-notify-test-0001")
        self.assertEqual(record.status_code, 400)
        self.assertIsNone(record.exc_info)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)
        return record.getMessage()

    def test_invalid_signature_stays_rejected_without_exposing_values(self):
        order = self.order()
        fields = self.notification_fields(
            order, UPCToken="ABCDEF0123456789ABCDEF0123456789", UPCTokenExp="122028"
        )
        signature = fields["Signature"]
        fields["TotalAmount"] = "101"
        fields["Email"] = "person@example.test"
        fields["ProxyPan"] = "4999999999990011"
        fields["DO_NOT_LOG_THIS_FIELD"] = "private-extension-value"
        message = self.assert_rejected(fields, "invalid_signature")
        for secret in (
            signature, fields["UPCToken"], order.session_data, fields["Email"],
            fields["ProxyPan"], "DO_NOT_LOG_THIS_FIELD", "private-extension-value",
        ):
            self.assertNotIn(secret, message)
        self.assertIn("Signature:" + str(len(signature)), message)
        self.assertIn("UPCToken:32", message)
        self.db.refresh(order)
        self.assertEqual(order.status, "created")

    def test_missing_required_field_has_a_fixed_reason(self):
        fields = self.notification_fields(self.order())
        del fields["MerchantID"]
        self.assert_rejected(fields, "missing_MerchantID")

    def test_duplicate_field_logs_lengths_without_the_duplicate_values(self):
        order = self.order()
        fields = list(self.notification_fields(order).items())
        message = self.assert_rejected(fields + [("OrderID", "private-duplicate")], "duplicate_OrderID")
        self.assertIn("OrderID:20+17", message)
        self.assertNotIn(order.id, message)
        self.assertNotIn("private-duplicate", message)

    def test_invalid_token_expiry_has_a_fixed_reason(self):
        fields = self.notification_fields(
            self.order(), UPCToken="ABCDEF0123456789", UPCTokenExp="132028"
        )
        message = self.assert_rejected(fields, "invalid_UPCTokenExp")
        self.assertNotIn("132028", message)

    def test_merchant_and_currency_mismatches_remain_rejected(self):
        fields = self.notification_fields(self.order())
        self.assert_rejected(dict(fields, MerchantID="1111111"), "merchant_or_terminal_mismatch")
        self.assert_rejected(dict(fields, Currency="978"), "currency_mismatch")

    def test_malformed_encoding_never_logs_unicode_exception_text(self):
        secret = "NEVER_LOG_THIS_PRIVATE_VALUE"
        for body in (
            ("Signature=" + secret + "&extension=%FF").encode(),
            ("Signature=" + secret + "&extension=").encode() + b"\xff",
        ):
            with self.subTest(body_type=body[-3:]), self.assertLogs(
                "talentmatch.raiffeisen", level="WARNING"
            ) as captured:
                response = self.client.post(
                    "/billing/raiffeisen/notify", content=body,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            self.assertEqual(response.status_code, 400)
            self.assertIn("reason=invalid_encoding ", captured.records[0].getMessage())
            self.assertNotIn(secret, str(captured.output))
            self.assertIsNone(captured.records[0].exc_info)

    def test_excessive_field_count_is_bounded_and_not_reflected(self):
        self.assert_rejected([("private-field-name", "private-value")] * 129, "too_many_fields")

    def test_unknown_protocol_exception_text_is_never_logged(self):
        secret = "PRIVATE_TOKEN_OR_REQUEST_CONTENT"
        with patch.object(
            self.runtime.protocol, "verify_notification",
            side_effect=RaiffeisenProtocolError(secret),
        ):
            message = self.assert_rejected({"unknown": secret}, "invalid_protocol_message")
        self.assertNotIn(secret, message)

    def test_unknown_value_error_text_is_never_logged(self):
        secret = "PRIVATE_PASSWORD_OR_REQUEST_CONTENT"
        with patch.object(
            self.runtime.protocol, "verify_notification", side_effect=ValueError(secret),
        ):
            message = self.assert_rejected({"unknown": secret}, "invalid_form")
        self.assertNotIn(secret, message)

    def test_untrusted_request_id_cannot_enter_the_diagnostic_log(self):
        secret = "private:request:header"
        with self.assertLogs("talentmatch.raiffeisen", level="WARNING") as captured:
            response = self.client.post(
                "/billing/raiffeisen/notify", content=b"unknown=value",
                headers={"Content-Type": "application/x-www-form-urlencoded", "X-Request-ID": secret},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(captured.records[0].request_id)
        self.assertNotIn(secret, str(captured.output))

    def test_valid_signed_token_notification_keeps_the_existing_ack_and_ledger(self):
        order = self.order()
        token = "ABCDEF0123456789ABCDEF0123456789"
        fields = self.notification_fields(order, UPCToken=token, UPCTokenExp="122028")
        expected = self.runtime.protocol.verify_notification(fields).response_text(accept=True)
        with self.assertNoLogs("talentmatch.raiffeisen", level="WARNING"):
            first = self.post_notify(fields)
            second = self.post_notify(fields)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.text, expected)
        self.assertEqual(second.text, expected)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)
        self.assertEqual(self.count(RaiffeisenCardToken), 1)
        self.db.refresh(order)
        self.assertEqual(order.status, "authorized")
        self.assertIsNone(order.captured_at)
        self.db.refresh(self.users[0])
        self.assertFalse(self.users[0].is_pro)

    def test_invalid_signature_never_reaches_database_processing(self):
        fields = self.notification_fields(self.order())
        signature = bytearray(base64.b64decode(fields["Signature"]))
        signature[0] ^= 1
        fields["Signature"] = base64.b64encode(signature).decode()
        with patch.object(raiffeisen_api, "process_notification") as process:
            self.assert_rejected(fields, "invalid_signature")
        process.assert_not_called()

    def test_existing_request_size_and_content_type_limits_are_preserved(self):
        with self.assertNoLogs("talentmatch.raiffeisen", level="WARNING"):
            wrong_type = self.client.post("/billing/raiffeisen/notify", json={})
            oversized = self.client.post(
                "/billing/raiffeisen/notify", content=b"x" * 8193,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        self.assertEqual(wrong_type.status_code, 415)
        self.assertEqual(oversized.status_code, 413)
