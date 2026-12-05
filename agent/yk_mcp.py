import asyncio
import json
import logging
from contextlib import asynccontextmanager
from time import monotonic

import config


logger = logging.getLogger("mcp")


class YooKassaMCPError(RuntimeError):
    pass


class YooKassaMCP:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 20):
        self._token = (token if token is not None else config.YOOKASSA_MCP_TOKEN).strip()
        self._url = url or config.YOOKASSA_MCP_URL
        self._timeout = timeout
        self._schemas = {}

    @asynccontextmanager
    async def _session(self):
        if not self._token:
            raise YooKassaMCPError("YOOKASSA_MCP_TOKEN не задан в .env")
        try:
            import httpx
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
        except ModuleNotFoundError:
            raise YooKassaMCPError("Установи зависимости: python -m pip install -r requirements.txt") from None

        headers = {"Authorization": f"Bearer {self._token}"}
        async with httpx.AsyncClient(headers=headers, timeout=self._timeout) as http:
            async with streamable_http_client(self._url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def list_tools(self) -> list[str]:
        return list(await self.tool_schemas())

    async def params_of(self, tool: str) -> set[str]:
        schemas = self._schemas or await self.tool_schemas()
        if tool not in schemas:
            raise YooKassaMCPError(f"{tool}: инструмент отсутствует на сервере")
        return set(schemas[tool].get("properties", {}))

    async def tool_schemas(self) -> dict[str, dict]:
        try:
            async with asyncio.timeout(self._timeout), self._session() as session:
                self._schemas = await self._discover(session)
                return self._schemas
        except YooKassaMCPError:
            raise
        except Exception as exc:
            raise YooKassaMCPError(f"tools/list: {type(exc).__name__}") from None

    @staticmethod
    async def _discover(session) -> dict[str, dict]:
        from mcp.types import PaginatedRequestParams

        tools = {}
        result = await session.list_tools()
        while True:
            tools.update({tool.name: tool.inputSchema for tool in result.tools})
            if not result.nextCursor:
                return tools
            result = await session.list_tools(
                params=PaginatedRequestParams(cursor=result.nextCursor),
            )

    async def call(self, tool: str, args: dict | None = None) -> dict:
        started = monotonic()
        try:
            async with asyncio.timeout(self._timeout), self._session() as session:
                # Discover output schemas before sending a payment operation.
                self._schemas = await self._discover(session)
                if tool not in self._schemas:
                    raise YooKassaMCPError(f"{tool}: инструмент отсутствует на сервере")
                result = await session.call_tool(tool, args or {})
                if result.isError:
                    raise YooKassaMCPError(f"{tool}: MCP вернул ошибку")
                if isinstance(result.structuredContent, dict):
                    data = result.structuredContent
                else:
                    blocks = [block.text for block in result.content if block.type == "text"]
                    data = json.loads(blocks[0]) if len(blocks) == 1 else None
                if not isinstance(data, dict):
                    raise YooKassaMCPError(f"{tool}: ожидался JSON-объект")
        except Exception as exc:
            logger.warning("%s failed in %.2fs", tool, monotonic() - started)
            if isinstance(exc, YooKassaMCPError):
                raise
            raise YooKassaMCPError(f"{tool}: {type(exc).__name__}") from None
        logger.info("%s %s %.2fs", tool, data.get("status", "ok"), monotonic() - started)
        return data


yk = YooKassaMCP()


async def _smoke() -> None:
    print(json.dumps(await yk.tool_schemas(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        asyncio.run(_smoke())
    except YooKassaMCPError as exc:
        raise SystemExit(str(exc)) from None
