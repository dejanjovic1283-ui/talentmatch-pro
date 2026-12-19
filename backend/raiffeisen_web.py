"""HTML for the bank-hosted test checkout bridge and neutral browser returns."""

from __future__ import annotations

import base64
import hashlib
import re
from decimal import Decimal
from html import escape
from urllib.parse import urlencode, urlsplit

from fastapi.responses import HTMLResponse

from raiffeisen_gateway import TEST_GATEWAY_URL


BROWSER_RETURN_PATHS = frozenset({
    "/billing/raiffeisen/success",
    "/billing/raiffeisen/failure",
})
BANK_ASSET_NAMES = frozenset({"cards.png", "visa-secure.png", "mastercard-idcheck.png"})
ASSET_PREFIX = "/billing/raiffeisen/assets"

_CSS = """
:root{font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
color:#152039;background:#eef3fa;font-synthesis:none}
*{box-sizing:border-box}body{margin:0;padding:36px 18px;min-height:100vh;
background:radial-gradient(ellipse at top,#dceafa,transparent 65%),#eef3fa}
main{max-width:560px;margin:0 auto;padding:32px;background:white;border:1px solid #dae2ed;
border-radius:22px;box-shadow:0 18px 60px #18345412}
.brand{font-size:14px;font-weight:700;color:#36619a;letter-spacing:.04em}
.tag{display:inline-block;margin:20px 0 8px;padding:6px 10px;border-radius:6px;
background:#fff2cf;color:#705115;font-size:12px;font-weight:700}
h1{font-size:30px;line-height:1.15;margin:12px 0 16px}
p{line-height:1.65;color:#536078}.amount{font-size:38px;font-weight:750;color:#142540;
margin:24px 0 4px}.order{font-size:12px;overflow-wrap:anywhere;color:#6a7891}
button,.button{display:block;width:100%;border:0;border-radius:10px;padding:15px 20px;
background:#1766d7;color:white;font:inherit;font-weight:700;text-align:center;text-decoration:none;
cursor:pointer;margin:24px 0 16px}
a{color:#1b5cb6}a:focus-visible,button:focus-visible{outline:3px solid #6eb5fb;outline-offset:4px}
.note{font-size:13px}.brands{border-top:1px solid #e6eaf0;margin-top:28px;padding-top:22px}
.cards{display:block;width:332px;max-width:100%;height:auto;margin:0 auto}
.secure{display:flex;align-items:center;justify-content:center;gap:26px;margin-top:20px}
.visa{width:80px;height:auto}.mastercard{width:145px;max-width:45%;height:auto}
.footer{text-align:center;font-size:12px;color:#738096;margin-top:22px}
@media(max-width:400px){main{padding:24px 20px}h1{font-size:26px}.amount{font-size:32px}}
""".strip()
_STYLE_HASH = base64.b64encode(hashlib.sha256(_CSS.encode("utf-8")).digest()).decode("ascii")


def is_raiffeisen_browser_path(path: str) -> bool:
    return path.startswith("/billing/raiffeisen/checkout/") or path in BROWSER_RETURN_PATHS


def validated_browser_base(value: str) -> str:
    """Accept a configured origin, never a destination from browser parameters."""
    if (
        not isinstance(value, str) or len(value) > 2048
        or value != value.strip()
        or any(ord(character) < 33 or ord(character) == 127 for character in value)
        or "\\" in value
    ):
        raise ValueError("Invalid browser origin.")
    parsed = urlsplit(value)
    try:
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("Invalid browser origin.") from None
    if (
        parsed.scheme not in {"http", "https"} or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
        or "%" in parsed.netloc
    ):
        raise ValueError("Invalid browser origin.")
    if parsed.scheme == "http" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Public browser origins must use HTTPS.")
    return value.rstrip("/")


def checkout_browser_url(base: str, order_id: str, token: str) -> str:
    if re.fullmatch(r"[a-f0-9]{20}", order_id) is None:
        raise ValueError("Invalid order identifier.")
    if re.fullmatch(r"[A-Za-z0-9_-]{32}", token) is None:
        raise ValueError("Invalid checkout token.")
    return (
        validated_browser_base(base) + "/billing/raiffeisen/checkout/" + order_id
        + "?" + urlencode({"token": token})
    )


def frontend_return_url(base: str, order_id: str | None = None) -> str:
    parameters = {"view": "app"}
    if order_id is not None and re.fullmatch(r"[a-f0-9]{20}", order_id):
        parameters["order"] = order_id
    return validated_browser_base(base) + "/bank_test?" + urlencode(parameters)


def _headers(*, with_bank_form: bool) -> dict[str, str]:
    form_action = "https://ecg.test.upc.ua" if with_bank_form else "'none'"
    return {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": (
            "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            f"form-action {form_action}; img-src 'self'; "
            f"style-src 'sha256-{_STYLE_HASH}'"
        ),
    }


def _page(
    *, title: str, body: str, app_url: str, with_bank_form: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{escape(title)} | TalentMatch Pro</title><style>{_CSS}</style>"
        "</head><body><main><div class=\"brand\">TalentMatch Pro · SOFISTRA</div>"
        "<div class=\"tag\">RAIFFEISEN TEST ENVIRONMENT</div>"
        f"<h1>{escape(title)}</h1>{body}"
        f"<p><a href=\"{escape(app_url, quote=True)}\">Return to Bank Test</a></p>"
        "<div class=\"brands\"><a href=\"https://www.raiffeisenbank.rs/\" "
        "rel=\"noopener noreferrer\">"
        f"<img class=\"cards\" src=\"{ASSET_PREFIX}/cards.png\" "
        "alt=\"Raiffeisen bank, Visa, Mastercard and DinaCard\" width=\"332\" height=\"42\"></a>"
        "<div class=\"secure\">"
        "<a href=\"https://rs.visa.com/run-your-business/small-business-tools/payment-technology/visa-secure.html\" "
        f"rel=\"noopener noreferrer\"><img class=\"visa\" src=\"{ASSET_PREFIX}/visa-secure.png\" "
        "alt=\"Visa Secure\" width=\"80\" height=\"80\"></a>"
        "<a href=\"https://www.mastercard.rs/sr-rs/korisnici/podrska/sigurnost-i-zastita/identity-check.html\" "
        f"rel=\"noopener noreferrer\"><img class=\"mastercard\" src=\"{ASSET_PREFIX}/mastercard-idcheck.png\" "
        "alt=\"Mastercard Identity Check\" width=\"145\" height=\"41\"></a>"
        "</div></div><div class=\"footer\">Payment card details are entered on the bank gateway.</div>"
        "</main></body></html>",
        status_code=status_code,
        headers=_headers(with_bank_form=with_bank_form),
    )


def checkout_page(
    *, fields: dict[str, str], order_id: str, amount_minor: int, app_url: str
) -> HTMLResponse:
    hidden_fields = "".join(
        f'<input type="hidden" name="{escape(name, quote=True)}" value="{escape(value, quote=True)}">'
        for name, value in fields.items()
    )
    amount = format(Decimal(amount_minor) / Decimal(100), ".2f")
    return _page(
        title="Review your test payment",
        body=(
            "<p>Continue to the secure gateway using the test card details supplied by the bank.</p>"
            f'<div class="amount">RSD {amount}</div>'
            f'<div class="order">Order {escape(order_id)}</div>'
            f'<form method="post" action="{TEST_GATEWAY_URL}" accept-charset="utf-8">'
            f'{hidden_fields}<button type="submit">Continue to bank test checkout</button></form>'
            '<p class="note">This request uses preauthorization. Card authorization and '
            "final capture are separate steps.</p>"
        ),
        app_url=app_url,
        with_bank_form=True,
    )


def result_page(*, title: str, message: str, app_url: str, status_code: int = 200) -> HTMLResponse:
    return _page(
        title=title, body=f"<p>{escape(message)}</p>",
        app_url=app_url, status_code=status_code,
    )
