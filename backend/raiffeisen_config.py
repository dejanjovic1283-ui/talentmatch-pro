"""Explicit configuration for administrator-only UPC test transactions."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet

from raiffeisen_gateway import (
    MAX_AMOUNT_MINOR,
    RaiffeisenGatewayProtocol,
    RaiffeisenProtocolError,
)


class RaiffeisenConfigurationError(RuntimeError):
    """Test payment configuration cannot be used."""


@dataclass(frozen=True, slots=True)
class RaiffeisenRuntime:
    merchant_id: str
    terminal_id: str
    test_amount_minor: int
    protocol: RaiffeisenGatewayProtocol = field(repr=False)
    token_cipher: Fernet = field(repr=False)
    environment: str = "test"


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RaiffeisenConfigurationError(f"Missing {name}.")
    return value


def _read_pem(name: str) -> bytes:
    path = Path(_required(name)).expanduser()
    try:
        if not path.is_file() or not 1 <= path.stat().st_size <= 16_384:
            raise RaiffeisenConfigurationError(f"Invalid {name}.")
        return path.read_bytes()
    except (OSError, ValueError):
        raise RaiffeisenConfigurationError(f"Cannot read {name}.") from None


def load_raiffeisen_runtime() -> RaiffeisenRuntime | None:
    """Load private configuration only when test billing is explicitly enabled."""
    flag = os.getenv("RAIFFEISEN_TEST_ENABLED", "false").strip().lower()
    if flag in {"false", "0", "no", "off"}:
        return None
    if flag not in {"true", "1", "yes", "on"}:
        raise RaiffeisenConfigurationError("Invalid RAIFFEISEN_TEST_ENABLED.")
    if os.getenv("RAIFFEISEN_ENV", "test").strip().lower() != "test":
        raise RaiffeisenConfigurationError("This integration stage supports test mode only.")
    merchant = _required("RAIFFEISEN_MERCHANT_ID")
    terminal = _required("RAIFFEISEN_TERMINAL_ID")
    try:
        amount = int(os.getenv("RAIFFEISEN_TEST_AMOUNT_MINOR", "100").strip())
        if not 1 <= amount <= MAX_AMOUNT_MINOR:
            raise ValueError
    except ValueError:
        raise RaiffeisenConfigurationError("Invalid RAIFFEISEN_TEST_AMOUNT_MINOR.") from None
    try:
        cipher = Fernet(_required("RAIFFEISEN_TOKEN_ENCRYPTION_KEY").encode("ascii"))
    except (ValueError, UnicodeError):
        raise RaiffeisenConfigurationError("Invalid RAIFFEISEN_TOKEN_ENCRYPTION_KEY.") from None
    try:
        protocol = RaiffeisenGatewayProtocol(
            merchant_id=merchant,
            terminal_id=terminal,
            private_key_pem=_read_pem("RAIFFEISEN_PRIVATE_KEY_PATH"),
            gateway_certificate_pem=_read_pem("RAIFFEISEN_GATEWAY_CERT_PATH"),
            checkout_algorithm=os.getenv("RAIFFEISEN_CHECKOUT_ALGORITHM", "sha1").strip(),
            notify_algorithm=os.getenv("RAIFFEISEN_NOTIFY_ALGORITHM", "sha1").strip(),
        )
    except RaiffeisenProtocolError:
        raise RaiffeisenConfigurationError("Invalid Raiffeisen protocol configuration.") from None
    return RaiffeisenRuntime(
        merchant_id=merchant,
        terminal_id=terminal,
        test_amount_minor=amount,
        protocol=protocol,
        token_cipher=cipher,
    )
