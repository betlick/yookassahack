"""Настройки из .env. Секреты только здесь, в коде их нет."""
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")
BARISTA_CHAT_ID = int(os.getenv("BARISTA_CHAT_ID") or 0)
OWNER_TG_IDS = {int(x) for x in os.getenv("OWNER_TG_IDS", "").replace(" ", "").split(",") if x}

YOOKASSA_MCP_URL = os.getenv("YOOKASSA_MCP_URL", "https://mcp.yookassa.ru/hackathon")
YOOKASSA_MCP_TOKEN = os.getenv("YOOKASSA_MCP_TOKEN", "")

# Любая модель с OpenAI-совместимым API и вызовом инструментов.
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or None
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")

DB_PATH = Path(os.getenv("DB_PATH", ROOT / "bot.db"))
MENU_PATH = ROOT / "data" / "menu.json"
LOG_DIR = ROOT / "logs"

PAYMENT_TTL_MINUTES = 15   # неоплаченный заказ сгорает через 15 минут
POLL_INTERVAL_SECONDS = 5  # как часто проверяем статус оплаты

RETURN_URL = f"https://t.me/{BOT_USERNAME}" if BOT_USERNAME else "https://t.me"


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    mcp_handler = logging.FileHandler(LOG_DIR / "mcp.log", encoding="utf-8")
    mcp_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logging.getLogger("mcp").addHandler(mcp_handler)
