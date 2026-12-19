"""Offline test checkout, database, callback, configuration and routing contracts."""

from __future__ import annotations

import ast
import base64
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path as FilePath
from unittest.mock import patch
from urllib.parse import urlencode

BACKEND_DIRECTORY = FilePath(__file__).resolve().parents[1]
if str(BACKEND_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIRECTORY))

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from db import Base
from models import User
from raiffeisen_api import create_raiffeisen_router, get_raiffeisen_runtime
from raiffeisen_config import (
    RaiffeisenConfigurationError, RaiffeisenRuntime, load_raiffeisen_runtime,
)
from raiffeisen_gateway import RaiffeisenGatewayProtocol
from raiffeisen_models import RaiffeisenCardToken, RaiffeisenNotifyEvent, RaiffeisenOrder
from raiffeisen_service import (
    RaiffeisenOrderConflict, RaiffeisenOrderMismatch, checkout_fields,
    create_test_order, process_notification,
)
from test_raiffeisen_gateway import certificate_pem, private_pem


MERCHANT = "1752739"
TERMINAL = "E7880539"


class BillingFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.merchant_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        cls.gateway_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        cls.private_material = private_pem(cls.merchant_key)
        cls.gateway_certificate = certificate_pem(cls.gateway_key)

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="tmp-raiffeisen-billing-")
        self.root = FilePath(self.directory.name)
        self.engine = create_engine(
            "sqlite:///" + str(self.root / "billing.sqlite"),
            connect_args={"check_same_thread": False, "timeout": 15},
        )

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.sessions()
        self.users = [
            User(firebase_uid=f"rb-offline-{index}", email=f"rb-{index}@example.test")
            for index in (1, 2)
        ]
        self.db.add_all(self.users)
        self.db.commit()
        self.runtime = RaiffeisenRuntime(
            merchant_id=MERCHANT,
            terminal_id=TERMINAL,
            test_amount_minor=100,
            protocol=RaiffeisenGatewayProtocol(
                merchant_id=MERCHANT, terminal_id=TERMINAL,
                private_key_pem=self.private_material,
                gateway_certificate_pem=self.gateway_certificate,
            ),
            token_cipher=Fernet(Fernet.generate_key()),
        )

    def tearDown(self) -> None:
        self.db.close()
        self.engine.dispose()
        self.directory.cleanup()

    def order(self, key="offline-checkout-0001", user_id=None, **kwargs):
        return create_test_order(
            self.db,
            user_id=user_id or self.users[0].id,
            idempotency_key=key,
            runtime=kwargs.pop("runtime", self.runtime),
            **kwargs,
        )[0]

    def notification_fields(self, order, **overrides):
        fields = {
            "MerchantID": MERCHANT,
            "TerminalID": TERMINAL,
            "PurchaseTime": order.purchase_time,
            "OrderID": order.id,
            "Delay": order.delay,
            "XID": "offline-xid-0001",
            "Currency": order.currency,
            "TotalAmount": str(order.amount_minor),
            "SD": order.session_data,
            "TranCode": "000",
            "ApprovalCode": "123456",
        }
        fields.update(overrides)
        delay = f",{fields['Delay']}" if fields.get("Delay") else ""
        currency, amount = fields["Currency"], fields["TotalAmount"]
        if fields.get("AltCurrency"):
            currency += "," + fields["AltCurrency"]
            amount += "," + fields["AltTotalAmount"]
        data = (
            f"{fields['MerchantID']};{fields['TerminalID']};{fields['PurchaseTime']};"
            f"{fields['OrderID']}{delay};{fields['XID']};{currency};{amount};"
            f"{fields.get('SD', '')};{fields['TranCode']};{fields.get('ApprovalCode', '')};"
        )
        if fields.get("UPCToken"):
            data += f"{fields['UPCToken']},{fields['UPCTokenExp']};"
        fields["Signature"] = base64.b64encode(
            self.gateway_key.sign(data.encode("ascii"), padding.PKCS1v15(), hashes.SHA1())
        ).decode("ascii")
        return fields

    def notification(self, order, **overrides):
        return self.runtime.protocol.verify_notification(
            self.notification_fields(order, **overrides)
        )

    def process(self, order, **overrides):
        return process_notification(
            self.db, notification=self.notification(order, **overrides), runtime=self.runtime
        )

    def count(self, model):
        return self.db.scalar(select(func.count()).select_from(model))


class OrderLedgerTests(BillingFixture):
    def test_server_price_identity_and_bank_fields_are_persisted(self):
        instant = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)
        order = self.order(now=instant)
        self.assertRegex(order.id, r"^[a-f0-9]{20}$")
        self.assertEqual(order.user_id, self.users[0].id)
        self.assertEqual(order.amount_minor, 100)
        self.assertEqual(order.currency, "941")
        self.assertEqual(order.delay, "1")
        self.assertEqual(order.purchase_time, "261219060000")
        self.assertEqual(order.checkout_expires_at, instant + timedelta(minutes=15))
        self.assertEqual(len(order.session_data), 32)

    def test_idempotency_reuses_original_quote_and_form(self):
        order = self.order()
        original_form = checkout_fields(order, self.runtime)
        changed_price = replace(self.runtime, test_amount_minor=999)
        retried, created = create_test_order(
            self.db, user_id=self.users[0].id,
            idempotency_key="offline-checkout-0001", runtime=changed_price,
        )
        self.assertFalse(created)
        self.assertEqual(retried.id, order.id)
        self.assertEqual(retried.amount_minor, 100)
        self.assertEqual(checkout_fields(retried, changed_price), original_form)
        self.assertEqual(self.count(RaiffeisenOrder), 1)

    def test_idempotency_is_scoped_to_the_authenticated_user(self):
        first = self.order()
        second = self.order(user_id=self.users[1].id)
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(self.count(RaiffeisenOrder), 2)

    def test_new_idempotency_keys_create_distinct_orders(self):
        self.assertNotEqual(self.order().id, self.order("offline-checkout-0002").id)

    def test_invalid_idempotency_keys_are_rejected_without_inserts(self):
        for value in ("short", "", "x" * 129, "x" * 16 + ";", None):
            with self.subTest(value=value):
                with self.assertRaises(RaiffeisenOrderConflict):
                    self.order(value)
        self.assertEqual(self.count(RaiffeisenOrder), 0)

    def test_changed_terminal_cannot_reuse_an_idempotency_key(self):
        self.order()
        with self.assertRaises(RaiffeisenOrderConflict):
            self.order(runtime=replace(self.runtime, terminal_id="E7880540"))

    def test_expired_and_processed_orders_cannot_create_another_form(self):
        instant = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)
        order = self.order(now=instant)
        self.assertIsNone(checkout_fields(order, self.runtime, now=instant + timedelta(minutes=16)))
        self.process(order)
        self.assertIsNone(checkout_fields(order, self.runtime, now=instant))

    def test_authorization_is_persisted_without_granting_pro(self):
        order = self.order()
        outcome = self.process(order)
        self.db.refresh(order)
        self.db.refresh(self.users[0])
        self.assertTrue(outcome.accepted)
        self.assertEqual(order.status, "authorized")
        self.assertEqual(order.authorized_xid, "offline-xid-0001")
        self.assertIsNone(order.captured_at)
        self.assertFalse(self.users[0].is_pro)
        self.assertEqual(self.users[0].plan, "free")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)

    def test_repeated_callback_has_one_event_and_the_same_outcome(self):
        order = self.order()
        self.process(order)
        replay = self.process(order)
        self.assertTrue(replay.accepted)
        self.assertTrue(replay.duplicate)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)

    def test_valid_decline_has_no_paid_side_effects(self):
        order = self.order()
        outcome = self.process(order, TranCode="116", ApprovalCode="")
        self.db.refresh(order)
        self.assertTrue(outcome.accepted)
        self.assertEqual(order.status, "declined")
        self.assertIsNone(order.authorized_xid)
        self.assertEqual(self.count(RaiffeisenCardToken), 0)
        self.assertFalse(self.users[0].is_pro)

    def test_late_decline_does_not_downgrade_authorization(self):
        order = self.order()
        self.process(order)
        self.process(order, TranCode="116", ApprovalCode="")
        self.db.refresh(order)
        self.assertEqual(order.status, "authorized")
        self.assertEqual(order.transaction_code, "000")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 2)

    def test_later_genuine_authorization_can_follow_a_decline(self):
        order = self.order()
        self.process(order, TranCode="116", ApprovalCode="")
        self.process(order, XID="offline-xid-0002")
        self.db.refresh(order)
        self.assertEqual(order.status, "authorized")
        self.assertEqual(order.authorized_xid, "offline-xid-0002")

    def test_second_distinct_authorization_is_reversed_and_replay_stays_reversed(self):
        order = self.order()
        self.process(order)
        outcome = self.process(order, XID="offline-xid-0002")
        replay = self.process(order, XID="offline-xid-0002")
        self.db.refresh(order)
        self.assertFalse(outcome.accepted)
        self.assertEqual(outcome.reason, "different_authorization")
        self.assertFalse(replay.accepted)
        self.assertTrue(replay.duplicate)
        self.assertEqual(order.authorized_xid, "offline-xid-0001")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 2)

    def test_verified_but_mismatched_order_fields_are_rejected(self):
        order = self.order()
        for overrides in (
            {"TotalAmount": "101"}, {"PurchaseTime": "261219000000"},
            {"SD": "another-session"}, {"Delay": "0"},
            {"AltCurrency": "978", "AltTotalAmount": "100"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(RaiffeisenOrderMismatch):
                    self.process(order, **overrides)
        self.db.refresh(order)
        self.assertEqual(order.status, "created")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)

    def test_unknown_order_is_rejected(self):
        order = self.order()
        with self.assertRaises(RaiffeisenOrderMismatch):
            self.process(order, OrderID="f" * 20)

    def test_checkout_expiry_does_not_discard_a_genuine_late_callback(self):
        order = self.order()
        order.checkout_expires_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
        self.db.commit()
        self.assertTrue(self.process(order).accepted)

    def test_tokens_are_encrypted_and_not_duplicated(self):
        order = self.order()
        token = "a" * 32
        self.process(order, UPCToken=token, UPCTokenExp="092029")
        self.process(order, UPCToken=token, UPCTokenExp="092029")
        stored = self.db.scalar(select(RaiffeisenCardToken))
        self.assertEqual(self.count(RaiffeisenCardToken), 1)
        self.assertNotIn(token, stored.token_ciphertext)
        self.assertEqual(self.runtime.token_cipher.decrypt(stored.token_ciphertext.encode()), token.encode())
        self.assertEqual(stored.initial_order_id, order.id)
        self.assertEqual(stored.token_expiry, "092029")

    def test_same_card_from_another_order_has_one_scoped_token_record(self):
        first, second = self.order(), self.order("offline-checkout-0002")
        for order in (first, second):
            self.process(order, UPCToken="a" * 32, UPCTokenExp="092029")
        self.assertEqual(self.count(RaiffeisenCardToken), 1)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 2)

    def test_same_token_for_another_user_is_separate(self):
        first, second = self.order(), self.order(user_id=self.users[1].id)
        for order in (first, second):
            self.process(order, UPCToken="a" * 32, UPCTokenExp="092029")
        self.assertEqual(self.count(RaiffeisenCardToken), 2)

    def test_encryption_failure_rolls_back_the_event_and_order(self):
        order = self.order()

        class BrokenCipher:
            def encrypt(self, _data):
                raise RuntimeError("Offline encryption fixture failure.")

        with self.assertRaises(RuntimeError):
            process_notification(
                self.db,
                notification=self.notification(order, UPCToken="a" * 32, UPCTokenExp="092029"),
                runtime=replace(self.runtime, token_cipher=BrokenCipher()),
            )
        self.db.refresh(order)
        self.assertEqual(order.status, "created")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)
        self.assertEqual(self.count(RaiffeisenCardToken), 0)

    def test_commit_failure_does_not_leave_an_accepted_event(self):
        order = self.order()
        with patch.object(self.db, "commit", side_effect=OperationalError("offline", None, Exception())):
            with self.assertRaises(OperationalError):
                self.process(order)
        self.db.refresh(order)
        self.assertEqual(order.status, "created")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)

    def test_captured_state_is_preserved_on_late_authorization(self):
        order = self.order()
        self.process(order)
        order.status = "captured"
        order.captured_at = datetime.now(timezone.utc)
        self.db.commit()
        self.process(order, ApprovalCode="654321")
        self.db.refresh(order)
        self.assertEqual(order.status, "captured")
        self.assertIsNotNone(order.captured_at)

    def test_closed_order_does_not_accept_a_new_authorization(self):
        order = self.order()
        order.status = "canceled"
        self.db.commit()
        self.assertFalse(self.process(order).accepted)
        self.db.refresh(order)
        self.assertEqual(order.status, "canceled")

    def test_concurrent_duplicate_notifications_have_one_result(self):
        order = self.order()
        notification = self.notification(order)
        self.db.rollback()
        def worker(_):
            with self.sessions() as db:
                return process_notification(db, notification=notification, runtime=self.runtime)
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(worker, range(4)))
        self.assertTrue(all(item.accepted for item in outcomes))
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)
        self.db.refresh(order)
        self.assertEqual(order.status, "authorized")

    def test_concurrent_distinct_authorizations_accept_only_one(self):
        order = self.order()
        notifications = [self.notification(order, XID=f"offline-xid-{i:04d}") for i in (1, 2)]
        self.db.rollback()
        def worker(notification):
            with self.sessions() as db:
                return process_notification(db, notification=notification, runtime=self.runtime)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, notifications))
        self.assertEqual(sum(item.accepted for item in outcomes), 1)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 2)

    def test_concurrent_idempotent_requests_create_one_order(self):
        user_id = self.users[0].id
        self.db.rollback()
        def worker(_):
            with self.sessions() as db:
                return create_test_order(
                    db, user_id=user_id, idempotency_key="parallel-checkout-0001", runtime=self.runtime
                )[0].id
        with ThreadPoolExecutor(max_workers=4) as pool:
            identifiers = list(pool.map(worker, range(4)))
        self.assertEqual(len(set(identifiers)), 1)
        self.assertEqual(self.count(RaiffeisenOrder), 1)

    def test_database_enforces_order_uniqueness_amount_and_currency(self):
        order = self.order()
        for changes in (
            {"id": "f" * 20}, {"id": "e" * 20, "idempotency_hash": "e" * 64, "amount_minor": 0},
            {"id": "d" * 20, "idempotency_hash": "d" * 64, "currency": "978"},
        ):
            values = {
                column.name: getattr(order, column.name)
                for column in RaiffeisenOrder.__table__.columns
            }
            values.update(changes)
            with self.assertRaises(IntegrityError):
                self.db.add(RaiffeisenOrder(**values))
                self.db.commit()
            self.db.rollback()

    def test_postgresql_ddl_compiles_with_foreign_keys_and_constraints(self):
        for model in (RaiffeisenOrder, RaiffeisenNotifyEvent, RaiffeisenCardToken):
            ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
            self.assertIn("FOREIGN KEY", ddl)
        ddl = str(CreateTable(RaiffeisenOrder.__table__).compile(dialect=postgresql.dialect()))
        self.assertIn("uq_rb_order_idempotency", ddl)
        self.assertIn("ck_rb_order_amount", ddl)


class BillingAPITests(BillingFixture):
    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        def database_dependency():
            with self.sessions() as db:
                yield db
        def admin_dependency(request: Request, db=Depends(database_dependency)):
            identity = request.headers.get("authorization", "")
            if not identity:
                raise HTTPException(401, "Authentication required.")
            if identity == "Bearer ordinary-user":
                raise HTTPException(403, "Administrator required.")
            user_id = self.users[1].id if identity == "Bearer second-admin" else self.users[0].id
            return db.get(User, user_id)
        self.app.include_router(create_raiffeisen_router(
            database_dependency=database_dependency, admin_dependency=admin_dependency
        ))
        self.app.dependency_overrides[get_raiffeisen_runtime] = lambda: self.runtime
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer administrator"}

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def create_api_order(self, key="api-checkout-key-0001", **kwargs):
        return self.client.post(
            "/billing/raiffeisen/orders",
            json={"idempotency_key": key}, headers=kwargs.pop("headers", self.headers), **kwargs,
        )

    def post_notify(self, fields):
        return self.client.post(
            "/billing/raiffeisen/notify",
            content=urlencode(fields).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def test_order_creation_requires_administrator_authentication(self):
        self.assertEqual(self.create_api_order(headers={}).status_code, 401)
        self.assertEqual(self.create_api_order(headers={"Authorization": "Bearer ordinary-user"}).status_code, 403)
        self.assertEqual(self.count(RaiffeisenOrder), 0)

    def test_order_api_returns_the_server_priced_test_form(self):
        result = self.create_api_order()
        self.assertEqual(result.status_code, 201)
        payload = result.json()
        self.assertEqual(payload["amount_minor"], 100)
        self.assertEqual(payload["environment"], "test")
        self.assertEqual(payload["form_fields"]["Currency"], "941")
        self.assertEqual(payload["form_fields"]["Delay"], "1")
        self.assertTrue(payload["checkout_open"])
        self.assertEqual(payload["gateway_url"], "https://ecg.test.upc.ua/rbrs/pay")
        self.assertEqual(result.headers["cache-control"], "no-store")

    def test_client_cannot_supply_a_price_or_extra_checkout_fields(self):
        result = self.client.post(
            "/billing/raiffeisen/orders", headers=self.headers,
            json={"idempotency_key": "api-checkout-key-0001", "amount_minor": 1},
        )
        self.assertEqual(result.status_code, 422)
        self.assertEqual(self.count(RaiffeisenOrder), 0)

    def test_api_idempotency_returns_the_same_signed_form(self):
        first, second = self.create_api_order(), self.create_api_order()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(self.count(RaiffeisenOrder), 1)

    def test_order_status_is_owner_scoped_and_does_not_return_form_secrets(self):
        order_id = self.create_api_order().json()["order_id"]
        path = "/billing/raiffeisen/orders/" + order_id
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["form_fields"])
        self.assertIsNone(response.json()["gateway_url"])
        self.assertNotIn("session_data", response.json())
        self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer second-admin"}).status_code, 404)

    def test_unknown_and_malformed_order_identifiers(self):
        self.assertEqual(
            self.client.get("/billing/raiffeisen/orders/" + "f" * 20, headers=self.headers).status_code, 404
        )
        self.assertEqual(
            self.client.get("/billing/raiffeisen/orders/bad", headers=self.headers).status_code, 422
        )

    def test_status_lookup_does_not_generate_another_payment_signature(self):
        order_id = self.create_api_order().json()["order_id"]
        with patch.object(
            self.runtime.protocol, "create_checkout_fields",
            side_effect=AssertionError("Status lookup must not sign another form."),
        ):
            result = self.client.get(
                "/billing/raiffeisen/orders/" + order_id, headers=self.headers
            )
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json()["checkout_open"])

    def test_notify_has_no_browser_auth_requirement_and_acknowledges_after_storage(self):
        order = self.order()
        response = self.post_notify(self.notification_fields(order))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response.headers["content-type"])
        self.assertIn("Response.action=approve\n", response.text)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)
        self.db.refresh(order)
        self.assertEqual(order.status, "authorized")
        self.db.refresh(self.users[0])
        self.assertFalse(self.users[0].is_pro)

    def test_notify_replays_have_identical_responses(self):
        order = self.order()
        fields = self.notification_fields(order)
        first, second = self.post_notify(fields), self.post_notify(fields)
        self.assertEqual(first.text, second.text)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 1)

    def test_invalid_signature_cannot_modify_an_order(self):
        order = self.order()
        fields = self.notification_fields(order)
        fields["TotalAmount"] = "101"
        self.assertEqual(self.post_notify(fields).status_code, 400)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)
        self.db.refresh(order)
        self.assertEqual(order.status, "created")

    def test_verified_mismatch_and_unknown_orders_receive_reverse(self):
        order = self.order()
        for overrides in ({"TotalAmount": "101"}, {"OrderID": "f" * 20}):
            with self.subTest(overrides=overrides):
                response = self.post_notify(self.notification_fields(order, **overrides))
                self.assertEqual(response.status_code, 200)
                self.assertIn("Response.action=reverse\n", response.text)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)

    def test_duplicate_form_fields_and_excessive_field_count_are_rejected(self):
        order = self.order()
        fields = list(self.notification_fields(order).items())
        self.assertEqual(self.post_notify(fields + [("TotalAmount", "100")]).status_code, 400)
        self.assertEqual(self.post_notify(fields + [("Extension", "x")] * 128).status_code, 400)

    def test_content_type_and_body_size_are_bounded(self):
        self.assertEqual(
            self.client.post("/billing/raiffeisen/notify", json={}).status_code, 415
        )
        self.assertEqual(
            self.client.post(
                "/billing/raiffeisen/notify", content=b"x" * 8193,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ).status_code, 413
        )

    def test_unknown_notify_extensions_are_ignored(self):
        order = self.order()
        fields = self.notification_fields(order)
        fields["NewGatewayField"] = "future extension"
        self.assertEqual(self.post_notify(fields).status_code, 200)

    def test_disabled_test_billing_is_not_available(self):
        self.app.dependency_overrides.pop(get_raiffeisen_runtime)
        get_raiffeisen_runtime.cache_clear()
        try:
            with patch.dict(os.environ, {"RAIFFEISEN_TEST_ENABLED": "false"}, clear=True):
                self.assertEqual(self.create_api_order().status_code, 404)
                self.assertEqual(self.post_notify({}).status_code, 404)
        finally:
            get_raiffeisen_runtime.cache_clear()

    def test_database_failure_does_not_acknowledge_a_notification(self):
        order = self.order()
        with patch(
            "raiffeisen_api.process_notification",
            side_effect=OperationalError("offline", None, Exception()),
        ):
            response = self.post_notify(self.notification_fields(order))
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Response.action=approve", response.text)
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)


class ConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        cls.gateway_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="tmp-raiffeisen-config-")
        root = FilePath(self.directory.name)
        private_path, certificate_path = root / "fixture.pem", root / "fixture.cert"
        private_path.write_bytes(private_pem(self.private_key))
        certificate_path.write_bytes(certificate_pem(self.gateway_key))
        self.settings = {
            "RAIFFEISEN_TEST_ENABLED": "true",
            "RAIFFEISEN_ENV": "test",
            "RAIFFEISEN_MERCHANT_ID": MERCHANT,
            "RAIFFEISEN_TERMINAL_ID": TERMINAL,
            "RAIFFEISEN_PRIVATE_KEY_PATH": str(private_path),
            "RAIFFEISEN_GATEWAY_CERT_PATH": str(certificate_path),
            "RAIFFEISEN_TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        }

    def tearDown(self):
        self.directory.cleanup()
        get_raiffeisen_runtime.cache_clear()

    def test_disabled_default_does_not_require_private_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(load_raiffeisen_runtime())

    def test_explicit_test_configuration_loads_without_disclosing_secrets(self):
        with patch.dict(os.environ, self.settings, clear=True):
            runtime = load_raiffeisen_runtime()
        self.assertEqual(runtime.test_amount_minor, 100)
        self.assertEqual(runtime.environment, "test")
        self.assertNotIn("PRIVATE KEY", repr(runtime))
        self.assertNotIn(self.settings["RAIFFEISEN_TOKEN_ENCRYPTION_KEY"], repr(runtime))

    def test_production_cannot_be_enabled_by_test_settings(self):
        with patch.dict(os.environ, dict(self.settings, RAIFFEISEN_ENV="production"), clear=True):
            with self.assertRaises(RaiffeisenConfigurationError):
                load_raiffeisen_runtime()

    def test_missing_required_private_settings_are_rejected(self):
        for name in (
            "RAIFFEISEN_MERCHANT_ID", "RAIFFEISEN_TERMINAL_ID",
            "RAIFFEISEN_PRIVATE_KEY_PATH", "RAIFFEISEN_GATEWAY_CERT_PATH",
            "RAIFFEISEN_TOKEN_ENCRYPTION_KEY",
        ):
            with self.subTest(name=name):
                settings = dict(self.settings)
                del settings[name]
                with patch.dict(os.environ, settings, clear=True):
                    with self.assertRaises(RaiffeisenConfigurationError):
                        load_raiffeisen_runtime()

    def test_invalid_flags_prices_keys_and_algorithms_fail_closed(self):
        for name, value in (
            ("RAIFFEISEN_TEST_ENABLED", "maybe"),
            ("RAIFFEISEN_TEST_AMOUNT_MINOR", "0"),
            ("RAIFFEISEN_TEST_AMOUNT_MINOR", "1000000000000"),
            ("RAIFFEISEN_TEST_AMOUNT_MINOR", "1.00"),
            ("RAIFFEISEN_TOKEN_ENCRYPTION_KEY", "private-invalid-value"),
            ("RAIFFEISEN_CHECKOUT_ALGORITHM", "none"),
            ("RAIFFEISEN_NOTIFY_ALGORITHM", "md5"),
            ("RAIFFEISEN_PRIVATE_KEY_PATH", "missing-fixture.pem"),
        ):
            with self.subTest(name=name):
                with patch.dict(os.environ, dict(self.settings, **{name: value}), clear=True):
                    with self.assertRaises(RaiffeisenConfigurationError):
                        load_raiffeisen_runtime()

    def test_api_configuration_error_response_contains_no_private_values(self):
        settings = dict(self.settings, RAIFFEISEN_TOKEN_ENCRYPTION_KEY="secret-invalid-value")
        with patch.dict(os.environ, settings, clear=True):
            with self.assertRaises(HTTPException) as context:
                get_raiffeisen_runtime()
        self.assertEqual(context.exception.status_code, 503)
        self.assertNotIn("secret-invalid-value", str(context.exception.detail))


class ApplicationWiringTests(unittest.TestCase):
    def test_main_registers_admin_routes_and_notification_rate_limit(self):
        source = (BACKEND_DIRECTORY / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "create_raiffeisen_router"
        ]
        self.assertEqual(len(calls), 1)
        names = {keyword.arg: keyword.value.id for keyword in calls[0].keywords}
        self.assertEqual(names["admin_dependency"], "get_current_admin")
        self.assertEqual(names["database_dependency"], "get_db")
        self.assertIn('"/billing/raiffeisen/notify"', source)
        self.assertIn('"/billing/raiffeisen/orders"', source)


if __name__ == "__main__":
    unittest.main()
