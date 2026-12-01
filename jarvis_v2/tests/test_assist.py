import base64
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from aioesphomeapi import SupportsResponseType, UserServiceArgType

from jarvis.assist import AssistBridge, AssistError


class AssistTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.tool_dispatches = []
        self.sessions = 0
        self.stateless = False
        self.closed_sessions = []
        self.expire_on = None
        self.fault = ""
        self.tool_result = {"content": [{"type": "text", "text": '{"ok": true}'}]}
        self.device_id = "voice-id"
        self.mac = "12:23:34:45:56:67"
        self.key = base64.b64encode(b"k" * 32).decode()
        self.diagnostics_status = 200
        self.long_name = "script_" + "long" * 20
        app = web.Application()
        app.router.add_post("/core/api/mcp/assist", self.mcp)
        app.router.add_delete("/core/api/mcp/assist", self.end_mcp_session)
        app.router.add_get("/core/websocket", self.ha)
        app.router.add_get("/core/api/diagnostics/config_entry/entry-a", self.diagnostics)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.bridge = AssistBridge(self.http, "test-token", str(self.server.make_url("/core/api")))

    async def mcp(self, request):
        assert request.headers["Authorization"] == "Bearer test-token"
        body = await request.json()
        method, params = body["method"], body["params"]
        self.calls.append(method)
        headers = {}
        if method == "initialize":
            self.sessions += 1
            if not self.stateless:
                headers["Mcp-Session-Id"] = str(self.sessions)
            result = {"protocolVersion": "2025-06-18"}
        else:
            assert request.headers.get("Mcp-Session-Id") == (None if self.stateless else str(self.sessions))
            assert request.headers["MCP-Protocol-Version"] == "2025-06-18"
            if method == "notifications/initialized":
                return web.Response(status=202)
            assert params["_meta"] == {"io.home-assistant/device_id": self.device_id}
            if method == "tools/call":
                self.tool_dispatches.append(params)
            if method == self.expire_on:
                self.expire_on = None
                return web.Response(status=404)
            if method == "prompts/list":
                result = {"prompts": [{"name": "Device control"}]}
            elif method == "prompts/get":
                assert params["name"] == "Device control"
                result = {"messages": [{"role": "assistant", "content": {"type": "text", "text": "Kitchen."}}]}
            elif method == "tools/list":
                name = self.long_name if "cursor" in params else "HassTurnOn"
                result = {"tools": [{"name": name, "description": "Switch", "inputSchema": {"type": "object"}}]}
                if "cursor" not in params:
                    result["nextCursor"] = "second"
            elif method == "tools/call":
                result = self.tool_result
            else:
                raise AssertionError(method)
        envelope = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if self.fault == "id" and method == "tools/call":
            envelope["id"] += 100
        if self.fault == "method" and method == "tools/call":
            del envelope["result"]
            envelope["error"] = {"code": -32602, "message": "Invalid arguments"}
        return web.json_response(envelope, headers=headers)

    async def end_mcp_session(self, request):
        assert request.headers["Authorization"] == "Bearer test-token"
        assert request.headers["MCP-Protocol-Version"] == "2025-06-18"
        self.closed_sessions.append(request.headers["Mcp-Session-Id"])
        return web.Response(status=204)

    async def ha(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        assert await ws.receive_json() == {"type": "auth", "access_token": "test-token"}
        await ws.send_json({"type": "auth_ok"})
        async for message in ws:
            cmd = message.json()
            if cmd["type"] == "config/device_registry/list":
                pe = {"id": self.device_id, "name": "Factory name", "name_by_user": "My Voice",
                      "model": "Home Assistant Voice PE", "manufacturer": "Nabu Casa",
                      "connections": [["mac", self.mac.upper()]], "config_entries": ["entry-a"], "area_id": "kitchen"}
                result = [pe, {**pe, "model": "ESP32 dev board", "id": "other"},
                          {**pe, "config_entries": ["unrelated-entry"], "id": "not-esphome"}]
            elif cmd["type"] == "config_entries/get":
                assert cmd["domain"] == "esphome"
                result = [{"entry_id": "entry-a"}]
            else:
                assert cmd["type"] == "esphome/get_encryption_key" and cmd["entry_id"] == "entry-a"
                result = {"encryption_key": self.key}
            await ws.send_json({"id": cmd["id"], "type": "result", "success": True, "result": result})
        return ws

    async def diagnostics(self, request):
        assert request.headers["Authorization"] == "Bearer test-token"
        return web.json_response({"data": {"config": {"domain": "esphome", "entry_id": "entry-a",
                                  "data": {"host": "voice.local", "port": 6053}}}}, status=self.diagnostics_status)

    async def test_discovery_pagination_and_home_result(self):
        prompt, functions = await self.bridge.discover(self.device_id)
        self.assertEqual(prompt, "Kitchen.")
        self.assertEqual(functions[0], {"type": "function", "name": "HassTurnOn", "description": "Switch",
                                       "parameters": {"type": "object"}, "strict": False})
        alias = functions[1]["name"]
        self.assertLessEqual(len(alias), 64)
        self.assertEqual(await self.bridge.call(self.device_id, alias, {"name": "a"}), {"success": True, "result": {"ok": True}})
        self.assertEqual(self.tool_dispatches[0]["name"], self.long_name)
        for name, device_id in [("call_service", self.device_id), (alias, "unknown-device")]:
            self.assertFalse((await self.bridge.call(device_id, name, {}))["success"])
        self.assertEqual(len(self.tool_dispatches), 1)

    async def test_reinitialize_only_for_discovery(self):
        await self.bridge.discover(self.device_id)
        self.expire_on = "prompts/get"
        await self.bridge.discover(self.device_id)
        self.assertEqual(self.sessions, 2)
        self.expire_on = "tools/call"
        result = await self.bridge.call(self.device_id, "HassTurnOn", {})
        self.assertFalse(result["success"])
        self.assertEqual(result["outcome"], "unconfirmed")
        self.assertEqual(len(self.tool_dispatches), 1)
        self.assertEqual(self.sessions, 2)

    async def test_stateless_core_and_optional_stateful_shutdown(self):
        self.stateless = True
        await self.bridge.discover(self.device_id)
        self.assertTrue((await self.bridge.call(self.device_id, "HassTurnOn", {}))["success"])
        await self.bridge.close()
        self.assertEqual(self.closed_sessions, [])
        self.stateless = False
        await self.bridge.discover(self.device_id)
        await self.bridge.close()
        self.assertEqual(self.closed_sessions, ["2"])
        self.assertFalse((await self.bridge.call(self.device_id, "HassTurnOn", {}))["success"])

    async def test_timer_accepts_only_a_native_receipt(self):
        self.long_name = "intent__HassStartTimer"
        await self.bridge.discover(self.device_id)
        for value, confirmed in [
                ({"speech": {}, "response_type": "action_done", "data": {"success": [], "failed": []}}, True),
                ("Timer set", False), ({"success": True}, False), ({"response_type": "query_answer"}, False),
                ({"response_type": "error"}, False)]:
            with self.subTest(value=value):
                self.tool_result = {"content": [{"type": "text", "text": json.dumps(value)}]}
                receipt = await self.bridge.call(self.device_id, self.long_name, {"seconds": 10})
                self.assertEqual(receipt["success"], confirmed)

    async def test_only_the_core_timer_namespace_proves_device_capability(self):
        for name, expected in (("intent__HassStartTimer", True), ("assist__intent__HassCancelTimer", True),
                               ("script__HassStartTimer", False), ("other__intent__HassStartTimer", False),
                               ("HassStartTimer", False), ("intent__my_custom_timer", False)):
            with self.subTest(name=name):
                self.long_name = name
                self.assertEqual(await self.bridge.native_timers(self.device_id), [name] if expected else [])
        self.assertEqual(self.tool_dispatches, [])

    async def test_failures_are_reported(self):
        await self.bridge.discover(self.device_id)
        for self.fault in ["id", "method"]:
            self.assertFalse((await self.bridge.call(self.device_id, "HassTurnOn", {}))["success"])
        self.fault = ""
        for answer in [{"isError": True, "content": [{"type": "text", "text": "Room unknown"}]},
                       {"content": [{"type": "text", "text": json.dumps({"response_type": "error"})}]},
                       {"content": [{"type": "text", "text": json.dumps({"success": False})}]},
                       {"content": [{"type": "text", "text": json.dumps({"data": {"failed": ["lamp"]}})}]}]:
            self.tool_result = answer
            self.assertFalse((await self.bridge.call(self.device_id, "HassTurnOn", {}))["success"])

    async def test_pair_uses_correct_device_and_action(self):
        devices = await self.bridge.devices()
        self.assertEqual(devices, [{"id": self.device_id, "name": "My Voice", "area_id": "kitchen",
                                    "mac": self.mac, "entry_id": "entry-a"}])
        with patch("jarvis.assist.APIClient") as constructor:
            client = constructor.return_value = AsyncMock()
            client.device_info.return_value = SimpleNamespace(mac_address=self.mac)
            fields = [SimpleNamespace(name=key, type=UserServiceArgType.STRING) for key in ("ca_pem", "token", "endpoint")]
            service = SimpleNamespace(name="jarvis_pair", args=fields, supports_response=SupportsResponseType.STATUS)
            client.list_entities_services.return_value = ([], [service])
            client.execute_service.return_value = SimpleNamespace(success=True)
            params = {"endpoint": "wss://ha.local/device", "ca_pem": "TEST-CA", "token": "provisioning-token"}
            await self.bridge.pair(self.device_id, **params)
            constructor.assert_called_once_with("voice.local", 6053, noise_psk=self.key, client_info="Jarvis V2")
            client.execute_service.assert_awaited_once_with(service, params, return_response=False, timeout=10)
            client.device_info.return_value.mac_address = "aa:aa:aa:aa:aa:aa"
            with self.assertRaisesRegex(AssistError, "MAC"):
                await self.bridge.pair(self.device_id, **params)
            client.device_info.return_value.mac_address = self.mac
            service.args = fields[:-1]
            with self.assertRaisesRegex(AssistError, "pairing action"):
                await self.bridge.pair(self.device_id, **params)
            self.assertEqual(client.execute_service.await_count, 1)
            self.assertEqual(client.disconnect.await_count, 3)

    async def test_pair_requires_available_diagnostics_and_real_noise_key(self):
        with patch("jarvis.assist.APIClient") as constructor:
            self.diagnostics_status = 403
            with self.assertRaisesRegex(AssistError, "403"):
                await self.bridge.pair(self.device_id, "", "", "")
            self.diagnostics_status = 200
            self.key = base64.b64encode(bytes(32)).decode()
            with self.assertRaisesRegex(AssistError, "encryption key"):
                await self.bridge.pair(self.device_id, "", "", "")
            constructor.assert_not_called()
