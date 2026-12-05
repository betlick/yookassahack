"""Минимальный бот для сквозной проверки агента. Полноценный бот (бариста, отмены, владелец)
развивает участник 2 в bot/guest.py, bot/barista.py, bot/owner.py.

Запуск: python -m bot.main
"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup,
)

import agent
import config
import db
from agent.yk_mcp import YooKassaMCPError

dp = Dispatcher()
bot: Bot


def action_keyboard(actions: list[dict]) -> InlineKeyboardMarkup | None:
    rows = []
    for a in actions:
        if a["type"] == "pay":
            rows.append([InlineKeyboardButton(text=f"Оплатить {a['total']} ₽", callback_data=f"pay:{a['order_id']}:0")])
            rows.append([InlineKeyboardButton(text="Оплатить и запомнить карту", callback_data=f"pay:{a['order_id']}:1")])
        elif a["type"] == "charge_usual":
            rows.append([InlineKeyboardButton(text=f"Подтвердить {a['total']} ₽ сохранённой картой", callback_data=f"usual:{a['order_id']}")])
        elif a["type"] == "cancel":
            rows.append([InlineKeyboardButton(text="Отменить заказ и вернуть деньги", callback_data=f"cancel:{a['order_id']}")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


@dp.message(CommandStart())
async def start(m: Message) -> None:
    db.get_or_create_guest(m.from_user.id, m.from_user.full_name)
    await m.answer(
        "Привет! Напишите, что хотите и к какому времени — например, «капучино на овсяном и круассан к 9:15».",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="Как обычно")], [KeyboardButton(text="Поделиться номером для чека", request_contact=True)]],
            resize_keyboard=True,
        ),
    )


@dp.message(F.contact)
async def contact(m: Message) -> None:
    if m.contact.user_id == m.from_user.id:
        db.update_guest(m.from_user.id, phone=m.contact.phone_number.lstrip("+"))
        await m.answer("Спасибо, чек придёт на этот номер.")


@dp.message(F.text == "Как обычно")
async def usual(m: Message) -> None:
    reply = agent.prepare_usual(m.from_user.id)
    await m.answer(reply.text, reply_markup=action_keyboard(reply.actions))


@dp.message(F.text)
async def text(m: Message) -> None:
    db.get_or_create_guest(m.from_user.id, m.from_user.full_name)
    await bot.send_chat_action(m.chat.id, "typing")
    reply = await agent.handle_guest_message(m.from_user.id, m.text)
    await m.answer(reply.text, reply_markup=action_keyboard(reply.actions))


@dp.callback_query(F.data.startswith("pay:"))
async def pay(cb: CallbackQuery) -> None:
    _, order_id, save = cb.data.split(":")
    guest = db.get_or_create_guest(cb.from_user.id)
    if not (guest.get("phone") or guest.get("email")):
        await cb.answer("Сначала поделитесь номером — на него придёт чек", show_alert=True)
        return
    await cb.answer()
    try:
        link = await agent.pay_order(int(order_id), save_card=save == "1")
    except agent.PaymentError as exc:
        await cb.message.answer(str(exc))
        return
    except YooKassaMCPError:
        await cb.message.answer("ЮKassa сейчас не отвечает. Нажмите «Оплатить» ещё раз, чтобы проверить платёж.")
        return
    if not link.url:
        if link.status == "succeeded":
            await cb.message.answer("ЮKassa уже подтвердила оплату.")
            await cb.message.edit_reply_markup(reply_markup=None)
        else:
            await cb.message.answer("Ссылка пока недоступна. Нажмите «Оплатить» ещё раз, чтобы проверить платёж.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Перейти к оплате", url=link.url)]])
    await cb.message.answer("Ссылка на оплату. После оплаты я сразу передам заказ бариста.", reply_markup=kb)
    await cb.message.edit_reply_markup(reply_markup=None)


@dp.callback_query(F.data.startswith("usual:"))
async def charge(cb: CallbackQuery) -> None:
    await cb.message.edit_reply_markup(reply_markup=None)
    try:
        await agent.charge_usual(cb.from_user.id, int(cb.data.split(":")[1]))
        await cb.message.answer("Списываем с сохранённой карты, секунду…")
    except agent.PaymentError as exc:
        await cb.message.answer(str(exc))


@dp.callback_query(F.data.startswith("cancel:"))
async def cancel(cb: CallbackQuery) -> None:
    await cb.message.edit_reply_markup(reply_markup=None)
    order_id = int(cb.data.split(":")[1])
    order = db.get_order(order_id)
    if not order or order["tg_id"] != cb.from_user.id or order["status"] != "paid":
        await cb.message.answer("Этот заказ уже готовится — обратитесь к бариста.")
        return
    try:
        refund = await agent.refund_order(order_id, reason="Отмена гостем до приготовления")
        if refund["status"] == "pending":
            await cb.message.answer("Возврат отправлен в ЮKassa и пока обрабатывается.")
            return
        if refund["status"] == "canceled":
            await cb.message.answer("ЮKassa отклонила возврат. Обратитесь к бариста.")
            return
        await cb.message.answer("Заказ отменён, деньги вернутся на карту.")
        if config.BARISTA_CHAT_ID:
            await bot.send_message(config.BARISTA_CHAT_ID, f"Заказ №{order_id} отменён гостем.")
    except agent.PaymentError as exc:
        await cb.message.answer(str(exc))


async def on_paid(order: dict) -> None:
    lines = ", ".join(f"{l['title']} × {l['qty']}" for l in order["items"])
    pickup = order["pickup_time"][11:16]
    await bot.send_message(order["tg_id"], f"Оплачено! Заказ №{order['id']} будет готов к {pickup}.")
    if config.BARISTA_CHAT_ID:
        await bot.send_message(config.BARISTA_CHAT_ID, f"Заказ №{order['id']} · к {pickup}\n{lines}\nОплачено {order['total']} ₽")


async def on_failed(order: dict) -> None:
    await bot.send_message(order["tg_id"], f"Оплата заказа №{order['id']} не прошла. Напишите заказ ещё раз, если хотите повторить.")


async def main() -> None:
    global bot
    config.setup_logging()
    db.init()
    bot = Bot(config.TELEGRAM_BOT_TOKEN)
    asyncio.create_task(agent.poller.run(on_paid, on_failed))
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    asyncio.run(main())
