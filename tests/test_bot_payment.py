import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import PaymentError, PaymentLink
from agent.yk_mcp import YooKassaMCPError
from bot import main as bot_app


@pytest.fixture
def pay_callback(monkeypatch):
    monkeypatch.setattr(bot_app.db, "get_or_create_guest", lambda _: {"email": "buyer@example.com"})
    return SimpleNamespace(
        data="pay:7:0",
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(answer=AsyncMock(), edit_reply_markup=AsyncMock()),
        answer=AsyncMock(),
    )


@pytest.mark.parametrize("error", [PaymentError("Платёж ещё проверяется"), YooKassaMCPError("timeout")])
def test_retry_keeps_order_button_until_link_delivered(pay_callback, monkeypatch, error):
    payment = PaymentLink(7, "payment-7", "https://example.com/checkout", "pending")
    pay_order = AsyncMock(side_effect=[error, payment])
    monkeypatch.setattr(bot_app.agent, "pay_order", pay_order)
    original_answer = pay_callback.message.answer

    async def answer(*args, **kwargs):
        pay_callback.message.edit_reply_markup.assert_not_awaited()
        return await original_answer(*args, **kwargs)

    pay_callback.message.answer = answer

    async def check():
        await bot_app.pay(pay_callback)
        pay_callback.message.edit_reply_markup.assert_not_awaited()
        await bot_app.pay(pay_callback)

    asyncio.run(check())
    assert pay_order.await_count == 2
    assert pay_order.await_args.args == (7,)
    assert original_answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url == payment.url
    pay_callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)


def test_missing_link_keeps_order_button(pay_callback, monkeypatch):
    payment = PaymentLink(7, "payment-7", None, "pending")
    monkeypatch.setattr(bot_app.agent, "pay_order", AsyncMock(return_value=payment))

    asyncio.run(bot_app.pay(pay_callback))

    pay_callback.message.edit_reply_markup.assert_not_awaited()
    assert "Ссылка пока недоступна" in pay_callback.message.answer.await_args.args[0]
