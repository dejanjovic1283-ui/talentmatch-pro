"""Administrator-only test checkout and public, signature-verified UPC NOTIFY."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from fastapi.responses import PlainTextResponse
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
from raiffeisen_gateway import TEST_GATEWAY_URL
from raiffeisen_models import RaiffeisenOrder
from raiffeisen_service import (
    RaiffeisenOrderConflict,
    RaiffeisenOrderMismatch,
    as_utc,
    checkout_fields,
    create_test_order,
    process_notification,
)


MAX_NOTIFY_BODY_BYTES = 8192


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
    order: RaiffeisenOrder, runtime: RaiffeisenRuntime, *, include_form: bool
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
    )


def _process_notify(
    body: bytes, db: Session, runtime: RaiffeisenRuntime
) -> PlainTextResponse:
    try:
        pairs = parse_qsl(
            body.decode("utf-8"),
            keep_blank_values=True,
            encoding="utf-8",
            errors="strict",
            max_num_fields=128,
        )
        notification = runtime.protocol.verify_notification(pairs)
    except ValueError:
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
    *, database_dependency: Callable, admin_dependency: Callable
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
        try:
            order, created = create_test_order(
                db,
                user_id=current_user.id,
                idempotency_key=payload.idempotency_key,
                runtime=runtime,
            )
            result = _order_response(order, runtime, include_form=True)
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
        return await run_in_threadpool(_process_notify, bytes(body), db, runtime)

    return router
