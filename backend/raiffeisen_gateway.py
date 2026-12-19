"""UPC/Raiffeisen payment-page signatures and verified NOTIFY messages.

This module implements the wire format, not payment persistence or entitlements.
It makes no network requests. A valid authorization, especially with Delay=1,
does not establish that a payment has been captured.

The supplied bank PHP examples omit the OpenSSL algorithm argument, whose
documented default is SHA-1. Both directions therefore default to that profile.
A different profile must be selected explicitly; verification never falls back
to a different algorithm.

References:
    Bank: Shop_Gateway_Interface_Token_eng.pdf, sections 3, 4, 7 and 12.
    https://www.php.net/manual/en/function.openssl-sign.php
    https://www.php.net/manual/en/function.openssl-verify.php
    https://docsecom.atlassian.net/wiki/spaces/DOCEN/pages/49972029
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


TEST_GATEWAY_URL: Final[str] = "https://ecg.test.upc.ua/rbrs/pay"
RSD_CURRENCY: Final[str] = "941"
MAX_AMOUNT_MINOR: Final[int] = 999_999_999_999

_HASHES: Final[dict[str, type[hashes.HashAlgorithm]]] = {
    "sha1": hashes.SHA1,
    "sha256": hashes.SHA256,
    "sha512": hashes.SHA512,
}
_NOTIFY_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "MerchantID", "TerminalID", "OrderID", "Delay", "PurchaseTime",
        "TotalAmount", "AltTotalAmount", "Currency", "AltCurrency", "XID",
        "SD", "TranCode", "ApprovalCode", "Signature", "UPCToken", "UPCTokenExp",
    }
)


class RaiffeisenProtocolError(ValueError):
    """The message or locally configured protocol material is invalid."""


def _text(
    value: object, name: str, maximum: int, *, allow_empty: bool = False
) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or (not value and not allow_empty)
        or not value.isascii()
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
        or ";" in value
    ):
        raise RaiffeisenProtocolError(f"Invalid {name}.")
    return value


def _match(value: object, name: str, pattern: str, maximum: int) -> str:
    result = _text(value, name, maximum)
    if re.fullmatch(pattern, result, flags=re.ASCII) is None:
        raise RaiffeisenProtocolError(f"Invalid {name}.")
    return result


def _purchase_time(value: object) -> str:
    result = _match(value, "PurchaseTime", r"[0-9]{12}", 12)
    try:
        datetime.strptime(result, "%y%m%d%H%M%S")
    except ValueError:
        raise RaiffeisenProtocolError("Invalid PurchaseTime.") from None
    return result


def _amount(value: object, name: str) -> str:
    if type(value) is not int or not 1 <= value <= MAX_AMOUNT_MINOR:
        raise RaiffeisenProtocolError(f"Invalid {name}; use positive integer minor units.")
    return str(value)


def _algorithm(name: str) -> hashes.HashAlgorithm:
    try:
        algorithm_class = _HASHES[name]
    except (KeyError, TypeError):
        raise RaiffeisenProtocolError("Unsupported signature algorithm.") from None
    return algorithm_class()


def _alternative_fields(
    currency: str, amount: str
) -> tuple[str, str]:
    if not currency and not amount:
        return "", ""
    _match(currency, "AltCurrency", r"[0-9]{3}", 3)
    _match(amount, "AltTotalAmount", r"[0-9]{1,12}", 12)
    if int(amount) == 0:
        raise RaiffeisenProtocolError("AltTotalAmount must be positive.")
    return currency, amount


def _currency_amount_parts(
    currency: str, amount: str, alt_currency: str, alt_amount: str
) -> tuple[str, str]:
    if alt_currency:
        return f"{currency},{alt_currency}", f"{amount},{alt_amount}"
    return currency, amount


@dataclass(frozen=True, slots=True)
class VerifiedNotification:
    """Signature-verified fields; authorization and capture remain distinct."""

    merchant_id: str
    terminal_id: str
    order_id: str
    purchase_time: str
    total_amount: str
    currency: str
    transaction_id: str
    transaction_code: str
    approval_code: str
    delay: str
    session_data: str = field(repr=False)
    alt_currency: str = ""
    alt_total_amount: str = ""
    token: str = field(default="", repr=False)
    token_expiry: str = field(default="", repr=False)

    @property
    def amount_minor(self) -> int:
        return int(self.total_amount)

    @property
    def is_authorized(self) -> bool:
        return self.transaction_code == "000"

    @property
    def is_preauthorization(self) -> bool:
        return self.delay == "1"

    def response_text(self, *, accept: bool, reason: str = "ok") -> str:
        """Build the bank's text acknowledgment after application processing.

        The caller must match the stored order, amount, currency, session and
        operation, persist its result idempotently, and then choose accept.
        Approval acknowledges processing; it does not grant subscription access.
        """
        if type(accept) is not bool:
            raise RaiffeisenProtocolError("The accept flag must be boolean.")
        reason = _text(reason, "Response.reason", 255, allow_empty=True)
        fields = (
            ("MerchantID", self.merchant_id),
            ("TerminalID", self.terminal_id),
            ("OrderID", self.order_id),
            ("Delay", self.delay),
            ("Currency", self.currency),
            ("TotalAmount", self.total_amount),
            ("XID", self.transaction_id),
            ("PurchaseTime", self.purchase_time),
            ("Response.action", "approve" if accept else "reverse"),
            ("Response.reason", reason),
            ("Response.forwardUrl", ""),
        )
        return "".join(f"{name}={value}\n" for name, value in fields)


class RaiffeisenGatewayProtocol:
    """Sign checkout forms and verify messages with a pinned UPC certificate.

    PEM input is supplied by the application from private configuration.
    Certificates and private keys are never accepted from callback fields.
    No files, environment variables, database rows or access rights are changed.
    """

    def __init__(
        self,
        *,
        merchant_id: str,
        terminal_id: str,
        private_key_pem: bytes,
        gateway_certificate_pem: bytes,
        checkout_algorithm: str = "sha1",
        notify_algorithm: str = "sha1",
    ) -> None:
        self.merchant_id = _match(merchant_id, "MerchantID", r"[0-9]{1,15}", 15)
        self.terminal_id = _match(terminal_id, "TerminalID", r"[A-Za-z0-9]{8}", 8)
        self._checkout_algorithm = _algorithm(checkout_algorithm)
        self._notify_algorithm = _algorithm(notify_algorithm)
        for material in (private_key_pem, gateway_certificate_pem):
            if not isinstance(material, bytes) or not 1 <= len(material) <= 16_384:
                raise RaiffeisenProtocolError("Invalid PEM material.")
        try:
            private_key = serialization.load_pem_private_key(
                private_key_pem, password=None
            )
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise RaiffeisenProtocolError("Cannot load the merchant private key.") from None
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise RaiffeisenProtocolError("The merchant private key must be RSA.")
        if gateway_certificate_pem.count(b"-----BEGIN CERTIFICATE-----") != 1:
            raise RaiffeisenProtocolError("Configure exactly one gateway certificate.")
        try:
            certificate = x509.load_pem_x509_certificate(gateway_certificate_pem)
            gateway_public_key = certificate.public_key()
        except (ValueError, UnsupportedAlgorithm):
            raise RaiffeisenProtocolError("Cannot load the gateway certificate.") from None
        if not isinstance(gateway_public_key, rsa.RSAPublicKey):
            raise RaiffeisenProtocolError("The gateway certificate must contain an RSA key.")
        self._private_key = private_key
        self._gateway_public_key = gateway_public_key

    def create_checkout_fields(
        self,
        *,
        order_id: str,
        purchase_time: str,
        amount_minor: int,
        session_data: str = "",
        delay: str | None = "1",
        alt_currency: str | None = None,
        alt_amount_minor: int | None = None,
    ) -> dict[str, str]:
        """Return a signed RSD payment-page form; default to bank-specified Delay=1.

        purchase_time is an explicit gateway timestamp in yyMMddHHmmss format.
        The application selects its clock/timezone and persists the exact value.
        """
        order_id = _match(order_id, "OrderID", r"[A-Za-z0-9_-]{1,20}", 20)
        purchase_time = _purchase_time(purchase_time)
        amount = _amount(amount_minor, "TotalAmount")
        session_data = _text(session_data, "SD", 99, allow_empty=True)
        if delay not in (None, "1"):
            raise RaiffeisenProtocolError("Delay must be omitted or set to '1'.")
        if (alt_currency is None) != (alt_amount_minor is None):
            raise RaiffeisenProtocolError("Provide both alternative-currency fields.")
        alternative_currency, alternative_amount = "", ""
        if alt_currency is not None:
            alternative_currency = _match(alt_currency, "AltCurrency", r"[0-9]{3}", 3)
            alternative_amount = _amount(alt_amount_minor, "AltTotalAmount")
        currency_part, amount_part = _currency_amount_parts(
            RSD_CURRENCY, amount, alternative_currency, alternative_amount
        )
        order_part = f"{order_id},1" if delay else order_id
        data = (
            f"{self.merchant_id};{self.terminal_id};{purchase_time};"
            f"{order_part};{currency_part};{amount_part};{session_data};"
        ).encode("ascii")
        signature = self._private_key.sign(
            data, padding.PKCS1v15(), self._checkout_algorithm
        )
        fields = {
            "Version": "1",
            "MerchantID": self.merchant_id,
            "TerminalID": self.terminal_id,
            "TotalAmount": amount,
            "Currency": RSD_CURRENCY,
            "locale": "RS",
            "PurchaseTime": purchase_time,
            "OrderID": order_id,
            "SD": session_data,
            "Signature": base64.b64encode(signature).decode("ascii"),
        }
        if delay:
            fields["Delay"] = delay
        if alternative_currency:
            fields["AltCurrency"] = alternative_currency
            fields["AltTotalAmount"] = alternative_amount
        return fields

    def verify_notification(
        self, form: Mapping[str, str] | Iterable[tuple[str, str]]
    ) -> VerifiedNotification:
        """Verify exact signed fields, preserving original numeric formatting.

        Pass FormData.multi_items() from an HTTP handler to retain duplicates.
        Unknown extension fields are ignored as required by the UPC API.
        Token values, when present, must participate in the verified signature.
        """
        fields: dict[str, str] = {}
        pairs = form.items() if isinstance(form, Mapping) else form
        for index, pair in enumerate(pairs):
            if index >= 128:
                raise RaiffeisenProtocolError("Too many notification fields.")
            try:
                name, value = pair
            except (TypeError, ValueError):
                raise RaiffeisenProtocolError("Invalid notification fields.") from None
            if not isinstance(name, str) or name not in _NOTIFY_FIELDS:
                continue
            if name in fields:
                raise RaiffeisenProtocolError(f"Duplicate {name}.")
            fields[name] = _text(
                value, name, 2048 if name == "Signature" else 255,
                allow_empty=name not in {
                    "MerchantID", "TerminalID", "OrderID", "PurchaseTime",
                    "TotalAmount", "Currency", "XID", "TranCode", "Signature",
                },
            )
        for required in (
            "MerchantID", "TerminalID", "OrderID", "PurchaseTime", "TotalAmount",
            "Currency", "XID", "TranCode", "Signature",
        ):
            if required not in fields:
                raise RaiffeisenProtocolError(f"Missing {required}.")
        if (
            fields["MerchantID"] != self.merchant_id
            or fields["TerminalID"] != self.terminal_id
        ):
            raise RaiffeisenProtocolError("Notification merchant or terminal mismatch.")
        order_id = _match(fields["OrderID"], "OrderID", r"[A-Za-z0-9_-]{1,20}", 20)
        purchase_time = _purchase_time(fields["PurchaseTime"])
        amount = _match(fields["TotalAmount"], "TotalAmount", r"[0-9]{1,12}", 12)
        if fields["Currency"] != RSD_CURRENCY:
            raise RaiffeisenProtocolError("Notification currency mismatch.")
        xid = _match(fields["XID"], "XID", r"[A-Za-z0-9_-]{1,28}", 28)
        code = _match(fields["TranCode"], "TranCode", r"[0-9]{3}", 3)
        approval = _text(
            fields.get("ApprovalCode", ""), "ApprovalCode", 6, allow_empty=True
        )
        if "," in approval or (code == "000" and not approval):
            raise RaiffeisenProtocolError("Invalid ApprovalCode.")
        delay = fields.get("Delay", "")
        if delay not in ("", "0", "1"):
            raise RaiffeisenProtocolError("Invalid Delay.")
        session = _text(fields.get("SD", ""), "SD", 99, allow_empty=True)
        alt_currency, alt_amount = _alternative_fields(
            fields.get("AltCurrency", ""), fields.get("AltTotalAmount", "")
        )
        token, token_expiry = fields.get("UPCToken", ""), fields.get("UPCTokenExp", "")
        if token or token_expiry:
            _match(token, "UPCToken", r"[A-Za-z0-9]{1,128}", 128)
            _match(token_expiry, "UPCTokenExp", r"(0[1-9]|1[0-2])[0-9]{4}", 6)
        currency_part, amount_part = _currency_amount_parts(
            RSD_CURRENCY, amount, alt_currency, alt_amount
        )
        order_part = f"{order_id},{delay}" if delay else order_id
        data = (
            f"{self.merchant_id};{self.terminal_id};{purchase_time};{order_part};"
            f"{xid};{currency_part};{amount_part};{session};{code};{approval};"
        )
        if token:
            data += f"{token},{token_expiry};"
        try:
            signature = base64.b64decode(fields["Signature"], validate=True)
        except (binascii.Error, ValueError):
            raise RaiffeisenProtocolError("Invalid notification signature.") from None
        if len(signature) != (self._gateway_public_key.key_size + 7) // 8:
            raise RaiffeisenProtocolError("Invalid notification signature.")
        try:
            self._gateway_public_key.verify(
                signature, data.encode("ascii"), padding.PKCS1v15(),
                self._notify_algorithm,
            )
        except InvalidSignature:
            raise RaiffeisenProtocolError("Invalid notification signature.") from None
        return VerifiedNotification(
            merchant_id=self.merchant_id,
            terminal_id=self.terminal_id,
            order_id=order_id,
            purchase_time=purchase_time,
            total_amount=amount,
            currency=RSD_CURRENCY,
            transaction_id=xid,
            transaction_code=code,
            approval_code=approval,
            delay=delay,
            session_data=session,
            alt_currency=alt_currency,
            alt_total_amount=alt_amount,
            token=token,
            token_expiry=token_expiry,
        )
