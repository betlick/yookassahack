"""Публичный интерфейс агента для бота (участник 2 вызывает только это).

    handle_guest_message(tg_id, text) -> Reply     ИИ-агент отвечает гостю
    pay_order(order_id, save_card)    -> PaymentLink  платёж с чеком, ссылка на оплату
    prepare_usual(tg_id)              -> Reply     «как обычно»: корзина + кнопка подтверждения
    charge_usual(tg_id, order_id)     -> PaymentLink  автоплатёж после подтверждения
    refund_order(order_id, item_ids)  -> dict      полный / частичный возврат с чеком
    receipts_text(order_id)           -> str       фискальный чек для гостя
    owner_ask(text)                   -> str       отчёт владельцу
    poller.run(on_paid, on_failed)                 фоновая проверка оплаты
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import db
from agent import menu, poller
from agent.llm import Reply, handle_guest_message, owner_ask
from agent.payments import PaymentError, PaymentLink, charge_usual, pay_order, receipts_text, refund_order


def prepare_usual(tg_id: int) -> Reply:
    guest = db.get_or_create_guest(tg_id)
    if not guest.get("usual_order_json"):
        return Reply("Пока не знаю ваш обычный заказ — напишите, что хотите, и я запомню.")
    lines = json.loads(guest["usual_order_json"])
    order = db.get_draft(tg_id)
    earliest = datetime.now(menu.MSK) + timedelta(minutes=menu.cafe()["prep_minutes"])
    db.save_cart(order["id"], lines, menu.cart_total(lines), earliest.isoformat())
    order = db.get_draft(tg_id)
    text = "Как обычно:\n" + "\n".join(f"• {l['title']} × {l['qty']}" for l in lines)
    text += f"\nИтого {order['total']} ₽, будет готово к {earliest:%H:%M}."
    action = "charge_usual" if guest.get("payment_method_id") else "pay"
    return Reply(text, [{"type": action, "order_id": order["id"], "total": order["total"]}])


__all__ = [
    "Reply", "PaymentLink", "PaymentError",
    "handle_guest_message", "pay_order", "prepare_usual", "charge_usual",
    "refund_order", "receipts_text", "owner_ask", "poller",
]
