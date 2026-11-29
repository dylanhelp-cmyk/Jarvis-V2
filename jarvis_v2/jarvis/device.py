"""Authenticated Voice PE transport and per-wake session ownership."""

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import struct
import time

from aiohttp import WSMsgType, web

from .live import run_live

FRAME = struct.Struct("!BI")


def normalized_mac(value):
    value = str(value).lower().replace(":", "").replace("-", "")
    if not re.fullmatch("[0-9a-f]{12}", value):
        raise ValueError("Invalid MAC")
    return value


class DeviceHub:
    def __init__(self, store, assist, runner=run_live):
        self.store = store
        self.assist = assist
        self.runner = runner
        self.peer = None
        self.render_error = ""
        self.diagnostics = store.data["diagnostics"]

    def config(self):
        settings = self.store.data["settings"]
        return {"type": "config", "mic_gain": settings["mic_gain"], "volume": settings["volume"]}

    async def socket(self, request):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or not 20 <= len(auth) <= 256:
            raise web.HTTPUnauthorized()
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()
        matches = [(key, row) for key, row in self.store.data["devices"].items()
                   if hmac.compare_digest(digest, row.get("token_hash", ""))
                   or (row.get("pending_until", 0) >= time.time()
                       and hmac.compare_digest(digest, row.get("pending_hash", "")))]
        if len(matches) != 1:
            raise web.HTTPUnauthorized()
        device_id, row = matches[0]
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=65536, compress=False)
        await ws.prepare(request)
        peer = Peer(self, device_id, ws)
        try:
            hello = await ws.receive_json(timeout=8)
            if (hello.get("type") != "hello" or hello.get("version") != 1
                    or normalized_mac(hello.get("mac")) != normalized_mac(row["mac"])):
                raise ValueError("Pairing identity or protocol mismatch")
            if digest == row.get("pending_hash"):
                row["token_hash"] = digest
                row.pop("pending_hash", None)
                row.pop("pending_until", None)
                self.store.save()
            if self.peer:
                await self.peer.ws.close(code=1001, message=b"Reconnected")
            self.peer = peer
            peer.cached = str(hello.get("cache_sha256", ""))
            await ws.send_json(self.config())
            await peer.sync_cache()
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    await peer.audio(msg.data)
                elif msg.type == WSMsgType.TEXT:
                    await peer.control(json.loads(msg.data))
                else:
                    break
        except (ValueError, TypeError, AttributeError, TimeoutError):
            await ws.close(code=1002, message=b"Invalid device protocol")
        finally:
            await peer.hangup()
            if self.peer is peer:
                self.peer = None
            await ws.close()
        return ws


class Peer:
    def __init__(self, hub, device_id, ws):
        self.hub = hub
        self.device_id = device_id
        self.ws = ws
        self.sid = 0
        self.cached = ""
        self.pending_cache = ""
        self.task = None
        self.mic = None
        self.playing = False
        self.last_active = time.monotonic()
        self.woke = 0.0
        self.cache_lock = asyncio.Lock()

    async def sync_cache(self):
        async with self.cache_lock:
            cache = self.hub.store.data["cache"].get("sha256")
            if self.sid or self.ws.closed or not cache or cache in (self.cached, self.pending_cache):
                return
            pcm = self.hub.store.audio()
            if pcm:
                self.pending_cache = cache
                await self.ws.send_json({"type": "cache_begin", "sha256": cache, "size": len(pcm)})
                for offset in range(0, len(pcm), 4096):
                    await self.ws.send_bytes(FRAME.pack(3, 0) + pcm[offset:offset + 4096])
                await self.ws.send_json({"type": "cache_end", "sha256": cache})

    async def control(self, event):
        kind = event.get("type")
        sid = event.get("sid")
        if kind == "cache_ack" and event.get("sha256") == self.pending_cache:
            self.cached = self.pending_cache
            self.pending_cache = ""
        elif kind == "error":
            self.hub.diagnostics["device_error"] = str(event.get("reason", "device error"))[:120]
            if not sid:
                self.pending_cache = ""
        elif kind == "wake":
            if type(sid) is not int or not 1 <= sid <= 0xffffffff:
                raise ValueError("Invalid wake")
            if self.sid == sid:
                return
            if self.sid:
                await self.hangup()
            if not self.hub.store.data["settings"]["api_key"]:
                await self.ws.send_json({"type": "end", "sid": sid, "reason": "unavailable"})
                return
            self.sid = sid
            self.woke = self.last_active = time.monotonic()
            self.playing = False
            self.mic = asyncio.Queue(maxsize=400)
            self.task = asyncio.create_task(self.session(sid))
        elif self.sid and sid == self.sid:
            if kind == "activity":
                self.playing = event.get("playing") is True
                if self.playing or event.get("speaking") is True:
                    self.last_active = time.monotonic()
                if type(event.get("greeting_ms")) in (int, float):
                    self.hub.diagnostics["greeting_ms"] = int(event["greeting_ms"])
            if kind == "end":
                await self.hangup()
                await self.sync_cache()

    async def audio(self, raw):
        if len(raw) < FRAME.size:
            raise ValueError("Short frame")
        kind, sid = FRAME.unpack_from(raw)
        if kind != 1 or not sid or len(raw) == FRAME.size or (len(raw) - FRAME.size) % 2 or len(raw) > FRAME.size + 3200:
            raise ValueError("Invalid mic frame")
        if sid != self.sid:
            return
        try:
            self.mic.put_nowait(raw[FRAME.size:])
        except asyncio.QueueFull:
            await self.ws.send_json({"type": "end", "sid": sid, "reason": "overrun"})
            await self.hangup()

    async def session(self, sid):
        diagnostics = self.hub.diagnostics
        settings = self.hub.store.data["settings"].copy()
        cache = self.hub.store.data["cache"]
        if self.cached and cache.get("sha256") == self.cached:
            settings.update({k: cache[k] for k in ("voice", "greeting")})
        async def send_audio(pcm):
            if self.sid == sid:
                for offset in range(0, len(pcm), 640):
                    await self.ws.send_bytes(FRAME.pack(2, sid) + pcm[offset:offset + 640])
        async def event(kind, details):
            if kind == "ready" and self.sid == sid:
                diagnostics["startup_ms"] = round(1000 * (time.monotonic() - self.woke))
                await self.ws.send_json({"type": "ready", "sid": sid})
            elif kind == "usage":
                diagnostics["usage"] = details
            elif kind == "closed":
                diagnostics["last_closed"] = details
        try:
            reason = await self.hub.runner(settings=settings, assist=self.hub.assist,
                device_id=self.device_id, microphone=self.mic, send_audio=send_audio, on_event=event,
                last_activity=lambda: self.last_active, playback_busy=lambda: self.playing)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            diagnostics["last_error"] = str(exc).replace(settings["api_key"], "[redacted]")[:240]
            reason = "unavailable"
        finally:
            self.hub.store.save()
        if self.sid == sid:
            self.sid = 0
            self.mic = None
            self.playing = False
            if not self.ws.closed:
                await self.ws.send_json({"type": "end", "sid": sid, "reason": reason or "dismissed"})
                await self.sync_cache()

    async def hangup(self):
        self.sid = 0
        self.playing = False
        task, self.task = self.task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                await task
        self.mic = None
