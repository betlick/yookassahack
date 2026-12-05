"""Фоновая проверка оплаты. В MCP нет вебхуков, поэтому опрашиваем get_payment.
Заказ уходит бариста только после статуса succeeded."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

import config
import db
from agent.payments import reconcile_pending_refunds, validate_payment
from agent.yk_mcp import yk

log = logging.getLogger(__name__)
Callback = Callable[[dict], Awaitable[None]]


async def check_once(on_paid: Callback, on_failed: Callback) -> None:
    deadline = datetime.now(timezone.utc) - timedelta(minutes=config.PAYMENT_TTL_MINUTES)
    for order in db.orders_by_status("awaiting_payment"):
        if not order["payment_id"]:
            continue
        try:
            payment = await yk.call("get_payment", {"id": order["payment_id"]})
            validate_payment(payment, order)
        except Exception:
            log.exception("get_payment failed for order %s", order["id"])
            continue
        status = payment.get("status")
        if status == "succeeded":
            if db.set_status(order["id"], "paid", expected=("awaiting_payment",), paid_at=db.now()):
                _remember_card_and_usual(order, payment)
                await on_paid(db.get_order(order["id"]))
        elif status == "canceled":
            if db.set_status(order["id"], "canceled", expected=("awaiting_payment",)):
                await on_failed(db.get_order(order["id"]))
        elif datetime.fromisoformat(order["created_at"]) < deadline:
            if db.set_status(order["id"], "expired", expected=("awaiting_payment",)):
                await on_failed(db.get_order(order["id"]))


def _remember_card_and_usual(order: dict, payment: dict) -> None:
    fields = {"usual_order_json": json.dumps(order["items"], ensure_ascii=False)}
    method_id = payment.get("payment_method_id")
    if order.get("save_card") and method_id:
        fields.update(payment_method_id=method_id, card_consent_at=db.now())
    db.update_guest(order["tg_id"], **fields)


async def run(on_paid: Callback, on_failed: Callback) -> None:
    while True:
        try:
            await check_once(on_paid, on_failed)
            await reconcile_pending_refunds()
        except Exception:
            log.exception("poller iteration failed")
        await asyncio.sleep(config.POLL_INTERVAL_SECONDS)
