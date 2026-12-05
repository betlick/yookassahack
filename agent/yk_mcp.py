"""Клиент MCP-сервера ЮKassa (версия для хакатона).

Одна долгоживущая сессия на процесс. Каждый вызов пишется в logs/mcp.log
без персональных данных — эти строки потом идут в презентацию.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession

import config

log = logging.getLogger("mcp")

# Поля, которые не пишем в лог (персональные данные покупателя).
_PII_KEYS = {"customer", "email", "phone", "full_name", "inn"}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if k in _PII_KEYS else _scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


class YooKassaMCPError(RuntimeError):
    """Сервер вернул ошибку инструмента (например, неверные параметры)."""


class YooKassaMCP:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 20.0):
        self.url = url or config.YOOKASSA_MCP_URL
        self.token = token or config.YOOKASSA_MCP_TOKEN
        self.timeout = timeout
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._lock = asyncio.Lock()

    async def _open_streams(self, stack: AsyncExitStack):
        headers = {"Authorization": f"Bearer {self.token}"}
        try:  # mcp >= 1.24 / 2.x
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

            http = await stack.enter_async_context(create_mcp_http_client(headers=headers))
            streams = await stack.enter_async_context(streamable_http_client(self.url, http_client=http))
        except ImportError:  # старые версии SDK
            from mcp.client.streamable_http import streamablehttp_client

            streams = await stack.enter_async_context(streamablehttp_client(self.url, headers=headers))
        return streams[0], streams[1]

    async def connect(self) -> None:
        if self._session is not None:
            return
        if not self.token:
            raise RuntimeError("YOOKASSA_MCP_TOKEN не задан в .env")
        stack = AsyncExitStack()
        read, write = await self._open_streams(stack)
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._stack, self._session = stack, session

    async def close(self) -> None:
        if self._stack:
            await self._stack.aclose()
        self._stack, self._session = None, None

    async def list_tools(self) -> list[str]:
        await self.connect()
        tools = await self._session.list_tools()
        self._schemas = {t.name: (t.inputSchema or {}) for t in tools.tools}
        return [t.name for t in tools.tools]

    async def params_of(self, tool: str) -> set[str]:
        """Имена параметров инструмента из tools/list — чтобы не слать серверу лишнего."""
        if not getattr(self, "_schemas", None):
            await self.list_tools()
        return set(self._schemas.get(tool, {}).get("properties", {}))

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Вызвать инструмент и вернуть ответ как dict. Одна попытка переподключения при обрыве."""
        args = args or {}
        async with self._lock:
            started = time.monotonic()
            for attempt in (1, 2):
                try:
                    await self.connect()
                    result = await asyncio.wait_for(self._session.call_tool(tool, args), self.timeout)
                    break
                except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
                    await self.close()
                    if attempt == 2:
                        self._log(tool, args, "transport_error", started, str(exc))
                        raise
            data = _parse_result(result)
            status = "error" if getattr(result, "isError", False) else data.get("status", "ok")
            self._log(tool, args, status, started)
            if getattr(result, "isError", False):
                raise YooKassaMCPError(json.dumps(data, ensure_ascii=False)[:500])
            return data

    @staticmethod
    def _log(tool: str, args: dict, status: str, started: float, error: str = "") -> None:
        ms = int((time.monotonic() - started) * 1000)
        log.info(
            json.dumps(
                {"tool": tool, "args": _scrub(args), "status": status, "ms": ms, "error": error},
                ensure_ascii=False,
            )
        )


def _parse_result(result: Any) -> dict[str, Any]:
    """Достаём JSON из ответа MCP: structuredContent или первый текстовый блок."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else {"items": parsed}
            except json.JSONDecodeError:
                return {"text": text}
    return {}


# Общий экземпляр на процесс.
yk = YooKassaMCP()


async def _smoke() -> None:
    """python -m agent.yk_mcp — проверить подключение и список инструментов."""
    print(await yk.list_tools())
    await yk.close()


if __name__ == "__main__":
    asyncio.run(_smoke())
