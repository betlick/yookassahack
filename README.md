# Кофе без очереди — ИИ-бариста в Telegram с оплатой через ЮKassa

Гость пишет боту обычным текстом: «капучино на овсяном и круассан к 9:15». ИИ-агент собирает заказ по меню, создаёт платёж с чеком через MCP ЮKassa и после оплаты передаёт заказ бариста. Постоянный гость заказывает «как обычно» в одно касание сохранённой картой, а отмены и отсутствующие позиции агент возвращает сам.

Хакатон ЮKassa, трек 2.

## Как это работает

```
Гость (Telegram) ──► ИИ-агент (LLM + инструменты) ──► MCP ЮKassa  https://mcp.yookassa.ru/hackathon
        ▲                    │                              create_payment · get_payment · get_payments_list
        │                    ├─ меню и корзина (код)         create_refund · get_refunds_list · get_receipts
        │                    └─ чек 54-ФЗ из корзины (код)
        │
   поллер статусов ── succeeded ──► чат бариста
```

**Модель решает, что заказать; суммы и чек считает код.** У модели нет прямого доступа к `create_payment` и `create_refund` — только к инструментам корзины (`add_item`, `set_pickup_time`, `ready_to_pay`…). Оплату и возврат запускает гость или бариста кнопкой.

| Сценарий | Вызовы MCP ЮKassa |
| --- | --- |
| Оплата заказа | `create_payment` (с `receipt`) → `get_payment` до `succeeded` |
| Запомнить карту | `create_payment` с `save_payment_method: optional` → `payment_method_id` из `get_payment` |
| «Как обычно» | `create_payment` с `payment_method_id` и `receipt` |
| Отмена / нет позиции | `get_payment` → `get_refunds_list` (остаток) → `create_refund` с чеком возврата |
| Чек для гостя | `get_receipts` по `payment_id` |
| Отчёт владельцу | `get_payments_list`, `get_refunds_list` |
| Защита от дублей | `get_payments_list` по `order_id` перед повторным созданием |

## Структура

```
agent/          ИИ-агент и работа с ЮKassa (участник 1)
  yk_mcp.py       клиент MCP, лог вызовов в logs/mcp.log без персональных данных
  menu.py         меню, цены, время выдачи
  receipt.py      объект receipt для 54-ФЗ
  payments.py     pay_order, charge_usual, refund_order, receipts_text
  tools.py        инструменты гостевого агента
  llm.py          цикл агента гостя и агент владельца
  poller.py       проверка оплаты (в MCP нет вебхуков)
  __init__.py     публичный интерфейс для бота
bot/main.py     бот на aiogram 3 (участник 2)
data/menu.json  меню кофейни (капитан)
db.py           SQLite: гости, заказы, возвраты
config.py       настройки из .env
tests/          тесты без сети
```

## Запуск

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # заполнить токены
python -m agent.yk_mcp        # проверка: список инструментов MCP
pytest                        # тесты меню и чека
python -m bot.main            # бот
```

Docker: `docker build -t kassahak . && docker run --env-file .env -v kassahak-data:/data kassahak`

## Подключить свою кофейню

1. Заменить `data/menu.json` своим меню: позиции, цены, опции, `vat_code`, `tax_system_code`, часы работы.
2. Указать в `.env` MCP-токен своего магазина ЮKassa, токен своего бота и id чата бариста.

## Безопасность

- Токены только в `.env`, файл не попадает в git.
- Перед любым списанием гость видит состав и сумму и подтверждает кнопкой.
- Сумма чека всегда равна сумме операции, сумма возвратов не больше суммы платежа.
- Заказ уходит бариста только после статуса `succeeded`, ссылка на оплату — ещё не оплата.

## Команда

- Участник 1 — ИИ-агент и интеграция с ЮKassa
- Участник 2 — бот, база, деплой
- Участник 3 — капитан: продукт, тесты, презентация
