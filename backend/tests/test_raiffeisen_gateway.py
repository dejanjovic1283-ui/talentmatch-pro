"""Offline wire-format and signature tests; never contact a payment gateway."""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID


BACKEND_DIRECTORY = Path(__file__).resolve().parents[1]
if str(BACKEND_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIRECTORY))

from raiffeisen_gateway import (  # noqa: E402
    MAX_AMOUNT_MINOR,
    TEST_GATEWAY_URL,
    RaiffeisenGatewayProtocol,
    RaiffeisenProtocolError,
)


# Public sample fields from the supplied bank datafile, not merchant secrets.
MERCHANT_ID = "1752739"
TERMINAL_ID = "E7880539"
SESSION_DATA = "435694bfdb7f15760ba97ed3d41bc018"
CHECKOUT_BYTES = (
    b"1752739;E7880539;170317114219;30,1;941;1190000;"
    b"435694bfdb7f15760ba97ed3d41bc018;"
)
NOTIFY_BYTES = (
    b"1752739;E7880539;170317114219;30,1;17031711-123456;941;1190000;"
    b"435694bfdb7f15760ba97ed3d41bc018;000;123456;"
)
HASH_TYPES = {"sha1": hashes.SHA1, "sha256": hashes.SHA256, "sha512": hashes.SHA512}
OPENSSL_EXECUTABLE = shutil.which("openssl")
if OPENSSL_EXECUTABLE is None:
    git_openssl = (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Git" / "usr" / "bin" / "openssl.exe"
    )
    if git_openssl.is_file():
        OPENSSL_EXECUTABLE = str(git_openssl)


def private_pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def certificate_pem(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> bytes:
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Offline test fixture")])
    now = datetime.now(timezone.utc)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


class RaiffeisenGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Match the key format in the supplied test integration instructions.
        cls.merchant_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        cls.gateway_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        cls.merchant_pem = private_pem(cls.merchant_key)
        cls.gateway_certificate = certificate_pem(cls.gateway_key)

    def setUp(self) -> None:
        self.protocol = self.make_protocol()

    def make_protocol(self, **overrides: object) -> RaiffeisenGatewayProtocol:
        settings = {
            "merchant_id": MERCHANT_ID,
            "terminal_id": TERMINAL_ID,
            "private_key_pem": self.merchant_pem,
            "gateway_certificate_pem": self.gateway_certificate,
        }
        settings.update(overrides)
        return RaiffeisenGatewayProtocol(**settings)

    def checkout(self, **overrides: object) -> dict[str, str]:
        arguments = {
            "order_id": "30",
            "purchase_time": "170317114219",
            "amount_minor": 1190000,
            "session_data": SESSION_DATA,
        }
        arguments.update(overrides)
        return self.protocol.create_checkout_fields(**arguments)

    def notification(
        self,
        *,
        signed_data: bytes = NOTIFY_BYTES,
        overrides: dict[str, str] | None = None,
        signer: rsa.RSAPrivateKey | None = None,
        algorithm: str = "sha1",
    ) -> dict[str, str]:
        fields = {
            "MerchantID": MERCHANT_ID,
            "TerminalID": TERMINAL_ID,
            "PurchaseTime": "170317114219",
            "OrderID": "30",
            "Delay": "1",
            "XID": "17031711-123456",
            "Currency": "941",
            "TotalAmount": "1190000",
            "SD": SESSION_DATA,
            "TranCode": "000",
            "ApprovalCode": "123456",
        }
        if overrides:
            fields.update(overrides)
        fields["Signature"] = base64.b64encode(
            (signer or self.gateway_key).sign(
                signed_data, padding.PKCS1v15(), HASH_TYPES[algorithm]()
            )
        ).decode("ascii")
        return fields

    def assert_checkout_signature(
        self, fields: dict[str, str], expected: bytes, algorithm: str = "sha1"
    ) -> None:
        self.merchant_key.public_key().verify(
            base64.b64decode(fields["Signature"], validate=True),
            expected,
            padding.PKCS1v15(),
            HASH_TYPES[algorithm](),
        )

    def test_checkout_matches_the_bank_datafile_bytes(self) -> None:
        fields = self.checkout()
        self.assert_checkout_signature(fields, CHECKOUT_BYTES)
        self.assertEqual(fields["Currency"], "941")
        self.assertEqual(fields["locale"], "RS")
        self.assertEqual(fields["Version"], "1")
        self.assertEqual(fields["Delay"], "1")
        self.assertEqual(fields["TotalAmount"], "1190000")
        self.assertEqual(TEST_GATEWAY_URL, "https://ecg.test.upc.ua/rbrs/pay")

    def test_empty_session_keeps_the_trailing_empty_field(self) -> None:
        fields = self.checkout(session_data="")
        self.assert_checkout_signature(
            fields, b"1752739;E7880539;170317114219;30,1;941;1190000;;"
        )

    def test_omitted_delay_has_no_comma_in_the_signature(self) -> None:
        fields = self.checkout(delay=None, session_data="")
        self.assertNotIn("Delay", fields)
        self.assert_checkout_signature(
            fields, b"1752739;E7880539;170317114219;30;941;1190000;;"
        )

    def test_alternative_currency_uses_both_comma_groups(self) -> None:
        fields = self.checkout(alt_currency="978", alt_amount_minor=10000)
        self.assertEqual(fields["AltCurrency"], "978")
        self.assertEqual(fields["AltTotalAmount"], "10000")
        self.assert_checkout_signature(
            fields,
            b"1752739;E7880539;170317114219;30,1;941,978;1190000,10000;"
            b"435694bfdb7f15760ba97ed3d41bc018;",
        )

    def test_explicit_algorithm_profiles_do_not_change_the_payload(self) -> None:
        for algorithm in ("sha256", "sha512"):
            with self.subTest(algorithm=algorithm):
                protocol = self.make_protocol(checkout_algorithm=algorithm)
                fields = protocol.create_checkout_fields(
                    order_id="30", purchase_time="170317114219",
                    amount_minor=1190000, session_data=SESSION_DATA,
                )
                self.assert_checkout_signature(fields, CHECKOUT_BYTES, algorithm)

    def test_amounts_must_be_integer_minor_units(self) -> None:
        for value in (0, -1, True, False, 1.0, "100", None, MAX_AMOUNT_MINOR + 1):
            with self.subTest(value=value):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(amount_minor=value)
        self.assertEqual(self.checkout(amount_minor=1)["TotalAmount"], "1")
        self.assertEqual(
            self.checkout(amount_minor=MAX_AMOUNT_MINOR)["TotalAmount"],
            str(MAX_AMOUNT_MINOR),
        )

    def test_bad_order_identifiers_are_rejected(self) -> None:
        for value in ("", "x" * 21, "30,1", "30;941", "30\n", "porudžbina", 30):
            with self.subTest(value=value):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(order_id=value)

    def test_invalid_calendar_and_timestamp_formats_are_rejected(self) -> None:
        for value in ("", "20261219120000", "261319120000", "260230120000", "261219250000"):
            with self.subTest(value=value):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(purchase_time=value)

    def test_unsigned_order_delimiters_cannot_enter_session_data(self) -> None:
        for value in ("a;b", "a\r\nb", "a\x00b", "a\x7fb", "x" * 100, "č"):
            with self.subTest(value=repr(value)):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(session_data=value)

    def test_unsupported_delay_values_are_rejected(self) -> None:
        for value in ("0", 1, True, "", "1,1"):
            with self.subTest(value=value):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(delay=value)

    def test_alternative_currency_requires_a_complete_pair(self) -> None:
        for arguments in (
            {"alt_currency": "978"},
            {"alt_amount_minor": 100},
            {"alt_currency": "EUR", "alt_amount_minor": 100},
            {"alt_currency": "978", "alt_amount_minor": 0},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.checkout(**arguments)

    def test_verified_authorization_remains_a_preauthorization(self) -> None:
        result = self.protocol.verify_notification(self.notification())
        self.assertTrue(result.is_authorized)
        self.assertTrue(result.is_preauthorization)
        self.assertEqual(result.amount_minor, 1190000)
        self.assertEqual(result.order_id, "30")
        self.assertFalse(hasattr(result, "is_paid"))
        self.assertFalse(hasattr(result, "is_pro"))

    def test_valid_decline_is_recorded_without_becoming_authorized(self) -> None:
        fields = self.notification(
            signed_data=NOTIFY_BYTES.replace(b";000;123456;", b";116;;"),
            overrides={"TranCode": "116", "ApprovalCode": ""},
        )
        result = self.protocol.verify_notification(fields)
        self.assertFalse(result.is_authorized)
        self.assertEqual(result.transaction_code, "116")

    def test_tampered_signed_fields_are_rejected(self) -> None:
        replacements = {
            "OrderID": "31", "PurchaseTime": "170317114220",
            "TotalAmount": "1190001", "SD": "different",
            "XID": "17031711-123457", "TranCode": "116",
            "ApprovalCode": "654321", "Delay": "0",
        }
        for name, value in replacements.items():
            with self.subTest(field=name):
                fields = self.notification()
                fields[name] = value
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(fields)

    def test_a_different_signing_key_is_rejected(self) -> None:
        fields = self.notification(signer=self.merchant_key)
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(fields)

    def test_other_merchants_terminals_and_currencies_are_rejected(self) -> None:
        for name, value in (
            ("MerchantID", "1752740"),
            ("TerminalID", "E7880540"),
            ("Currency", "978"),
        ):
            with self.subTest(field=name):
                fields = self.notification(overrides={name: value})
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(fields)

    def test_duplicate_known_fields_are_rejected(self) -> None:
        for name in ("Signature", "TotalAmount", "TranCode", "UPCToken"):
            with self.subTest(field=name):
                pairs = list(self.notification().items()) + [(name, "x")]
                if name == "UPCToken":
                    pairs.append((name, "y"))
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(pairs)

    def test_unknown_extension_fields_are_ignored(self) -> None:
        pairs = list(self.notification().items()) + [
            ("FutureGatewayField", "new value"),
            ("FutureGatewayField", "another value"),
            ("ProxyPan", "499999******0011"),
        ]
        result = self.protocol.verify_notification(pairs)
        self.assertTrue(result.is_authorized)
        self.assertFalse(hasattr(result, "ProxyPan"))

    def test_missing_required_fields_are_rejected(self) -> None:
        for name in (
            "MerchantID", "TerminalID", "OrderID", "PurchaseTime",
            "TotalAmount", "Currency", "XID", "TranCode", "Signature",
        ):
            with self.subTest(field=name):
                fields = self.notification()
                del fields[name]
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(fields)

    def test_bad_base64_and_wrong_signature_lengths_are_rejected(self) -> None:
        for value in ("***", "AAAA", "a" * 2049, " " * 172, "", "YWJj\n"):
            with self.subTest(value=value[:20]):
                fields = self.notification()
                fields["Signature"] = value
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(fields)

    def test_only_the_explicit_notify_algorithm_is_used(self) -> None:
        fields = self.notification(algorithm="sha512")
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(fields)
        protocol = self.make_protocol(notify_algorithm="sha512")
        self.assertTrue(protocol.verify_notification(fields).is_authorized)

    def test_empty_optional_fields_follow_the_php_example(self) -> None:
        fields = self.notification(
            signed_data=(
                b"1752739;E7880539;170317114219;30;17031711-123456;"
                b"941;1190000;;000;123456;"
            ),
            overrides={"Delay": "", "SD": ""},
        )
        del fields["Delay"]
        del fields["SD"]
        result = self.protocol.verify_notification(fields)
        self.assertFalse(result.is_preauthorization)
        self.assertEqual(result.session_data, "")

    def test_alternative_currency_notify_preserves_signed_values(self) -> None:
        fields = self.notification(
            signed_data=NOTIFY_BYTES.replace(b";941;1190000;", b";941,978;1190000,10000;"),
            overrides={"AltCurrency": "978", "AltTotalAmount": "10000"},
        )
        result = self.protocol.verify_notification(fields)
        self.assertEqual(result.alt_currency, "978")
        self.assertEqual(result.alt_total_amount, "10000")

    def test_incomplete_alternative_notify_fields_are_rejected(self) -> None:
        for overrides in (
            {"AltCurrency": "978"}, {"AltTotalAmount": "100"},
            {"AltCurrency": "978", "AltTotalAmount": "0"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(self.notification(overrides=overrides))

    def test_numeric_values_are_not_normalized_before_verification(self) -> None:
        fields = self.notification(
            signed_data=NOTIFY_BYTES.replace(b";1190000;", b";01190000;"),
            overrides={"TotalAmount": "01190000"},
        )
        result = self.protocol.verify_notification(fields)
        self.assertEqual(result.amount_minor, 1190000)
        self.assertIn("TotalAmount=01190000\n", result.response_text(accept=True))

    def test_token_notify_requires_the_documented_extended_signature(self) -> None:
        token = "254484kC162EEC13E5B012736288683AC"
        fields = self.notification(
            signed_data=NOTIFY_BYTES + f"{token},092029;".encode("ascii"),
            overrides={"UPCToken": token, "UPCTokenExp": "092029"},
        )
        result = self.protocol.verify_notification(fields)
        self.assertEqual(result.token, token)
        self.assertEqual(result.token_expiry, "092029")
        self.assertNotIn(token, repr(result))
        self.assertNotIn(SESSION_DATA, repr(result))

    def test_unsigned_token_extensions_are_rejected(self) -> None:
        fields = self.notification(overrides={"UPCToken": "a" * 32, "UPCTokenExp": "092029"})
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(fields)

    def test_partial_and_malformed_token_extensions_are_rejected(self) -> None:
        for overrides in (
            {"UPCToken": "a" * 32},
            {"UPCTokenExp": "092029"},
            {"UPCToken": "a,b", "UPCTokenExp": "092029"},
            {"UPCToken": "a" * 32, "UPCTokenExp": "132029"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(self.notification(overrides=overrides))

    def test_notify_rejects_control_characters_and_bad_field_formats(self) -> None:
        for name, value in (
            ("ApprovalCode", "12\n456"), ("ApprovalCode", "1234567"),
            ("SD", "x" * 100), ("XID", "x" * 29), ("OrderID", "30,1"),
            ("TotalAmount", "1.00"), ("TranCode", "00"), ("Delay", "2"),
            ("PurchaseTime", "260230114219"),
        ):
            with self.subTest(field=name):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.protocol.verify_notification(self.notification(overrides={name: value}))

    def test_success_requires_an_approval_code(self) -> None:
        fields = self.notification(
            signed_data=NOTIFY_BYTES.replace(b";000;123456;", b";000;;"),
            overrides={"ApprovalCode": ""},
        )
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(fields)

    def test_notify_limits_field_count_and_rejects_non_text_fields(self) -> None:
        pairs = list(self.notification().items()) + [("Extension", "x")] * 128
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(pairs)
        fields = self.notification()
        fields["TotalAmount"] = 1190000
        with self.assertRaises(RaiffeisenProtocolError):
            self.protocol.verify_notification(fields)

    def test_response_matches_the_bank_line_protocol(self) -> None:
        result = self.protocol.verify_notification(self.notification())
        self.assertEqual(
            result.response_text(accept=True),
            "MerchantID=1752739\nTerminalID=E7880539\nOrderID=30\nDelay=1\n"
            "Currency=941\nTotalAmount=1190000\nXID=17031711-123456\n"
            "PurchaseTime=170317114219\nResponse.action=approve\n"
            "Response.reason=ok\nResponse.forwardUrl=\n",
        )
        self.assertIn(
            "Response.action=reverse\n",
            result.response_text(accept=False, reason="order mismatch"),
        )

    def test_acknowledgment_cannot_be_extended_through_its_reason(self) -> None:
        result = self.protocol.verify_notification(self.notification())
        for reason in ("ok\nResponse.action=approve", "x\r", "x\x00", "x" * 256):
            with self.subTest(reason=repr(reason)):
                with self.assertRaises(RaiffeisenProtocolError):
                    result.response_text(accept=True, reason=reason)
        with self.assertRaises(RaiffeisenProtocolError):
            result.response_text(accept="false")

    def test_identity_and_algorithm_configuration_are_validated(self) -> None:
        for arguments in (
            {"merchant_id": "x;1"}, {"merchant_id": 1752739},
            {"terminal_id": "E78805390"}, {"terminal_id": "E788053\n"},
            {"checkout_algorithm": "none"}, {"notify_algorithm": "md5"},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.make_protocol(**arguments)

    def test_invalid_pem_errors_do_not_echo_private_material(self) -> None:
        private_marker = b"PRIVATE-MATERIAL-MUST-NOT-BE-ECHOED"
        with self.assertRaises(RaiffeisenProtocolError) as context:
            self.make_protocol(private_key_pem=private_marker)
        self.assertNotIn(private_marker.decode(), str(context.exception))
        for material in (b"", "not bytes", b"x" * 16385):
            with self.subTest(material_type=type(material).__name__):
                with self.assertRaises(RaiffeisenProtocolError):
                    self.make_protocol(private_key_pem=material)
        with self.assertRaises(RaiffeisenProtocolError):
            self.make_protocol(gateway_certificate_pem=b"not a certificate")

    def test_non_rsa_keys_and_ambiguous_certificates_are_rejected(self) -> None:
        ec_key = ec.generate_private_key(ec.SECP256R1())
        ec_pem = ec_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        with self.assertRaises(RaiffeisenProtocolError):
            self.make_protocol(private_key_pem=ec_pem)
        with self.assertRaises(RaiffeisenProtocolError):
            self.make_protocol(gateway_certificate_pem=certificate_pem(ec_key))
        with self.assertRaises(RaiffeisenProtocolError):
            self.make_protocol(gateway_certificate_pem=self.gateway_certificate * 2)

    @unittest.skipUnless(OPENSSL_EXECUTABLE, "OpenSSL CLI is not installed.")
    def test_native_openssl_interoperability_in_both_directions(self) -> None:
        # Use temporary fixture keys only, never the merchant's real PEM files.
        with tempfile.TemporaryDirectory(prefix="tmp-raiffeisen-interop-") as directory:
            root = Path(directory)
            merchant_public = root / "merchant.pub"
            merchant_public.write_bytes(
                self.merchant_key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
            checkout_payload = root / "checkout.data"
            checkout_payload.write_bytes(CHECKOUT_BYTES)
            checkout_signature = root / "checkout.sig"
            checkout_signature.write_bytes(
                base64.b64decode(self.checkout()["Signature"], validate=True)
            )
            result = subprocess.run(
                [
                    OPENSSL_EXECUTABLE, "dgst", "-sha1", "-verify",
                    str(merchant_public), "-signature", str(checkout_signature),
                    str(checkout_payload),
                ],
                capture_output=True, check=True, timeout=10,
            )
            self.assertIn(b"Verified OK", result.stdout)

            gateway_private = root / "gateway.pem"
            gateway_private.write_bytes(private_pem(self.gateway_key))
            notify_payload = root / "notify.data"
            notify_payload.write_bytes(NOTIFY_BYTES)
            notify_signature = root / "notify.sig"
            subprocess.run(
                [
                    OPENSSL_EXECUTABLE, "dgst", "-sha1", "-sign",
                    str(gateway_private), "-out", str(notify_signature),
                    str(notify_payload),
                ],
                capture_output=True, check=True, timeout=10,
            )
            fields = self.notification()
            fields["Signature"] = base64.b64encode(
                notify_signature.read_bytes()
            ).decode("ascii")
            self.assertTrue(self.protocol.verify_notification(fields).is_authorized)


if __name__ == "__main__":
    unittest.main()
