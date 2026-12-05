"""Платёжные сценарии кофейни поверх MCP ЮKassa.

Правило: модель сюда не передаёт ни сумм, ни чеков. Всё считается из заказа в базе и меню.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import config
import db
from agent import menu
from agent.receipt import build_receipt
from agent.yk_mcp import YooKassaMCPError, yk

log = logging.getLogger(__name__)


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


async def _payment_args(order: dict[str, Any], guest: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Аргументы create_payment. Отбрасываем то, чего нет в схеме инструмента (см. tools/list)."""
    args: dict[str, Any] = {
        "amount": _money(order["total"]),
        "description": f"Заказ №{order['id']} — {menu.cafe()['name']}",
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


async def _find_existing_payment(order_id: int) -> dict[str, Any] | None:
    """После сбоя с неизвестным исходом ищем, не создался ли платёж, прежде чем создавать заново."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    data = await yk.call("get_payments_list", {"created_at_gte": since, "limit": 100})
    for p in data.get("items", []):
        if (p.get("metadata") or {}).get("order_id") == str(order_id) or f"№{order_id} " in (p.get("description") or ""):
            return p
    return None


async def pay_order(order_id: int, save_card: bool = False) -> PaymentLink:
    """Создать платёж по корзине и вернуть ссылку на оплату. Повторный вызов не создаёт второй платёж."""
    order = db.get_order(order_id)
    if order is None:
        raise PaymentError("Заказ не найден")
    if order["status"] == "awaiting_payment" and order["payment_id"]:
        current = await yk.call("get_payment", {"payment_id": order["payment_id"]})
        return PaymentLink(order_id, order["payment_id"], _confirmation_url(current), current.get("status", ""))
    if order["status"] != "draft" or not order["items"]:
        raise PaymentError("Корзина пуста или заказ уже оплачен")
    if not order["pickup_time"]:
        raise PaymentError("Не указано время выдачи")
    guest = db.get_or_create_guest(order["tg_id"])

    # Сначала переводим заказ в ожидание — второй параллельный клик сюда уже не пройдёт.
    if not db.set_status(order_id, "awaiting_payment", expected=("draft",), save_card=int(save_card)):
        raise PaymentError("Оплата по этому заказу уже создаётся")

    extra = {"save_payment_method": "optional"} if save_card else {}
    try:
        data = await yk.call("create_payment", await _payment_args(order, guest, **extra))
    except YooKassaMCPError:
        db.set_status(order_id, "draft", expected=("awaiting_payment",))  # сервер явно отказал
        raise
    except Exception:
        data = await _find_existing_payment(order_id)  # исход неизвестен
        if data is None:
            db.set_status(order_id, "draft", expected=("awaiting_payment",))
            raise
    db.set_status(order_id, "awaiting_payment", payment_id=data["id"])
    return PaymentLink(order_id, data["id"], _confirmation_url(data), data.get("status", "pending"))


async def charge_usual(tg_id: int, order_id: int) -> PaymentLink:
    """Автоплатёж сохранённой картой. Вызывать только после нажатия гостем «Подтвердить»."""
    guest = db.get_or_create_guest(tg_id)
    if not guest.get("payment_method_id"):
        raise PaymentError("Карта не сохранена — оплатите по ссылке")
    order = db.get_order(order_id)
    if order is None or order["tg_id"] != tg_id or order["status"] != "draft":
        raise PaymentError("Заказ недоступен для оплаты")
    if not db.set_status(order_id, "awaiting_payment", expected=("draft",)):
        raise PaymentError("Оплата по этому заказу уже создаётся")
    args = await _payment_args(order, guest, payment_method_id=guest["payment_method_id"])
    try:
        data = await yk.call("create_payment", args)
    except Exception:
        db.set_status(order_id, "draft", expected=("awaiting_payment",))
        raise
    db.set_status(order_id, "awaiting_payment", payment_id=data["id"])
    return PaymentLink(order_id, data["id"], None, data.get("status", "pending"))


async def refund_order(order_id: int, item_ids: list[str] | None = None, reason: str = "") -> dict[str, Any]:
    """Полный (item_ids=None) или частичный возврат с чеком возврата."""
    order = db.get_order(order_id)
    if order is None or not order["payment_id"]:
        raise PaymentError("Заказ не найден или не оплачен")
    if order["status"] not in ("paid", "preparing", "ready", "partially_refunded"):
        raise PaymentError("Возврат по этому заказу недоступен")

    payment = await yk.call("get_payment", {"payment_id": order["payment_id"]})
    if payment.get("status") != "succeeded":
        raise PaymentError("Платёж ещё не завершён")

    refunded = await yk.call("get_refunds_list", {"payment_id": order["payment_id"]})
    already = sum(
        Decimal(r["amount"]["value"]) for r in refunded.get("items", []) if r.get("status") != "canceled"
    )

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
    db.add_refund(order_id, data["id"], amount, lines, data.get("status", "pending"))
    full = already + Decimal(amount) == Decimal(order["total"])
    db.set_status(order_id, "refunded" if full else "partially_refunded")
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
