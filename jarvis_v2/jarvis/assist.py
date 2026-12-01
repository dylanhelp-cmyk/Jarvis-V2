"""Home Assistant Assist tools and encrypted Voice PE provisioning."""

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import itertools
import json
import re

import aiohttp
from aioesphomeapi import APIClient, APIConnectionError, SupportsResponseType, UserServiceArgType
from yarl import URL


class AssistError(RuntimeError):
    """An error suitable for the app setup or diagnostics UI."""


class _ExpiredSession(AssistError):
    pass


@dataclass(frozen=True)
class _Session:
    version: str
    identifier: str | None


_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
_TIMEOUT = aiohttp.ClientTimeout(total=30)
TIMER_INTENTS = frozenset({
    "HassStartTimer", "HassCancelTimer", "HassCancelAllTimers", "HassIncreaseTimer",
    "HassDecreaseTimer", "HassPauseTimer", "HassUnpauseTimer", "HassTimerStatus",
})
# Core 2026.11.3's intent tool provider names each tool intent__<intent>.
# A MergedAPI name collision adds the Assist API's own ID as a second prefix.
# Match complete wire names; an arbitrary script or API can reuse the suffix.
TIMER_TOOLS = {prefix + intent: intent for prefix in ("intent__", "assist__intent__") for intent in TIMER_INTENTS}
_DEVICE_MODELS = {
    ("nabu casa", "home assistant voice pe"),
    ("jarvis", "voice_pe_testbench"),
}


def _mac(value: str) -> str:
    compact = value.replace(":", "").replace("-", "").lower()
    if not re.fullmatch("[0-9a-f]{12}", compact):
        return ""
    return ":".join(compact[i:i + 2] for i in range(0, 12, 2))


def _tool_name(name: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        return name
    short_name = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:51]
    return short_name + "_" + hashlib.sha256(name.encode()).hexdigest()[:12]


class AssistBridge:
    def __init__(self, session: aiohttp.ClientSession, supervisor_token: str,
                 core_base: str = "http://supervisor/core/api"):
        self._http = session
        self._token = supervisor_token
        self._base = URL(core_base.rstrip("/"))
        self._mcp = self._base / "mcp" / "assist"
        self._ids = itertools.count(1)
        self._session: _Session | None = None
        self._init_lock = asyncio.Lock()
        self._names: dict[str, dict[str, str]] = {}

    async def _post(self, method: str, params: dict, session: _Session | None = None,
                    *, notification: bool = False) -> tuple[dict, str | None]:
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            request["id"] = next(self._ids)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json, text/event-stream",
        }
        if session:
            headers["MCP-Protocol-Version"] = session.version
            if session.identifier:
                headers["Mcp-Session-Id"] = session.identifier
        try:
            async with self._http.post(self._mcp, headers=headers, json=request,
                                       allow_redirects=False, timeout=_TIMEOUT) as response:
                if response.status == 404 and session and session.identifier:
                    raise _ExpiredSession("Home Assistant's MCP session expired.")
                if response.status >= 300:
                    raise AssistError(f"Assist MCP returned HTTP {response.status}. Check Home Assistant's MCP setup.")
                if notification:
                    if response.status != 202:
                        raise AssistError("Assist did not accept the MCP initialization notification.")
                    return {}, None
                # HA's dedicated Assist endpoint returns a single JSON response per POST.
                envelope = await response.json()
                identifier = response.headers.get("Mcp-Session-Id")
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise AssistError("The Assist MCP response could not be verified.") from exc
        if (not isinstance(envelope, dict) or envelope.get("id") != request["id"]
                or envelope.get("jsonrpc") != "2.0"):
            raise AssistError("Home Assistant returned a mismatched MCP response.")
        if "error" in envelope:
            error = envelope["error"]
            message = error.get("message") if isinstance(error, dict) else None
            raise AssistError(f"Assist rejected {method}: {message or 'MCP error'}")
        if not isinstance(envelope.get("result"), dict):
            raise AssistError("Home Assistant returned an invalid MCP result.")
        return envelope["result"], identifier

    async def _initialize(self) -> _Session:
        async with self._init_lock:
            if self._session is None:
                result, identifier = await self._post("initialize", {
                    "protocolVersion": _VERSIONS[0], "capabilities": {},
                    "clientInfo": {"name": "jarvis-v2", "version": "1"},
                })
                version = result.get("protocolVersion")
                if version not in _VERSIONS:
                    raise AssistError("Home Assistant selected an unsupported MCP version.")
                session = _Session(version, identifier)
                await self._post("notifications/initialized", {}, session, notification=True)
                self._session = session
            return self._session

    async def close(self) -> None:
        """Release an optional server-side MCP session. HA Core normally runs statelessly."""
        async with self._init_lock:
            session, self._session = self._session, None
            self._names.clear()
            if session and session.identifier:
                headers = {"Authorization": f"Bearer {self._token}", "Mcp-Session-Id": session.identifier,
                           "MCP-Protocol-Version": session.version}
                try:
                    async with self._http.delete(self._mcp, headers=headers, allow_redirects=False,
                                                 timeout=aiohttp.ClientTimeout(total=3)):
                        pass
                except (aiohttp.ClientError, TimeoutError):
                    pass  # A crashed or restarted server may have already removed the session.

    async def _rpc(self, method: str, params: dict, device_id: str) -> dict:
        params = {**params, "_meta": {"io.home-assistant/device_id": device_id}}
        session = await self._initialize()
        try:
            result, _ = await self._post(method, params, session)
        except _ExpiredSession:
            if self._session is session:
                self._session = None
            if method == "tools/call":
                raise
            result, _ = await self._post(method, params, await self._initialize())
        return result

    async def _list(self, kind: str, device_id: str) -> list[dict]:
        items = []
        params = {}
        seen = set()
        while True:
            page = await self._rpc(f"{kind}/list", params, device_id)
            batch = page.get(kind)
            if not isinstance(batch, list) or not all(isinstance(x, dict) for x in batch):
                raise AssistError(f"Home Assistant returned an invalid list of {kind}.")
            items.extend(batch)
            cursor = page.get("nextCursor")
            if cursor is None:
                return items
            if not isinstance(cursor, str) or cursor in seen:
                raise AssistError(f"Home Assistant returned an invalid {kind} cursor.")
            seen.add(cursor)
            params = {"cursor": cursor}

    async def discover(self, device_id: str) -> tuple[str, list[dict]]:
        """Get the native Assist prompt and tool definitions in this satellite's context."""
        prompts, tools = await asyncio.gather(
            self._list("prompts", device_id), self._list("tools", device_id)
        )
        if len(prompts) != 1 or not isinstance(prompts[0].get("name"), str):
            raise AssistError("The Assist endpoint did not supply its device control prompt.")
        prompt = await self._rpc("prompts/get", {"name": prompts[0]["name"]}, device_id)
        prompt_text = "\n".join(
            msg["content"]["text"] for msg in prompt.get("messages", [])
            if isinstance(msg, dict) and isinstance(msg.get("content"), dict)
            and msg["content"].get("type") == "text" and isinstance(msg["content"].get("text"), str)
        )
        if not prompt_text:
            raise AssistError("Home Assistant returned an empty Assist prompt.")
        functions = []
        names = {}
        for tool in tools:
            name, schema = tool.get("name"), tool.get("inputSchema")
            if not isinstance(name, str) or not name or not isinstance(schema, dict):
                raise AssistError("An Assist tool definition is invalid.")
            alias = _tool_name(name)
            if alias in names:
                raise AssistError("Two Assist tools have the same function name.")
            names[alias] = name
            functions.append({"type": "function", "name": alias, "description": tool.get("description") or name,
                              "parameters": schema, "strict": False})
        self._names[device_id] = names
        return prompt_text, functions

    async def native_timers(self, device_id: str) -> list[str]:
        """List only Core's known native timer names from this satellite's actual tools/list."""
        tools = await self._list("tools", device_id)
        return sorted({name for item in tools if isinstance(name := item.get("name"), str) and name in TIMER_TOOLS})

    async def call(self, device_id: str, name: str, args: dict) -> dict:
        """Dispatch once to this device's discovered Assist tool. Preserve failed intent results."""
        original = self._names.get(device_id, {}).get(name)
        if not original or not isinstance(args, dict):
            return {"success": False, "error": "Unknown Assist tool or invalid arguments."}
        try:
            result = await self._rpc("tools/call", {"name": original, "arguments": args}, device_id)
        except AssistError as exc:
            return {"success": False, "error": str(exc), "outcome": "unconfirmed", "retry": False}
        content = result.get("content")
        if not isinstance(content, list) or not content:
            return {"success": False, "error": "Home Assistant supplied no tool result.", "outcome": "unconfirmed"}
        values = []
        failed = bool(result.get("isError"))
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str):
                return {"success": False, "error": "Home Assistant supplied an unsupported tool result."}
            try:
                value = json.loads(item["text"])
            except ValueError:
                value = item["text"]
            if isinstance(value, dict):
                data = value.get("data")
                failed |= bool(value.get("error") or value.get("success") is False or value.get("response_type") == "error"
                               or (isinstance(data, dict) and data.get("failed")))
            values.append(value)
        # Preserve strict receipts for legacy bare intent names too. Only fully
        # qualified names from the pinned Core provider advertise native support.
        intent = TIMER_TOOLS.get(original, original)
        if intent in TIMER_INTENTS and not failed:
            # HA's native timer handlers return an IntentResponse after the operation.
            # The successful start receipt may contain empty data.success and data.failed.
            types = ("action_done", "query_answer") if intent == "HassTimerStatus" else ("action_done",)
            if len(values) != 1 or not isinstance(values[0], dict) or values[0].get("response_type") not in types:
                return {"success": False, "outcome": "unconfirmed", "retry": False,
                        "error": "Home Assistant did not confirm the native timer operation. Do not repeat it."}
        return {"success": not failed, "result": values[0] if len(values) == 1 else values}

    async def _ws(self, *commands: dict) -> list:
        # Supervisor exposes /core/websocket, while direct Core exposes /api/websocket.
        base = self._base.parent if self._base.path.endswith("/core/api") else self._base
        url = (base / "websocket").with_scheme("wss" if base.scheme == "https" else "ws")
        try:
            async with asyncio.timeout(20), self._http.ws_connect(url) as ws:
                if (await ws.receive_json()).get("type") != "auth_required":
                    raise AssistError("Unexpected Home Assistant WebSocket greeting.")
                await ws.send_json({"type": "auth", "access_token": self._token})
                if (await ws.receive_json()).get("type") != "auth_ok":
                    raise AssistError("Home Assistant did not authorize the app.")
                results = []
                for number, cmd in enumerate(commands, start=1):
                    await ws.send_json({"id": number, **cmd})
                    reply = await ws.receive_json()
                    if reply.get("type") != "result" or reply.get("id") != number or not reply.get("success"):
                        raise AssistError(f"Home Assistant could not complete {cmd['type']}. Check the app's Core API access.")
                    results.append(reply["result"])
                return results
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            raise AssistError("The app could not read Home Assistant's registry or device setup.") from exc

    async def devices(self) -> list[dict]:
        registry, entries = await self._ws({"type": "config/device_registry/list"},
                                           {"type": "config_entries/get", "domain": "esphome"})
        esphome_entries = {entry["entry_id"] for entry in entries if not entry.get("disabled_by")}
        devices = []
        for device in registry:
            model = (str(device.get("manufacturer")).lower(), str(device.get("model")).lower())
            if model not in _DEVICE_MODELS or device.get("disabled_by"):
                continue
            matched = esphome_entries.intersection(device.get("config_entries", []))
            macs = {_mac(address) for kind, address in device.get("connections", []) if kind == "mac"}
            macs.discard("")
            if len(matched) == 1 and len(macs) == 1:
                devices.append({"id": device["id"], "name": device.get("name_by_user") or device.get("name"),
                                "mac": macs.pop(), "entry_id": matched.pop(), "area_id": device.get("area_id")})
        return devices

    async def pair(self, device_id: str, endpoint: str, ca_pem: str, token: str) -> None:
        """Provision the selected PE directly over authenticated ESPHome Noise."""
        device = next((d for d in await self.devices() if d["id"] == device_id), None)
        if device is None:
            raise AssistError("The selected device is not a registered Voice PE.")
        entry_id = device["entry_id"]
        try:
            async with self._http.get(self._base / "diagnostics" / "config_entry" / entry_id,
                                      headers={"Authorization": f"Bearer {self._token}"},
                                      allow_redirects=False, timeout=_TIMEOUT) as response:
                if response.status != 200:
                    raise AssistError(f"ESPHome device diagnostics unavailable (HTTP {response.status}). Check Core API access.")
                config = (await response.json(content_type=None))["data"]["config"]
                if config["domain"] != "esphome" or config["entry_id"] != entry_id:
                    raise AssistError("Home Assistant returned a different device configuration.")
                host, port = config["data"]["host"], int(config["data"].get("port", 6053))
                if not isinstance(host, str) or not host or not 0 < port < 65536:
                    raise ValueError("invalid device address")
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            raise AssistError("Could not read the ESPHome device address from Home Assistant.") from exc
        key_result, = await self._ws({"type": "esphome/get_encryption_key", "entry_id": entry_id})
        key = key_result.get("encryption_key") if isinstance(key_result, dict) else None
        try:
            if not key or len(key_bytes := base64.b64decode(key, validate=True)) != 32 or not any(key_bytes):
                raise ValueError("missing or invalid Noise key")
        except (ValueError, TypeError) as exc:
            raise AssistError("Configure a device-specific ESPHome API encryption key before pairing.") from exc
        client = APIClient(host, port, noise_psk=key, client_info="Jarvis V2")
        try:
            async with asyncio.timeout(30):
                await client.connect(login=True, log_errors=False)
                if _mac((await client.device_info()).mac_address) != device["mac"]:
                    raise AssistError("The connected ESPHome device has a different MAC address.")
                _, services = await client.list_entities_services()
                candidates = [s for s in services if s.name == "jarvis_pair"]
                fields = {"endpoint", "ca_pem", "token"}
                if (len(candidates) != 1 or len(candidates[0].args) != len(fields)
                        or {a.name for a in candidates[0].args if a.type == UserServiceArgType.STRING} != fields):
                    raise AssistError("The Voice PE does not advertise the Jarvis V2 pairing action. Check its firmware.")
                service = candidates[0]
                want_response = None
                if service.supports_response and service.supports_response != SupportsResponseType.NONE:
                    want_response = service.supports_response == SupportsResponseType.ONLY
                result = await client.execute_service(service, {"endpoint": endpoint, "ca_pem": ca_pem, "token": token},
                                                      return_response=want_response, timeout=10)
                if want_response is not None and (result is None or not result.success):
                    raise AssistError("The Voice PE rejected the pairing settings.")
        except (APIConnectionError, OSError, ValueError, TimeoutError):
            raise AssistError("The encrypted ESPHome pairing request could not be confirmed.") from None
        finally:
            await client.disconnect()
