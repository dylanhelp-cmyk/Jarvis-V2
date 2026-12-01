"""HA Ingress UI and an isolated device-only TLS listener."""

import asyncio
import contextlib
import hashlib
import ipaddress
import os
import secrets
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from .assist import AssistBridge
from .device import DeviceHub, normalized_mac
from .live import render_greeting
from .storage import Store, VOICES, checked_host, checked_settings

STATIC = Path(__file__).with_name("static")


class App:
    def __init__(self, store, assist, render=render_greeting):
        self.store = store
        self.assist = assist
        self.hub = DeviceHub(store, assist)
        self.render = render
        self.render_task = None
        self.pair_lock = asyncio.Lock()
        self.tls = store.tls(store.data["host"])

    def state(self):
        values = self.store.data
        settings = {k: v for k, v in values["settings"].items() if k != "api_key"}
        peer = self.hub.peer
        cache = values["cache"]
        return {"settings": settings, "voices": VOICES, "has_key": bool(values["settings"]["api_key"]),
                "host": values["host"], "paired": [v["name"] for v in values["devices"].values()],
                "device": values["devices"].get(peer.device_id, {}).get("name") if peer else None,
                "device_volume": peer.device_volume if peer else None,
                "active": bool(peer and peer.sid), "cache": cache,
                "cache_loaded": bool(peer and peer.cached and peer.cached == cache.get("sha256")),
                "rendering": bool(self.render_task and not self.render_task.done()),
                "render_error": self.hub.render_error, "diagnostics": self.hub.diagnostics}

    def start_render(self):
        if self.render_task and not self.render_task.done():
            return
        if not self.store.data["settings"]["api_key"]:
            raise ValueError("Save an OpenAI project key first")
        self.hub.render_error = ""
        self.render_task = asyncio.create_task(self._update_audio())

    async def _update_audio(self):
        while True:
            target = self.store.data["settings"].copy()
            current = self.store.data["cache"]
            if (all(current.get(k) == target[k] for k in ("voice", "greeting"))
                    and self.store.audio()):
                return
            try:
                pcm = await self.render(target)
                now = self.store.data["settings"]
                if any(target[k] != now[k] for k in ("api_key", "voice", "greeting")):
                    continue
                self.store.save_audio(target, pcm)
                if self.hub.peer:
                    await self.hub.peer.sync_cache()
                return
            except Exception as exc:
                self.hub.render_error = str(exc).replace(target["api_key"], "[redacted]")[:240]
                return

    async def settings(self, request):
        changes = await request.json()
        old = self.store.data["settings"]
        updated = checked_settings(old, changes)
        self.store.data["settings"] = updated
        boost_changed = old["voice_boost_db"] != updated["voice_boost_db"]
        if boost_changed:
            self.store.relevel_greeting()
        self.store.save()
        fields = [key for key in ("volume", "mic_gain") if key in changes]
        if self.hub.peer and fields:
            await self.hub.peer.configure(fields)
        if self.hub.peer and boost_changed:
            await self.hub.peer.sync_cache()
        if updated["api_key"] and any(old[k] != updated[k] for k in ("api_key", "voice", "greeting")):
            self.start_render()
        return web.json_response(self.state())

    async def pair(self, request):
        async with self.pair_lock:
            body = await request.json()
            host = checked_host(body.get("host", ""))
            device_id = body.get("device_id")
            devices = await self.assist.devices()
            device = next((d for d in devices if d["id"] == device_id), None)
            if not device:
                raise ValueError("Select the USB-flashed Voice PE from Home Assistant")
            mac = normalized_mac(device["mac"])
            try:
                is_v6 = ipaddress.ip_address(host).version == 6
            except ValueError:
                is_v6 = False
            port = body.get("port", 8765)
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("Invalid audio port")
            endpoint = f"wss://{'[' + host + ']' if is_v6 else host}:{port}/device"
            if self.store.data["host"] != host:
                self.store.tls(host, self.tls)
            token = secrets.token_urlsafe(32)
            record = self.store.data["devices"].setdefault(device_id, {})
            record.update(name=device["name"], mac=mac,
                          pending_hash=hashlib.sha256(token.encode()).hexdigest(), pending_until=time.time() + 300)
            self.store.data["host"] = host
            self.store.save()
            ca = (self.store.root / "ca.pem").read_text("ascii")
            await self.assist.pair(device_id, endpoint, ca, token)
        return web.json_response({"message": "Pairing sent. Waiting for the device to connect."})

    def ingress(self, trusted="172.30.32.2"):
        @web.middleware
        async def guard(request, handler):
            if request.remote != trusted:
                raise web.HTTPForbidden()
            if request.method == "POST" and (
                    request.headers.get("X-Jarvis-UI") != "1" or request.content_type != "application/json"):
                raise web.HTTPForbidden()
            try:
                response = await handler(request)
            except (ValueError, KeyError, TypeError) as exc:
                return web.json_response({"error": str(exc)[:200]}, status=400)
            except (aiohttp.ClientError, RuntimeError, TimeoutError, OSError) as exc:
                return web.json_response({"error": str(exc)[:200] or "The local service timed out"}, status=502)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        async def state(request):
            return web.json_response(self.state())
        async def devices(request):
            return web.json_response(await self.assist.devices())
        async def native_timers(request):
            peer = self.hub.peer
            if peer is None:
                return web.json_response({"error": "No paired Voice PE is connected."}, status=409)
            return web.json_response({"tools": await self.assist.native_timers(peer.device_id)})
        async def regenerate(request):
            self.start_render()
            return web.json_response(self.state())
        async def index(request):
            return web.FileResponse(STATIC / "index.html")
        app = web.Application(middlewares=[guard], client_max_size=16384)
        app.add_routes([web.get("/", index), web.get("/api/state", state), web.get("/api/devices", devices),
                        web.get("/api/native-timers", native_timers),
                        web.post("/api/settings", self.settings), web.post("/api/pair", self.pair),
                        web.post("/api/greeting", regenerate), web.static("/assets", STATIC)])
        return app

    async def close(self):
        if self.hub.peer:
            await self.hub.peer.hangup()
            await self.hub.peer.ws.close()
        if self.render_task:
            self.render_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.render_task


async def serve():
    import signal
    root = Path(os.environ.get("JARVIS_DATA", "/data"))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25), trust_env=False) as client:
        core = AssistBridge(client, os.environ["SUPERVISOR_TOKEN"])
        app = App(Store(root), core)
        audio = web.Application()
        audio.router.add_get("/device", app.hub.socket)
        ingress_runner, device_runner = web.AppRunner(app.ingress()), web.AppRunner(audio, access_log=None)
        await ingress_runner.setup()
        await device_runner.setup()
        try:
            await web.TCPSite(ingress_runner, "0.0.0.0", 8099).start()
            await web.TCPSite(device_runner, "0.0.0.0", 8765, ssl_context=app.tls).start()
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, stop.set)
            print("Jarvis V2 ready for Home Assistant Ingress and paired voice devices", flush=True)
            await stop.wait()
        finally:
            await app.close()
            await core.close()
            await device_runner.cleanup()
            await ingress_runner.cleanup()
