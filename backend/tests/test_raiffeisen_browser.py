"""Browser checkout boundaries, neutral returns, CSP and frontend data contracts."""

from __future__ import annotations

import ast
import base64
from datetime import datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

import test_raiffeisen_billing as billing_fixture
from raiffeisen_api import create_raiffeisen_router, get_raiffeisen_runtime
from raiffeisen_models import RaiffeisenNotifyEvent, RaiffeisenOrder
from models import User
from raiffeisen_web import (
    checkout_browser_url, checkout_page, frontend_return_url,
    is_raiffeisen_browser_path, validated_browser_base,
)


ROOT = Path(__file__).resolve().parents[2]


class ParsedPage(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.forms = []
        self.inputs = {}
        self.links = []
        self.images = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self.forms.append(values)
        elif tag == "input":
            self.inputs[values["name"]] = values
        elif tag == "a":
            self.links.append(values.get("href"))
        elif tag == "img":
            self.images.append(values.get("src"))


class BrowserCheckoutTests(billing_fixture.BillingFixture):
    create_api_order = billing_fixture.BillingAPITests.create_api_order
    post_notify = billing_fixture.BillingAPITests.post_notify

    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        def database_dependency():
            with self.sessions() as db:
                yield db
        def admin_dependency(request: Request, db=Depends(database_dependency)):
            if request.headers.get("authorization") != "Bearer administrator":
                raise HTTPException(401, "Authentication required.")
            return db.get(User, self.users[0].id)
        self.app.include_router(create_raiffeisen_router(
            database_dependency=database_dependency, admin_dependency=admin_dependency,
        ))
        self.app.dependency_overrides[get_raiffeisen_runtime] = lambda: self.runtime
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer administrator"}

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def url(self, payload):
        parsed = urlsplit(payload["checkout_url"])
        return parsed.path + "?" + parsed.query

    def test_browser_form_contains_the_exact_server_signed_fields(self):
        payload = self.create_api_order().json()
        response = self.client.get(self.url(payload))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        page = ParsedPage(response.text)
        self.assertEqual(page.forms[0]["method"], "post")
        self.assertEqual(page.forms[0]["action"], "https://ecg.test.upc.ua/rbrs/pay")
        self.assertEqual({name: field["value"] for name, field in page.inputs.items()}, payload["form_fields"])
        self.assertTrue(all(field["type"] == "hidden" for field in page.inputs.values()))
        self.assertIn("RSD 1.00", response.text)
        self.assertNotIn("PRIVATE KEY", response.text)
        self.assertIn("preauthorization", response.text)
        self.assertEqual(len(page.images), 3)

    def test_status_lookup_has_no_browser_capability_or_signed_form(self):
        payload = self.create_api_order().json()
        result = self.client.get(
            "/billing/raiffeisen/orders/" + payload["order_id"], headers=self.headers
        ).json()
        self.assertIsNone(result["checkout_url"])
        self.assertIsNone(result["form_fields"])
        self.assertNotIn(payload["form_fields"]["SD"], str(result))

    def test_missing_wrong_duplicated_and_malformed_capabilities_cannot_sign(self):
        payload = self.create_api_order().json()
        path = "/billing/raiffeisen/checkout/" + payload["order_id"]
        token = parse_qs(urlsplit(payload["checkout_url"]).query)["token"][0]
        with patch.object(self.runtime.protocol, "create_checkout_fields", side_effect=AssertionError):
            for query in ("", "?token=wrong", "?token=" + "z" * 32, f"?token={token}&token={token}", "?token=%FF"):
                with self.subTest(query=query):
                    response = self.client.get(path + query)
                    self.assertEqual(response.status_code, 404)
                    self.assertNotIn(payload["order_id"], response.text)
                    self.assertNotIn(token, response.text)

    def test_checkout_capability_is_bound_to_one_order(self):
        first = self.create_api_order().json()
        second = self.create_api_order("api-checkout-key-0002").json()
        first_token = urlsplit(first["checkout_url"]).query
        response = self.client.get("/billing/raiffeisen/checkout/" + second["order_id"] + "?" + first_token)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.count(RaiffeisenOrder), 2)

    def test_idempotent_creation_returns_the_original_browser_url(self):
        first = self.create_api_order().json()
        self.assertEqual(self.create_api_order().json()["checkout_url"], first["checkout_url"])
        self.assertEqual(self.count(RaiffeisenOrder), 1)

    def test_expired_checkout_cannot_submit_another_form(self):
        payload = self.create_api_order().json()
        order = self.db.get(RaiffeisenOrder, payload["order_id"])
        order.checkout_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.db.commit()
        response = self.client.get(self.url(payload))
        self.assertEqual(response.status_code, 410)
        self.assertFalse(ParsedPage(response.text).forms)
        self.assertIn("expired", response.text)

    def test_authorized_and_declined_orders_cannot_be_resubmitted(self):
        for index, code in enumerate(("000", "101")):
            payload = self.create_api_order(f"api-browser-key-{index:04d}").json()
            order = self.db.get(RaiffeisenOrder, payload["order_id"])
            self.post_notify(self.notification_fields(order, TranCode=code, XID=f"browser-xid-{index}"))
            response = self.client.get(self.url(payload))
            self.assertEqual(response.status_code, 200)
            self.assertFalse(ParsedPage(response.text).forms)
            self.assertIn("already been processed", response.text)

    def test_success_failure_and_forged_fields_never_change_order_or_entitlements(self):
        order = self.order()
        for path in ("success", "failure"):
            for method in ("get", "post"):
                fields = {"OrderID": order.id, "TranCode": "000", "Status": "captured", "is_pro": "true"}
                if method == "get":
                    response = self.client.get("/billing/raiffeisen/" + path, params=fields)
                else:
                    response = self.client.post("/billing/raiffeisen/" + path, data=fields)
                self.assertEqual(response.status_code, 200)
                self.assertIn("does not confirm a payment", response.text)
                self.assertIn("order=" + order.id, response.text)
                self.assertFalse(ParsedPage(response.text).forms)
        self.db.refresh(order)
        self.db.refresh(self.users[0])
        self.assertEqual(order.status, "created")
        self.assertIsNone(order.captured_at)
        self.assertFalse(self.users[0].is_pro)
        self.assertEqual(self.users[0].plan, "free")
        self.assertEqual(self.count(RaiffeisenNotifyEvent), 0)

    def test_browser_return_without_an_order_is_neutral(self):
        for suffix in ("", "?OrderID=wrong", "?OrderID=%3Cscript%3E", "?OrderID=" + "a" * 20 + "&OrderID=" + "b" * 20):
            response = self.client.get("/billing/raiffeisen/success" + suffix)
            self.assertEqual(response.status_code, 200)
            target = next(url for url in ParsedPage(response.text).links if url and "/bank_test" in url)
            self.assertEqual(parse_qs(urlsplit(target).query), {"view": ["app"]})
            self.assertNotIn("<script>", response.text)

    def test_return_order_hint_is_not_accepted_twice_across_query_and_body(self):
        order_id = "a" * 20
        response = self.client.post(
            "/billing/raiffeisen/success?OrderID=" + order_id,
            data={"OrderID": order_id},
        )
        target = next(url for url in ParsedPage(response.text).links if url and "/bank_test" in url)
        self.assertNotIn("order=", target)

    def test_return_payloads_are_bounded_and_not_reflected(self):
        path = "/billing/raiffeisen/success"
        self.assertEqual(self.client.post(path, json={}).status_code, 415)
        self.assertEqual(self.client.post(
            path, content=b"x" * 8193,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ).status_code, 413)
        self.assertEqual(self.client.get(path + "?unknown=" + "x" * 8193).status_code, 413)
        response = self.client.get(path + "?return_url=https://untrusted.example/&message=private-text")
        self.assertNotIn("untrusted.example", response.text)
        self.assertNotIn("private-text", response.text)

    def test_disabled_billing_exposes_no_browser_forms(self):
        def disabled():
            from fastapi import HTTPException
            raise HTTPException(404, "Not found.")
        self.app.dependency_overrides[get_raiffeisen_runtime] = disabled
        for path in ("/success", "/failure", "/checkout/" + "a" * 20 + "?token=" + "b" * 32):
            self.assertEqual(self.client.get("/billing/raiffeisen" + path).status_code, 404)

    def test_original_bank_assets_are_pinned_and_unknown_paths_are_rejected(self):
        expected = {
            "cards.png": "7a96a6afaccc135b85bcdc5785ecb29d10e23e6a8c4e6f0fd3f5d026635cf908",
            "visa-secure.png": "e12686edfff435729914767a16b1c2e99f5ff2ba48d235c7a4272db9a1525a37",
            "mastercard-idcheck.png": "326f1a774d10ddc81105c8325a91b4c0d13b13fbf752f9da81a8792347751243",
        }
        for name, digest in expected.items():
            response = self.client.get("/billing/raiffeisen/assets/" + name)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(hashlib.sha256(response.content).hexdigest(), digest)
            self.assertEqual(response.headers["content-type"], "image/png")
        for name in ("unknown.png", "main.py", "%2e%2e%2fmain.py"):
            self.assertEqual(self.client.get("/billing/raiffeisen/assets/" + name).status_code, 404)


class BrowserConfigurationTests(billing_fixture.BillingFixture):
    def test_invalid_configured_origins_fail_before_an_order_is_created(self):
        def database_dependency():
            with self.sessions() as db:
                yield db
        def admin_dependency():
            return self.users[0]
        for bad in ("https://api.example/path", "javascript:alert(1)", "http://public.example", "https://user:pass@example.test"):
            for target in ("public_api_url_provider", "frontend_url_provider"):
                app = FastAPI()
                app.include_router(create_raiffeisen_router(
                    database_dependency=database_dependency, admin_dependency=admin_dependency,
                    **{target: lambda: bad},
                ))
                app.dependency_overrides[get_raiffeisen_runtime] = lambda: self.runtime
                with TestClient(app) as client:
                    response = client.post("/billing/raiffeisen/orders", json={"idempotency_key": "browser-config-key-0001"})
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(bad, response.text)
        self.assertEqual(self.count(RaiffeisenOrder), 0)


class BrowserHTMLTests(unittest.TestCase):
    def test_inline_style_hash_matches_content_and_only_test_gateway_may_receive_the_form(self):
        response = checkout_page(fields={"SD": '<img src="x">', "Signature": '"&<'}, order_id="a" * 20, amount_minor=123, app_url="https://talentmatchcv.com/bank_test")
        html = response.body.decode()
        style = html.split("<style>", 1)[1].split("</style>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        csp = response.headers["content-security-policy"]
        self.assertIn("style-src 'sha256-" + digest + "'", csp)
        self.assertIn("form-action https://ecg.test.upc.ua;", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("<img src=\"x\">", html)
        self.assertEqual(ParsedPage(html).inputs["SD"]["value"], '<img src="x">')
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("noindex", response.headers["x-robots-tag"])

    def test_browser_url_builders_allow_only_configured_origins(self):
        for base in ("https://api.example.test", "http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"):
            url = checkout_browser_url(base, "a" * 20, "b" * 32)
            self.assertTrue(url.startswith(base + "/billing/raiffeisen/checkout/"))
        for base in ("", "ftp://example.test", "https://example.test/path", "https://example.test?x=y", "https://example.test#x", "https://example.test\\@other.test", "https://user@example.test", "http://example.test", "https://example.test:bad", "https://example.test:0", "https://example.test\n"):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    validated_browser_base(base)
        self.assertEqual(frontend_return_url("https://talentmatchcv.com", "<script>"), "https://talentmatchcv.com/bank_test?view=app")

    def test_actual_application_middleware_preserves_checkout_csp_and_keeps_api_default(self):
        tree = ast.parse((ROOT / "backend" / "main.py").read_text(encoding="utf-8"))
        middleware = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SecurityHeadersMiddleware")
        namespace = {
            "BaseHTTPMiddleware": BaseHTTPMiddleware,
            "Request": __import__("fastapi").Request,
            "is_raiffeisen_browser_path": is_raiffeisen_browser_path,
            "get_docs_content_security_policy": lambda: "docs-default",
            "get_api_content_security_policy": lambda: "default-src 'none'; form-action 'none'",
            "should_enable_hsts": lambda: False,
        }
        exec(compile(ast.Module(body=[middleware], type_ignores=[]), "main-middleware", "exec"), namespace)
        app = FastAPI()
        app.add_middleware(namespace["SecurityHeadersMiddleware"])
        def page():
            return checkout_page(fields={}, order_id="a" * 20, amount_minor=100, app_url="https://talentmatchcv.com/bank_test")
        app.get("/billing/raiffeisen/checkout/test")(page)
        app.get("/ordinary-api")(page)
        with TestClient(app) as client:
            browser = client.get("/billing/raiffeisen/checkout/test")
            ordinary = client.get("/ordinary-api")
        self.assertIn("form-action https://ecg.test.upc.ua", browser.headers["content-security-policy"])
        self.assertEqual(browser.headers["referrer-policy"], "no-referrer")
        self.assertEqual(ordinary.headers["content-security-policy"], "default-src 'none'; form-action 'none'")
        router_call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "create_raiffeisen_router")
        providers = {keyword.arg: keyword.value.id for keyword in router_call.keywords}
        self.assertEqual(providers["public_api_url_provider"], "get_public_api_url")
        self.assertEqual(providers["frontend_url_provider"], "get_frontend_url")


if __name__ == "__main__":
    unittest.main()
