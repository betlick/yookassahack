"""Платёжные сценарии кофейни поверх MCP ЮKassa.

Правило: модель сюда не передаёт ни сумм, ни чеков. Всё считается из заказа в базе и меню.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import config
import db
from agent import menu
from agent.receipt import build_receipt
from agent.yk_mcp import YooKassaMCPError, yk

log = logging.getLogger(__name__)
_refund_lock = asyncio.Lock()


class PaymentError(RuntimeError):
    """Понятная гостю причина, почему операцию нельзя провести."""


@dataclass
class PaymentLink:
    order_id: int
    payment_id: str
    url: str | None
    status: str


def _money(value: str) -> dict[str, str]:
    return {"value": value, "currency": "RUB"}


def _confirmation_url(data: dict[str, Any]) -> str | None:
    conf = data.get("confirmation") or {}
    return conf.get("confirmation_url") or data.get("confirmation_url") or data.get("payment_url")


def _payment_description(order_id: int) -> str:
    return f"Заказ №{order_id} — {menu.cafe()['name']}"[:128]


def validate_payment(data: dict[str, Any], order: dict[str, Any]) -> None:
    payment_id = data.get("id")
    if not isinstance(payment_id, str) or not payment_id:
        raise PaymentError("ЮKassa не вернула ID платежа")
    if order["payment_id"] and payment_id != order["payment_id"]:
        raise PaymentError("ЮKassa вернула другой ID платежа")
    amount = data.get("amount") or {}
    try:
        if amount.get("currency") == "RUB" and Decimal(amount["value"]) == Decimal(order["total"]):
            return
    except (InvalidOperation, KeyError, TypeError):
        pass
    raise PaymentError("Сумма или валюта платежа не совпала с заказом")


async def _payment_args(order: dict[str, Any], guest: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Аргументы create_payment. Отбрасываем то, чего нет в схеме инструмента (см. tools/list)."""
    args: dict[str, Any] = {
        "amount": _money(order["total"]),
        "description": _payment_description(order["id"]),
        "receipt": build_receipt(order["items"], guest, order["total"]),
        "metadata": {"order_id": str(order["id"])},
        **extra,
    }
    allowed = await yk.params_of("create_payment")
    if "return_url" in allowed:
        args["return_url"] = config.RETURN_URL
    if "confirmation" in allowed and "payment_method_id" not in args:
        args["confirmation"] = {"type": "redirect", "return_url": config.RETURN_URL}
    if allowed:
        dropped = set(args) - allowed
        if dropped:
            log.warning("create_payment не принимает %s — не отправляем", dropped)
        args = {k: v for k, v in args.items() if k in allowed}
    return args


async def _find_existing_payment(order: dict[str, Any]) -> dict[str, Any] | None:
    """Ищем ранее созданный платёж по точному описанию и сумме."""
    order_id = order["id"]
    filters = {"created_at_gte": order["created_at"], "limit": 100}
    while True:
        page = await yk.call("get_payments", filters)
        for payment in page.get("items", []):
            if payment.get("description") == _payment_description(order_id):
                validate_payment(payment, order)
                return payment
        cursor = page.get("next_cursor")
        if not cursor or cursor == filters.get("cursor"):
            return None
        filters["cursor"] = cursor


def _save_payment(order: dict[str, Any], payment: dict[str, Any]) -> PaymentLink:
    validate_payment(payment, order)
    db.set_status(order["id"], "awaiting_payment", expected=("awaiting_payment",), payment_id=payment["id"])
    return PaymentLink(order["id"], payment["id"], _confirmation_url(payment), payment.get("status", "pending"))


async def _existing_payment(order: dict[str, Any]) -> PaymentLink:
    if order["payment_id"]:
        payment = await yk.call("get_payment", {"id": order["payment_id"]})
        validate_payment(payment, order)
        return PaymentLink(order["id"], order["payment_id"], _confirmation_url(payment), payment.get("status", ""))
    payment = await _find_existing_payment(order)
    if payment is not None:
        return _save_payment(order, payment)
    raise PaymentError("Исход создания платежа ещё неизвестен. Повторное списание не выполнялось.")


async def _start_payment(order: dict[str, Any], guest: dict[str, Any], save_card: bool, **extra: Any) -> PaymentLink:
    args = await _payment_args(order, guest, **extra)
    if not db.reserve_payment(order, save_card):
        raise PaymentError("Корзина изменилась или у гостя уже есть платёж в ожидании")
    try:
        data = await yk.call("create_payment", args)
    except YooKassaMCPError:
        # После сбоя создание могло успеть завершиться. Поиск только читает данные.
        return await _existing_payment(order)
    return _save_payment(order, data)


async def pay_order(order_id: int, save_card: bool = False) -> PaymentLink:
    """Создать платёж с чеком либо вернуть результат уже сделанной попытки."""
    order = db.get_order(order_id)
    if order is None:
        raise PaymentError("Заказ не найден")
    if order["status"] == "awaiting_payment":
        return await _existing_payment(order)
    if order["status"] != "draft" or not order["items"]:
        raise PaymentError("Корзина пуста или заказ уже оплачен")
    if not order["pickup_time"]:
        raise PaymentError("Не указано время выдачи")
    guest = db.get_or_create_guest(order["tg_id"])
    extra = {"save_payment_method": "optional"} if save_card else {}
    return await _start_payment(order, guest, save_card, **extra)


async def charge_usual(tg_id: int, order_id: int) -> PaymentLink:
    """Автоплатёж после нажатия гостем «Подтвердить»."""
    order = db.get_order(order_id)
    if order is None or order["tg_id"] != tg_id:
        raise PaymentError("Заказ недоступен для оплаты")
    if order["status"] == "awaiting_payment":
        return await _existing_payment(order)
    if order["status"] != "draft" or not order["items"] or not order["pickup_time"]:
        raise PaymentError("Заказ недоступен для оплаты")
    guest = db.get_or_create_guest(tg_id)
    if not guest.get("payment_method_id"):
        raise PaymentError("Карта не сохранена — оплатите по ссылке")
    return await _start_payment(order, guest, False, payment_method_id=guest["payment_method_id"])


async def _list_refunds(payment_id: str) -> list[dict[str, Any]]:
    refunds = []
    filters = {"payment_id": payment_id}
    seen = set()
    while True:
        page = await yk.call("get_refunds", filters)
        refunds.extend(page["items"])
        cursor = page.get("next_cursor")
        if not cursor:
            return refunds
        if cursor in seen:
            raise PaymentError("ЮKassa повторила страницу возвратов")
        seen.add(cursor)
        filters = {"payment_id": payment_id, "cursor": cursor}


def _confirmed_refunds(refunds: list[dict[str, Any]]) -> Decimal:
    return sum((Decimal(r["amount"]["value"]) for r in refunds if r["status"] == "succeeded"), Decimal(0))


async def reconcile_pending_refunds() -> None:
    for order in db.orders_with_pending_refunds():
        try:
            refunds = await _list_refunds(order["payment_id"])
            statuses = {r["id"]: r["status"] for r in refunds if r["status"] in {"succeeded", "canceled"}}
            db.reconcile_refunds(order["id"], statuses, _confirmed_refunds(refunds))
        except Exception:
            log.exception("Refund reconciliation failed for order %s", order["id"])


async def refund_order(order_id: int, item_ids: list[str] | None = None, reason: str = "") -> dict[str, Any]:
    """Полный (item_ids=None) или частичный возврат с чеком возврата."""
    async with _refund_lock:
        return await _refund_order(order_id, item_ids, reason)


async def _refund_order(order_id: int, item_ids: list[str] | None, reason: str) -> dict[str, Any]:
    order = db.get_order(order_id)
    if order is None or not order["payment_id"]:
        raise PaymentError("Заказ не найден или не оплачен")
    if order["status"] not in db.REFUNDABLE_ORDER_STATES:
        raise PaymentError("Возврат по этому заказу недоступен")

    payment = await yk.call("get_payment", {"id": order["payment_id"]})
    validate_payment(payment, order)
    if payment.get("status") != "succeeded":
        raise PaymentError("Платёж ещё не завершён")

    if any(r["status"] == "pending" for r in db.refunds_for(order_id)):
        raise PaymentError("У заказа уже есть возврат в обработке")
    refunds = await _list_refunds(order["payment_id"])
    if any(r["status"] == "pending" for r in refunds):
        raise PaymentError("У заказа уже есть возврат в обработке")
    already = _confirmed_refunds(refunds)

    lines = order["items"] if item_ids is None else [l for l in order["items"] if l["item_id"] in item_ids]
    if not lines:
        raise PaymentError("Нет позиций для возврата")
    amount = menu.cart_total(lines)
    if already + Decimal(amount) > Decimal(order["total"]):
        raise PaymentError(f"Можно вернуть не больше {Decimal(order['total']) - already:.2f} ₽")

    guest = db.get_or_create_guest(order["tg_id"])
    data = await yk.call(
        "create_refund",
        {
            "payment_id": order["payment_id"],
            "amount": _money(amount),
            "description": (reason or f"Возврат по заказу №{order_id}")[:250],
            "receipt": build_receipt(lines, guest, amount),
        },
    )
    status = data.get("status")
    if status not in {"pending", "succeeded", "canceled"}:
        raise PaymentError("Неизвестный статус возврата ЮKassa")
    confirmed = already + Decimal(amount) if status == "succeeded" else already
    db.add_refund(order_id, data["id"], amount, lines, status, confirmed)
    return data


async def receipts_text(order_id: int) -> str:
    order = db.get_order(order_id)
    if order is None or not order["payment_id"]:
        return "Чек появится после оплаты."
    data = await yk.call("get_receipts", {"payment_id": order["payment_id"]})
    parts = []
    for r in data.get("items", []):
        kind = "Приход" if r.get("type") == "payment" else "Возврат"
        status = {"succeeded": "зарегистрирован", "pending": "в обработке", "canceled": "не зарегистрирован"}.get(
            r.get("status"), r.get("status")
        )
        fd = f", ФД №{r['fiscal_document_number']}" if r.get("fiscal_document_number") else ""
        parts.append(f"{kind}: {status}{fd}")
    return "\n".join(parts) or "Чек ещё формируется, загляните через минуту."
