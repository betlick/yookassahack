"""Сборка объекта receipt (54-ФЗ) из корзины. В тестовом магазине хакатона чеки включены,
поэтому receipt обязателен в каждом create_payment и create_refund."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from agent import menu


class ReceiptError(ValueError):
    pass


def customer_of(guest: dict[str, Any]) -> dict[str, str]:
    if phone := (guest.get("phone") or "").strip():
        phone = re.sub(r"[()\s+-]", "", phone)
        if re.fullmatch(r"[1-9][0-9]{6,14}", phone):
            return {"phone": phone}
    if email := (guest.get("email") or "").strip():
        if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            return {"email": email}
    raise ReceiptError("Нужен корректный телефон или email гостя для чека")


def build_receipt(lines: list[dict[str, Any]], guest: dict[str, Any], expected_total: str) -> dict[str, Any]:
    if not 1 <= len(lines) <= 100:
        raise ReceiptError("В чеке должно быть от 1 до 100 строк")
    catalog = menu.items()
    receipt_items = []
    total = Decimal(0)
    for line in lines:
        item = catalog.get(line["item_id"])
        if item is None:
            raise ReceiptError("Позиции чека нет в меню")
        quantity = line["qty"]
        if type(quantity) is not int or quantity < 1:
            raise ReceiptError("Количество должно быть положительным целым")
        try:
            unit_price = Decimal(line["unit_price"])
        except (InvalidOperation, TypeError):
            raise ReceiptError("Некорректная цена позиции") from None
        if not unit_price.is_finite() or unit_price < 0 or unit_price * 100 % 1:
            raise ReceiptError("Цена позиции должна быть точной до копейки")
        total += unit_price * quantity
        receipt_items.append(
            {
                "description": line["title"],
                "amount": {"value": f"{unit_price:.2f}", "currency": "RUB"},
                "vat_code": item.get("vat_code", 1),
                "quantity": line["qty"],
                "measure": "piece",
                "payment_subject": item.get("payment_subject", "commodity"),
                "payment_mode": "full_payment",
            }
        )
    if total <= 0 or f"{total:.2f}" != expected_total:
        raise ReceiptError(f"Сумма чека {total:.2f} не совпадает с суммой операции {expected_total}")
    return {
        "customer": customer_of(guest),
        "items": receipt_items,
        "internet": True,
        "tax_system_code": menu.cafe()["tax_system_code"],
    }
