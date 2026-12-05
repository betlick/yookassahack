import json
import unittest
from unittest.mock import patch

from agent.yk_mcp import YooKassaMCP

try:
    import httpx
    import mcp
except ImportError:
    httpx = None


@unittest.skipIf(httpx is None, "Install the MCP dependencies to test the transport")
class MCPTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_initialize_list_and_call(self):
        requests = []

        def respond(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fake-token")
            message = json.loads(request.content)
            method = message["method"]
            requests.append(method)
            if method == "notifications/initialized":
                return httpx.Response(202)
            result = {
                "initialize": {
                    "protocolVersion": message.get("params", {}).get("protocolVersion"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "local-mcp", "version": "1"},
                },
                "tools/list": {
                    "tools": [{"name": "get_payment", "inputSchema": {"type": "object"}}],
                },
                "tools/call": {
                    "content": [{"type": "text", "text": '{"id":"test-payment"}'}],
                    "isError": False,
                },
            }[method]
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": message["id"], "result": result,
            })

        client = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        with patch("httpx.AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)):
            yookassa = YooKassaMCP(token="fake-token")
            self.assertEqual(await yookassa.tool_schemas(), {"get_payment": {"type": "object"}})
            result = await yookassa.call("get_payment", {"id": "test-payment"})
        self.assertEqual(result["id"], "test-payment")
        self.assertEqual(requests, [
            "initialize", "notifications/initialized", "tools/list",
            "initialize", "notifications/initialized", "tools/list", "tools/call",
        ])
