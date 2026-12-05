"""Сборка объекта receipt (54-ФЗ) из корзины. В тестовом магазине хакатона чеки включены,
поэтому receipt обязателен в каждом create_payment и create_refund."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from agent import menu


class ReceiptError(ValueError):
    pass


def customer_of(guest: dict[str, Any]) -> dict[str, str]:
    if guest.get("phone"):
        return {"phone": guest["phone"].lstrip("+")}
    if guest.get("email"):
        return {"email": guest["email"]}
    raise ReceiptError("Нужен телефон или email гостя для чека")


def build_receipt(lines: list[dict[str, Any]], guest: dict[str, Any], expected_total: str) -> dict[str, Any]:
    catalog = menu.items()
    receipt_items = []
    for line in lines:
        item = catalog[line["item_id"]]
        receipt_items.append(
            {
                "description": line["title"],
                "amount": {"value": line["unit_price"], "currency": "RUB"},
                "vat_code": item.get("vat_code", 1),
                "quantity": line["qty"],
                "measure": "piece",
                "payment_subject": item.get("payment_subject", "commodity"),
                "payment_mode": "full_payment",
            }
        )
    if not receipt_items:
        raise ReceiptError("Пустой чек")
    total = sum(Decimal(i["amount"]["value"]) * i["quantity"] for i in receipt_items)
    if f"{total:.2f}" != expected_total:
        raise ReceiptError(f"Сумма чека {total:.2f} не совпадает с суммой операции {expected_total}")
    return {
        "customer": customer_of(guest),
        "items": receipt_items,
        "internet": True,
        "tax_system_code": menu.cafe()["tax_system_code"],
    }
