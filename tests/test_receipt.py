"""Проверки без сети: цены из меню и чек. Запуск: pytest"""
import pytest

from agent import menu
from agent.receipt import ReceiptError, build_receipt

GUEST = {"phone": "+79000000000"}


def test_option_price_added():
    line = menu.make_line("cap_s", 1, {"milk": "овсяное"})
    assert line["unit_price"] == "270.00"
    assert line["title"] == "Капучино 0,3 л, овсяное"


def test_unknown_item_rejected():
    with pytest.raises(menu.MenuError):
        menu.make_line("pizza", 1, None)


def test_unknown_option_rejected():
    with pytest.raises(menu.MenuError):
        menu.make_line("americano", 1, {"milk": "овсяное"})


def test_receipt_matches_total():
    lines = [menu.make_line("cap_s", 1, {"milk": "овсяное"}), menu.make_line("croissant", 2, None)]
    total = menu.cart_total(lines)
    assert total == "630.00"
    r = build_receipt(lines, GUEST, total)
    assert r["customer"] == {"phone": "79000000000"}
    assert r["internet"] is True
    item = r["items"][0]
    assert {"description", "amount", "vat_code", "quantity", "measure", "payment_subject", "payment_mode"} <= set(item)
    assert item["measure"] == "piece"


def test_receipt_total_mismatch():
    lines = [menu.make_line("espresso", 1, None)]
    with pytest.raises(ReceiptError):
        build_receipt(lines, GUEST, "999.00")


def test_receipt_needs_contact():
    with pytest.raises(ReceiptError):
        build_receipt([menu.make_line("espresso", 1, None)], {}, "140.00")
