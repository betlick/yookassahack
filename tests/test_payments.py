import asyncio

import pytest

import config
import db
from agent import menu, payments
from agent.yk_mcp import YooKassaMCPError


@pytest.fixture
def order(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    db.init()
    guest = db.get_or_create_guest(42)
    db.update_guest(guest["tg_id"], email="buyer@example.com")
    draft = db.get_draft(guest["tg_id"])
    lines = [menu.make_line("cap_s", 1, {"milk": "овсяное"})]
    db.save_cart(draft["id"], lines, menu.cart_total(lines), "2026-12-05T13:15:00+03:00")
    return db.get_order(draft["id"])


class FakeMCP:
    def __init__(self):
        self.calls = []
        self.timeout = False
        self.found = False

    async def params_of(self, tool):
        return {"amount", "description", "receipt", "save_payment_method", "payment_method_id"}

    async def call(self, tool, args):
        self.calls.append((tool, args))
        await asyncio.sleep(0)
        data = {
            "id": "test-payment",
            "status": "pending",
            "amount": {"value": "270.00", "currency": "RUB"},
            "confirmation_url": "https://example.com/pay",
        }
        if tool == "create_payment":
            self.description = args["description"]
            if self.timeout:
                raise YooKassaMCPError("timeout")
        elif tool == "get_payments":
            return {"items": [dict(data, description=self.description)] if self.found else []}
        return data


def test_repeated_pay_order_reuses_verified_payment(order, monkeypatch):
    mcp = FakeMCP()
    monkeypatch.setattr(payments, "yk", mcp)

    async def pay_twice():
        first = await payments.pay_order(order["id"])
        second = await payments.pay_order(order["id"])
        assert first == second
        assert first.url == "https://example.com/pay"

    asyncio.run(pay_twice())
    create, args = mcp.calls[0]
    assert create == "create_payment"
    assert args["receipt"]["items"][0]["amount"]["value"] == "270.00"
    assert mcp.calls[1] == ("get_payment", {"id": "test-payment"})


def test_timed_out_create_binds_existing_payment_without_second_create(order, monkeypatch):
    mcp = FakeMCP()
    mcp.timeout = True
    monkeypatch.setattr(payments, "yk", mcp)

    async def check():
        with pytest.raises(payments.PaymentError):
            await payments.pay_order(order["id"])
        assert db.get_order(order["id"])["status"] == "awaiting_payment"
        mcp.found = True
        assert (await payments.pay_order(order["id"])).payment_id == "test-payment"

    asyncio.run(check())
    assert [tool for tool, _ in mcp.calls] == ["create_payment", "get_payments", "get_payments"]


def test_reservation_rejects_another_order_for_same_guest(order):
    assert db.reserve_payment(order, False)
    another = db.get_draft(order["tg_id"])
    assert not db.reserve_payment(another, False)


@pytest.mark.parametrize(
    ("final_status", "expected_order_status"),
    [("succeeded", "refunded"), ("canceled", "paid")],
)
def test_pending_refund_updates_order_after_yookassa_confirmation(
    order, monkeypatch, final_status, expected_order_status,
):
    order_id = order["id"]
    db.set_status(order_id, "paid", payment_id="test-payment")

    class RefundsMCP:
        refund_status = None
        creates = 0

        async def call(self, tool, args):
            if tool == "get_payment":
                assert args == {"id": "test-payment"}
                return {"id": "test-payment", "status": "succeeded", "amount": {"value": "270.00", "currency": "RUB"}}
            if tool == "get_refunds":
                assert args == {"payment_id": "test-payment"}
                return {"items": [{
                    "id": "test-refund", "status": self.refund_status,
                    "amount": {"value": "270.00", "currency": "RUB"},
                }] if self.refund_status else []}
            assert tool == "create_refund"
            self.creates += 1
            self.refund_status = "pending"
            return {"id": "test-refund", "status": "pending", "amount": args["amount"]}

    mcp = RefundsMCP()
    monkeypatch.setattr(payments, "yk", mcp)

    async def verify():
        assert (await payments.refund_order(order_id))["status"] == "pending"
        assert db.refunds_for(order_id)[0]["status"] == "pending"
        assert db.get_order(order_id)["status"] == "paid"
        with pytest.raises(payments.PaymentError, match="возврат в обработке"):
            await payments.refund_order(order_id)
        assert mcp.creates == 1

        await payments.reconcile_pending_refunds()
        assert db.refunds_for(order_id)[0]["status"] == "pending"
        assert db.get_order(order_id)["status"] == "paid"

        mcp.refund_status = final_status
        await payments.reconcile_pending_refunds()
        assert db.refunds_for(order_id)[0]["status"] == final_status
        assert db.get_order(order_id)["status"] == expected_order_status
        assert db.orders_with_pending_refunds() == []

    asyncio.run(verify())
