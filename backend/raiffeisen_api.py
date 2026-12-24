"""Administrator-only test checkout and public, signature-verified UPC NOTIFY."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from functools import lru_cache
import logging
from pathlib import Path as FilePath
import re
from secrets import compare_digest
from typing import Annotated, Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from models import User
from raiffeisen_config import (
    RaiffeisenConfigurationError,
    RaiffeisenRuntime,
    load_raiffeisen_runtime,
)
from raiffeisen_gateway import RaiffeisenProtocolError, TEST_GATEWAY_URL
from raiffeisen_models import RaiffeisenOrder
from raiffeisen_service import (
    RaiffeisenOrderConflict,
    RaiffeisenOrderMismatch,
    as_utc,
    checkout_fields,
    create_test_order,
    process_notification,
)
from raiffeisen_web import (
    BANK_ASSET_NAMES,
    checkout_browser_url,
    checkout_page,
    frontend_return_url,
    result_page,
    validated_browser_base,
)


MAX_NOTIFY_BODY_BYTES = 8192
MAX_BROWSER_RETURN_BYTES = 8192
ASSET_DIRECTORY = FilePath(__file__).resolve().parent / "static" / "raiffeisen"
_NOTIFY_LOGGER = logging.getLogger("talentmatch.raiffeisen")
_NOTIFY_DIAGNOSTIC_FIELDS = (
    "MerchantID", "TerminalID", "OrderID", "Delay", "PurchaseTime",
    "TotalAmount", "AltTotalAmount", "Currency", "AltCurrency", "XID",
    "SD", "TranCode", "ApprovalCode", "Signature", "UPCToken", "UPCTokenExp",
)
_NOTIFY_REJECTION_CODES = {
    f"{problem} {name}.": f"{problem.lower()}_{name}"
    for problem in ("Missing", "Duplicate", "Invalid")
    for name in _NOTIFY_DIAGNOSTIC_FIELDS
}
_NOTIFY_REJECTION_CODES.update({
    "Too many notification fields.": "too_many_fields",
    "Invalid notification fields.": "invalid_fields",
    "Notification merchant or terminal mismatch.": "merchant_or_terminal_mismatch",
    "Notification currency mismatch.": "currency_mismatch",
    "Invalid notification signature.": "invalid_signature",
    "AltTotalAmount must be positive.": "invalid_alt_amount",
})


def _notify_rejection_code(error: ValueError) -> str:
    """Return a fixed diagnostic code, never arbitrary exception text."""
    if isinstance(error, UnicodeError):
        return "invalid_encoding"
    if isinstance(error, RaiffeisenProtocolError):
        return _NOTIFY_REJECTION_CODES.get(str(error), "invalid_protocol_message")
    if type(error) is ValueError and error.args == ("Max number of fields exceeded",):
        return "too_many_fields"
    return "invalid_form"


def _notify_field_lengths(pairs: list[tuple[str, str]] | None) -> str:
    """Summarize lengths of allowlisted fields without logging any values."""
    if pairs is None:
        return "unparsed"
    summary = []
    for name in _NOTIFY_DIAGNOSTIC_FIELDS:
        lengths = [str(len(value)) for key, value in pairs if key == name]
        if lengths:
            summary.append(name + ":" + "+".join(lengths))
    return ",".join(summary) or "none"


class TestOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    idempotency_key: Annotated[
        str, Field(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    ]


class TestOrderResponse(BaseModel):
    order_id: str
    status: str
    amount_minor: int
    currency: Literal["941"]
    environment: Literal["test"]
    authorization_received: bool
    checkout_open: bool
    created_at: str
    checkout_expires_at: str
    gateway_url: str | None = None
    form_fields: dict[str, str] | None = None
    checkout_url: str | None = None


@lru_cache(maxsize=1)
def get_raiffeisen_runtime() -> RaiffeisenRuntime:
    try:
        runtime = load_raiffeisen_runtime()
    except RaiffeisenConfigurationError:
        raise HTTPException(
            status_code=503, detail="The test payment gateway is not configured."
        ) from None
    if runtime is None:
        raise HTTPException(status_code=404, detail="Not found.")
    return runtime


def _order_response(
    order: RaiffeisenOrder, runtime: RaiffeisenRuntime, *, include_form: bool,
    public_api_base: str | None = None,
) -> TestOrderResponse:
    fields = checkout_fields(order, runtime) if include_form else None
    checkout_open = (
        fields is not None
        if include_form
        else order.status == "created"
        and as_utc(order.checkout_expires_at) > datetime.now(timezone.utc)
    )
    return TestOrderResponse(
        order_id=order.id,
        status=order.status,
        amount_minor=order.amount_minor,
        currency=order.currency,
        environment=order.environment,
        authorization_received=bool(order.authorized_xid),
        checkout_open=checkout_open,
        created_at=as_utc(order.created_at).isoformat(),
        checkout_expires_at=as_utc(order.checkout_expires_at).isoformat(),
        gateway_url=TEST_GATEWAY_URL if fields is not None and include_form else None,
        form_fields=fields if include_form else None,
        checkout_url=(
            checkout_browser_url(public_api_base, order.id, order.session_data)
            if fields is not None and include_form and public_api_base is not None
            else None
        ),
    )


def _browser_base(provider: Callable[[], str]) -> str:
    try:
        return validated_browser_base(provider())
    except (ValueError, RuntimeError):
        raise HTTPException(
            status_code=503, detail="The test checkout browser URL is not configured."
        ) from None


def _return_order_id(query: bytes, body: bytes = b"") -> str | None:
    """An unsigned return supplies a navigation hint, never a payment decision."""
    try:
        values = []
        for raw in (query, body):
            pairs = parse_qsl(
                raw.decode("utf-8"), keep_blank_values=True, encoding="utf-8",
                errors="strict", max_num_fields=128,
            )
            values.extend(value for key, value in pairs if key == "OrderID")
    except ValueError:
        return None
    if len(values) != 1 or re.fullmatch(r"[a-f0-9]{20}", values[0]) is None:
        return None
    return values[0]


def _process_notify(
    body: bytes, db: Session, runtime: RaiffeisenRuntime,
    request_id: str | None = None,
) -> PlainTextResponse:
    pairs: list[tuple[str, str]] | None = None
    try:
        pairs = parse_qsl(
            body.decode("utf-8"),
            keep_blank_values=True,
            encoding="utf-8",
            errors="strict",
            max_num_fields=128,
        )
        notification = runtime.protocol.verify_notification(pairs)
    except ValueError as error:
        safe_request_id = (
            request_id
            if isinstance(request_id, str)
            and re.fullmatch(r"[A-Za-z0-9._-]{8,128}", request_id, re.ASCII)
            else None
        )
        _NOTIFY_LOGGER.warning(
            "RAIFFEISEN_NOTIFY_REJECTED reason=%s field_lengths=%s",
            _notify_rejection_code(error), _notify_field_lengths(pairs),
            extra={
                "event": "raiffeisen_notify_rejected",
                "request_id": safe_request_id,
                "method": "POST",
                "path": "/billing/raiffeisen/notify",
                "status_code": 400,
            },
        )
        return PlainTextResponse(
            "Invalid notification.\n", status_code=400,
            headers={"Cache-Control": "no-store"},
        )
    try:
        outcome = process_notification(db, notification=notification, runtime=runtime)
        text = notification.response_text(accept=outcome.accepted, reason=outcome.reason)
    except RaiffeisenOrderMismatch as exc:
        text = notification.response_text(accept=False, reason=str(exc))
    except SQLAlchemyError:
        db.rollback()
        return PlainTextResponse(
            "Notification processing is temporarily unavailable.\n",
            status_code=503,
            headers={"Cache-Control": "no-store", "Retry-After": "5"},
        )
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


def create_raiffeisen_router(
    *, database_dependency: Callable, admin_dependency: Callable,
    public_api_url_provider: Callable[[], str] = lambda: "https://api.talentmatchcv.com",
    frontend_url_provider: Callable[[], str] = lambda: "https://talentmatchcv.com",
) -> APIRouter:
    """Keep authentication and the database dependency owned by the application."""
    router = APIRouter(prefix="/billing/raiffeisen", tags=["Raiffeisen test billing"])

    @router.post("/orders", response_model=TestOrderResponse)
    def create_order(
        payload: TestOrderRequest,
        response: Response,
        current_user: User = Depends(admin_dependency),
        runtime: RaiffeisenRuntime = Depends(get_raiffeisen_runtime),
        db: Session = Depends(database_dependency),
    ) -> TestOrderResponse:
        public_api_base = _browser_base(public_api_url_provider)
        _browser_base(frontend_url_provider)
        try:
            order, created = create_test_order(
                db,
                user_id=current_user.id,
                idempotency_key=payload.idempotency_key,
                runtime=runtime,
            )
            result = _order_response(
                order, runtime, include_form=True, public_api_base=public_api_base
            )
        except RaiffeisenOrderConflict:
            db.rollback()
            raise HTTPException(status_code=409, detail="The existing test order cannot be reused.") from None
        response.status_code = 201 if created else 200
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.get("/orders/{order_id}", response_model=TestOrderResponse)
    def get_order(
        response: Response,
        order_id: Annotated[str, Path(pattern=r"^[a-f0-9]{20}$")],
        current_user: User = Depends(admin_dependency),
        runtime: RaiffeisenRuntime = Depends(get_raiffeisen_runtime),
        db: Session = Depends(database_dependency),
    ) -> TestOrderResponse:
        order = db.scalar(
            select(RaiffeisenOrder).where(
                RaiffeisenOrder.id == order_id,
                RaiffeisenOrder.user_id == current_user.id,
                RaiffeisenOrder.environment == runtime.environment,
                RaiffeisenOrder.merchant_id == runtime.merchant_id,
                RaiffeisenOrder.terminal_id == runtime.terminal_id,
            )
        )
        if order is None:
            raise HTTPException(status_code=404, detail="Test order not found.")
        response.headers["Cache-Control"] = "no-store"
        return _order_response(order, runtime, include_form=False)

    @router.get("/assets/{name}", response_class=FileResponse, include_in_schema=False)
    def bank_asset(name: str) -> FileResponse:
        if name not in BANK_ASSET_NAMES:
            raise HTTPException(status_code=404, detail="Not found.")
        return FileResponse(
            ASSET_DIRECTORY / name, media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/checkout/{order_id}", response_class=HTMLResponse, include_in_schema=False)
    def browser_checkout(
        order_id: str,
        request: Request,
        runtime: RaiffeisenRuntime = Depends(get_raiffeisen_runtime),
        db: Session = Depends(database_dependency),
    ) -> HTMLResponse:
        if len(request.scope.get("query_string", b"")) > MAX_BROWSER_RETURN_BYTES:
            raise HTTPException(status_code=404, detail="Test checkout not found.")
        tokens = request.query_params.getlist("token")
        if (
            re.fullmatch(r"[a-f0-9]{20}", order_id) is None
            or len(tokens) != 1 or re.fullmatch(r"[A-Za-z0-9_-]{32}", tokens[0]) is None
        ):
            raise HTTPException(status_code=404, detail="Test checkout not found.")
        order = db.scalar(
            select(RaiffeisenOrder).where(
                RaiffeisenOrder.id == order_id,
                RaiffeisenOrder.environment == runtime.environment,
                RaiffeisenOrder.merchant_id == runtime.merchant_id,
                RaiffeisenOrder.terminal_id == runtime.terminal_id,
            )
        )
        if order is None or not compare_digest(order.session_data, tokens[0]):
            raise HTTPException(status_code=404, detail="Test checkout not found.")
        app_url = frontend_return_url(_browser_base(frontend_url_provider), order.id)
        fields = checkout_fields(order, runtime)
        if fields is not None:
            return checkout_page(
                fields=fields, order_id=order.id, amount_minor=order.amount_minor,
                app_url=app_url,
            )
        if order.status == "created":
            return result_page(
                title="This test checkout has expired",
                message="Return to Bank Test and create a new test checkout.",
                app_url=app_url, status_code=410,
            )
        return result_page(
            title="This test checkout has already been processed",
            message="Return to Bank Test to view the recorded order status.",
            app_url=app_url,
        )

    @router.api_route(
        "/success", methods=["GET", "POST"], response_class=HTMLResponse,
        include_in_schema=False,
    )
    @router.api_route(
        "/failure", methods=["GET", "POST"], response_class=HTMLResponse,
        include_in_schema=False,
    )
    async def browser_return(
        request: Request,
        runtime: RaiffeisenRuntime = Depends(get_raiffeisen_runtime),
    ) -> HTMLResponse:
        query = request.scope.get("query_string", b"")
        if len(query) > MAX_BROWSER_RETURN_BYTES:
            raise HTTPException(status_code=413, detail="Browser return is too large.")
        body = bytearray()
        if request.method == "POST":
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/x-www-form-urlencoded":
                raise HTTPException(status_code=415, detail="Unsupported content type.")
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BROWSER_RETURN_BYTES:
                    raise HTTPException(status_code=413, detail="Browser return is too large.")
                body.extend(chunk)
        order_id = _return_order_id(query, bytes(body))
        return result_page(
            title="Returned from bank test checkout",
            message=(
                "The browser return does not confirm a payment. Open Bank Test and "
                "refresh the recorded order status. Bank notifications can arrive later."
            ),
            app_url=frontend_return_url(_browser_base(frontend_url_provider), order_id),
        )

    @router.post("/notify", response_class=PlainTextResponse, include_in_schema=False)
    async def notify(
        request: Request,
        runtime: RaiffeisenRuntime = Depends(get_raiffeisen_runtime),
        db: Session = Depends(database_dependency),
    ) -> PlainTextResponse:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            return PlainTextResponse("Unsupported content type.\n", status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_NOTIFY_BODY_BYTES:
                return PlainTextResponse("Notification is too large.\n", status_code=413)
            body.extend(chunk)
        return await run_in_threadpool(
            _process_notify, bytes(body), db, runtime,
            request_id=getattr(request.state, "request_id", None),
        )

    return router
