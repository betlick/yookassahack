"""Инструменты гостевого ИИ-агента. Модель выбирает позиции и время,
а цены, корзину и платёж считает код. Прямого доступа к create_payment / create_refund у модели нет."""
from __future__ import annotations

import json
from typing import Any

import db
from agent import menu

# Описание инструментов в формате function calling (OpenAI-совместимый API).
GUEST_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "add_item",
            "description": "Добавить позицию из меню в корзину гостя.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "id позиции из меню"},
                    "qty": {"type": "integer", "minimum": 1, "maximum": 20},
                    "options": {
                        "type": "object",
                        "description": "Выбранные опции, например {\"milk\": \"овсяное\"}",
                        "additionalProperties": {"type": "string"},
                    },
                },
                "required": ["item_id", "qty"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_item",
            "description": "Убрать позицию из корзины по её номеру в корзине (с 1).",
            "parameters": {
                "type": "object",
                "properties": {"line_no": {"type": "integer", "minimum": 1}},
                "required": ["line_no"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_pickup_time",
            "description": "Задать время выдачи заказа по Москве, формат ЧЧ:ММ.",
            "parameters": {
                "type": "object",
                "properties": {"time": {"type": "string", "pattern": "^\\d{1,2}:\\d{2}$"}},
                "required": ["time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_cart",
            "description": "Показать текущую корзину, сумму и время выдачи.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ready_to_pay",
            "description": "Гость подтвердил состав и время — показать кнопку оплаты. Вызывать только после явного согласия гостя.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "order_status",
            "description": "Статус последнего оплаченного заказа гостя.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_cancel",
            "description": "Гость хочет отменить последний оплаченный заказ — показать кнопку отмены с возвратом.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def cart_view(order: dict[str, Any]) -> dict[str, Any]:
    return {
        "order_id": order["id"],
        "lines": [
            {"no": n, "title": l["title"], "qty": l["qty"], "price": l["unit_price"]}
            for n, l in enumerate(order["items"], 1)
        ],
        "total": order["total"],
        "pickup_time": order["pickup_time"][11:16] if order["pickup_time"] else None,
    }


def run_guest_tool(tg_id: int, name: str, args: dict[str, Any], actions: list[dict]) -> str:
    """Выполнить инструмент. actions — кнопки для бота (оплата, отмена), их показывает бот."""
    order = db.get_draft(tg_id)
    try:
        if name == "add_item":
            line = menu.make_line(args["item_id"], int(args.get("qty", 1)), args.get("options"))
            items = order["items"] + [line]
            db.save_cart(order["id"], items, menu.cart_total(items), order["pickup_time"])
        elif name == "remove_item":
            items = list(order["items"])
            items.pop(int(args["line_no"]) - 1)
            db.save_cart(order["id"], items, menu.cart_total(items), order["pickup_time"])
        elif name == "set_pickup_time":
            db.save_cart(order["id"], order["items"], order["total"], menu.parse_pickup(args["time"]))
        elif name == "ready_to_pay":
            fresh = db.get_draft(tg_id)
            if not fresh["items"]:
                return json.dumps({"error": "Корзина пуста"}, ensure_ascii=False)
            if not fresh["pickup_time"]:
                return json.dumps({"error": "Сначала уточни время выдачи"}, ensure_ascii=False)
            actions.append({"type": "pay", "order_id": fresh["id"], "total": fresh["total"]})
            return json.dumps({"ok": True, "note": "Кнопка оплаты показана гостю"}, ensure_ascii=False)
        elif name == "order_status":
            last = db.last_active_order(tg_id)
            return json.dumps(
                {"order_id": last["id"], "status": last["status"]} if last else {"status": "нет заказов"},
                ensure_ascii=False,
            )
        elif name == "request_cancel":
            last = db.last_active_order(tg_id)
            if not last or last["status"] != "paid":
                return json.dumps({"error": "Отменить можно только оплаченный заказ до начала приготовления"}, ensure_ascii=False)
            actions.append({"type": "cancel", "order_id": last["id"]})
            return json.dumps({"ok": True, "note": "Кнопка отмены показана гостю"}, ensure_ascii=False)
        elif name != "show_cart":
            return json.dumps({"error": f"Неизвестный инструмент {name}"}, ensure_ascii=False)
    except (menu.MenuError, IndexError, KeyError, ValueError) as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)
    return json.dumps(cart_view(db.get_draft(tg_id)), ensure_ascii=False)
