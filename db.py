"""SQLite: гости, заказы, возвраты. Простые синхронные функции — нагрузка у кофейни маленькая."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS guests (
    tg_id INTEGER PRIMARY KEY,
    name TEXT,
    phone TEXT,
    email TEXT,
    payment_method_id TEXT,
    usual_order_json TEXT,
    card_consent_at TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id INTEGER NOT NULL REFERENCES guests(tg_id),
    items_json TEXT NOT NULL DEFAULT '[]',
    total TEXT NOT NULL DEFAULT '0.00',
    pickup_time TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    payment_id TEXT UNIQUE,
    save_card INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    paid_at TEXT
);
CREATE INDEX IF NOT EXISTS orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS orders_tg ON orders(tg_id, status);
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    refund_id TEXT UNIQUE,
    amount TEXT NOT NULL,
    items_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# Статусы заказа: draft → awaiting_payment → paid → preparing → ready → done
# Побочные: expired, canceled, refunded, partially_refunded


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init() -> None:
    with _conn() as c:
        c.executescript(SCHEMA)


def _order(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    d["items"] = json.loads(d.pop("items_json"))
    return d


# --- гости -----------------------------------------------------------------

def get_or_create_guest(tg_id: int, name: str = "") -> dict[str, Any]:
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO guests(tg_id, name) VALUES (?, ?)", (tg_id, name))
        return dict(c.execute("SELECT * FROM guests WHERE tg_id = ?", (tg_id,)).fetchone())


def update_guest(tg_id: int, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _conn() as c:
        c.execute(f"UPDATE guests SET {cols} WHERE tg_id = ?", (*fields.values(), tg_id))


# --- заказы ----------------------------------------------------------------

def get_draft(tg_id: int) -> dict[str, Any]:
    """Текущая корзина гостя (заказ в статусе draft). Создаётся при первом обращении."""
    with _conn() as c:
        c.execute("INSERT OR IGNORE INTO guests(tg_id) VALUES (?)", (tg_id,))
        row = c.execute(
            "SELECT * FROM orders WHERE tg_id = ? AND status = 'draft' ORDER BY id DESC LIMIT 1", (tg_id,)
        ).fetchone()
        if row is None:
            c.execute("INSERT INTO orders(tg_id, created_at) VALUES (?, ?)", (tg_id, now()))
            row = c.execute("SELECT * FROM orders WHERE id = last_insert_rowid()").fetchone()
        return _order(row)


def save_cart(order_id: int, items: list[dict], total: str, pickup_time: str | None) -> None:
    with _conn() as c:
        c.execute(
            "UPDATE orders SET items_json = ?, total = ?, pickup_time = ? WHERE id = ? AND status = 'draft'",
            (json.dumps(items, ensure_ascii=False), total, pickup_time, order_id),
        )


def get_order(order_id: int) -> dict[str, Any] | None:
    with _conn() as c:
        return _order(c.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone())


def last_active_order(tg_id: int) -> dict[str, Any] | None:
    with _conn() as c:
        return _order(
            c.execute(
                "SELECT * FROM orders WHERE tg_id = ? AND status != 'draft' ORDER BY id DESC LIMIT 1", (tg_id,)
            ).fetchone()
        )


def orders_by_status(*statuses: str) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in statuses)
    with _conn() as c:
        rows = c.execute(f"SELECT * FROM orders WHERE status IN ({marks}) ORDER BY id", statuses).fetchall()
        return [_order(r) for r in rows]


def reserve_payment(order: dict[str, Any], save_card: bool) -> bool:
    """Резервирует оплату для неизменённой корзины, если у гостя нет другого ожидания."""
    with _conn() as c:
        return c.execute(
            """
            UPDATE orders
               SET status = 'awaiting_payment', save_card = ?
             WHERE id = ? AND tg_id = ? AND status = 'draft' AND payment_id IS NULL
               AND total = ? AND pickup_time IS ? AND json(items_json) = json(?)
               AND NOT EXISTS (
                   SELECT 1 FROM orders AS active
                    WHERE active.tg_id = ? AND active.status = 'awaiting_payment'
               )
            """,
            (int(save_card), order["id"], order["tg_id"], order["total"],
             order["pickup_time"], json.dumps(order["items"], ensure_ascii=False), order["tg_id"]),
        ).rowcount == 1


def set_status(order_id: int, status: str, expected: tuple[str, ...] | None = None, **fields: Any) -> bool:
    """Смена статуса. expected — из каких статусов разрешён переход (защита от гонок)."""
    sets = ", ".join(["status = ?"] + [f"{k} = ?" for k in fields])
    params: list[Any] = [status, *fields.values(), order_id]
    sql = f"UPDATE orders SET {sets} WHERE id = ?"
    if expected:
        sql += f" AND status IN ({','.join('?' for _ in expected)})"
        params += list(expected)
    with _conn() as c:
        return c.execute(sql, params).rowcount == 1


# --- возвраты --------------------------------------------------------------

REFUNDABLE_ORDER_STATES = ("paid", "preparing", "ready", "partially_refunded")


def _apply_confirmed_refunds(conn: sqlite3.Connection, order_id: int, confirmed: Decimal) -> None:
    if confirmed <= 0:
        return
    order = conn.execute("SELECT total FROM orders WHERE id = ?", (order_id,)).fetchone()
    status = "refunded" if confirmed >= Decimal(order["total"]) else "partially_refunded"
    conn.execute(
        """UPDATE orders SET status = ? WHERE id = ?
           AND status IN ('paid', 'preparing', 'ready', 'partially_refunded')""",
        (status, order_id),
    )


def add_refund(
    order_id: int, refund_id: str, amount: str, items: list[dict], status: str, confirmed: Decimal,
) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO refunds(order_id, refund_id, amount, items_json, status, created_at) VALUES (?,?,?,?,?,?)",
            (order_id, refund_id, amount, json.dumps(items, ensure_ascii=False), status, now()),
        )
        _apply_confirmed_refunds(c, order_id, confirmed)


def orders_with_pending_refunds() -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute(
            """SELECT DISTINCT orders.id, orders.payment_id
               FROM orders JOIN refunds ON refunds.order_id = orders.id
               WHERE refunds.status = 'pending' AND orders.payment_id IS NOT NULL"""
        ).fetchall()
        return [dict(row) for row in rows]


def reconcile_refunds(order_id: int, statuses: dict[str, str], confirmed: Decimal) -> None:
    with _conn() as c:
        c.executemany(
            """UPDATE refunds SET status = ?
               WHERE order_id = ? AND refund_id = ? AND status = 'pending'""",
            [(status, order_id, refund_id) for refund_id, status in statuses.items()],
        )
        _apply_confirmed_refunds(c, order_id, confirmed)


def refunds_for(order_id: int) -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM refunds WHERE order_id = ?", (order_id,)).fetchall()
        return [dict(r) for r in rows]
