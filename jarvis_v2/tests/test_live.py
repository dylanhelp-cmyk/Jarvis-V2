import asyncio
import base64
import json
import struct
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from jarvis import live

REAL_CONNECT = live._connect


class Wire:
    """In-memory peer. Only a received session.close can produce the final receipt."""

    def __init__(self, *, finalize=True):
        self.events = asyncio.Queue()
        self.sent = []
        self.closed = False
        self.finalize = finalize
        self.changed = asyncio.Event()

    async def send_json(self, message):
        self.sent.append(message)
        if message["type"] == "session.start":
            self.feed({"type": "session.started", "session": {"id": "test-session"}})
        elif message["type"] == "session.close" and self.finalize:
            self.feed({"type": "session.closed", "usage": {"seconds": 2}})
        self.changed.set()

    def feed(self, event):
        self.events.put_nowait(aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(event), ""))

    async def receive(self):
        return await self.events.get()

    @asynccontextmanager
    async def connect(self, api_key):
        yield self

    async def wait_sent(self, kind, count=1):
        async with asyncio.timeout(2):
            while True:
                seen = [event for event in self.sent if event["type"] == kind]
                if len(seen) >= count:
                    return seen
                self.changed.clear()
                await self.changed.wait()


SETTINGS = {
    "api_key": "test", "voice": "vesper", "personality": "Be concise.",
    "idle_timeout": 30, "greeting": "Yes, sir?",
}
LIGHT_TOOL = {"type": "function", "name": "HassTurnOn", "description": "Turn on a light.", "parameters": {}}


def nested(delegation, kind, **fields):
    return {"type": "response.event", "delegation_id": delegation, "event": {"type": kind, **fields}}


def output(pcm):
    return {"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()}


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.wire = Wire()
        hook = patch.object(live, "_connect", self.wire.connect)
        hook.start()
        self.addCleanup(hook.stop)
        self.assist = AsyncMock()
        self.assist.discover.return_value = ("This satellite is in the kitchen.", [LIGHT_TOOL])
        self.assist.call.return_value = {"state": "on"}
        self.mic = asyncio.Queue(maxsize=100)
        self.speaker = asyncio.Queue()
        self.events = []
        self.ready = asyncio.Event()
        self.busy = False

    async def on_event(self, kind, details):
        self.events.append((kind, details))
        if kind == "ready":
            self.ready.set()

    def run_session(self, **overrides):
        return asyncio.create_task(live.run_live(
            settings=SETTINGS | overrides, assist=self.assist, device_id="satellite",
            microphone=self.mic, send_audio=self.speaker.put, on_event=self.on_event,
            last_activity=lambda: 0, playback_busy=lambda: self.busy,
        ))

    def tool_batch(self, names, *, rid="r1", delegation="d1"):
        self.wire.feed(nested(delegation, "response.created", response={"id": rid}))
        for call_id, name, args in names:
            self.wire.feed(nested(delegation, "response.output_item.done", item={
                "type": "function_call", "status": "completed", "call_id": call_id, "name": name,
                "arguments": json.dumps(args),
            }))
        self.wire.feed(nested(delegation, "response.completed", response={"id": rid, "output": []}))

    async def test_startup_preserves_audio_and_dismissal_is_tool_driven(self):
        first = [b"\x00\x00" * 320, b"\x01\x00" * 320]
        for frame in first:
            self.mic.put_nowait(frame)
        run = self.run_session()
        chunks = await self.wire.wait_sent("session.input_audio.append", 2)
        self.assertEqual([base64.b64decode(x["audio"]) for x in chunks], first)
        config = self.wire.sent[0]["session"]
        self.assertEqual(config["model"], "gpt-live-1.1")
        self.assertEqual(config["audio"]["format"], {"type": "audio/pcm", "rate": 16000})
        self.assertFalse(config["store"])
        self.assertEqual(config["delegation"]["responses"]["tools"], [LIGHT_TOOL, live.END_TOOL])
        self.wire.feed(output(first[1]))
        self.assertEqual(await asyncio.wait_for(self.speaker.get(), 1), first[1])
        self.tool_batch([("c1", "end_conversation", {})])
        self.assertEqual(await asyncio.wait_for(run, 1), "dismissed")
        self.assertIn(("usage", {"seconds": 2}), self.events)
        self.assertIn(("closed", {"reason": "dismissed", "finalized": True}), self.events)
        self.assertFalse(any(e["type"] in {"response.cancel", "input_audio_buffer.commit"} for e in self.wire.sent))

    async def test_audio_flows_during_slow_action_and_duplicate_executes_once(self):
        started, proceed = asyncio.Event(), asyncio.Event()
        async def slow_call(*args):
            started.set()
            await proceed.wait()
            return {"ok": True}
        self.assist.call.side_effect = slow_call
        with patch.object(live, "POLL_INTERVAL", 0.005):
            run = self.run_session(idle_timeout=0.04)
            await asyncio.wait_for(self.ready.wait(), 1)
            calls = [("c1", "HassTurnOn", {"name": "lamp"})] * 2
            self.tool_batch(calls)
            await asyncio.wait_for(started.wait(), 1)
            self.wire.feed(nested("d1", "response.completed", response={"id": "r1"}))
            self.wire.feed(output(b"\x12\x00"))
            await self.mic.put(b"\x28\x00")
            self.assertEqual(await asyncio.wait_for(self.speaker.get(), 1), b"\x12\x00")
            await self.wire.wait_sent("session.input_audio.append")
            await asyncio.sleep(0.06)
            self.assertFalse(run.done())
            proceed.set()
            await self.wire.wait_sent("response.create")
            self.assist.call.assert_awaited_once_with("satellite", "HassTurnOn", {"name": "lamp"})
            self.assertEqual(len(await self.wire.wait_sent("response.item.create")), 1)
            self.tool_batch([], rid="r2")
            self.assertEqual(await asyncio.wait_for(run, 1), "idle")

    async def test_unknown_tool_and_malformed_arguments_are_not_executed(self):
        run = self.run_session()
        await asyncio.wait_for(self.ready.wait(), 1)
        self.tool_batch([("c1", "call_service", {}), ("c2", "HassTurnOn", ["bad"])])
        results = await self.wire.wait_sent("response.item.create", 2)
        self.assertEqual([r["item"]["call_id"] for r in results], ["c1", "c2"])
        self.assist.call.assert_not_awaited()
        await self.wire.wait_sent("response.create")
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run
        self.assertEqual(self.events[-1], ("closed", {"reason": "cancelled", "finalized": True}))

    async def test_lost_close_receipt_keeps_idle_reason(self):
        self.wire.finalize = False
        self.busy = True
        with patch.object(live, "POLL_INTERVAL", 0.005), patch.object(live, "CLOSE_TIMEOUT", 0.01):
            run = self.run_session(idle_timeout=0)
            await asyncio.wait_for(self.ready.wait(), 1)
            await asyncio.sleep(0.02)
            self.assertFalse(run.done())
            self.busy = False
            self.assertEqual(await asyncio.wait_for(run, 1), "idle")
            self.assertIn(("closed", {"reason": "idle", "finalized": False}), self.events)

    async def test_wire_error_is_actionable_and_redacted(self):
        run = self.run_session()
        await asyncio.wait_for(self.ready.wait(), 1)
        self.wire.feed({"type": "error", "error": {"code": "responses_validation_failed", "message": "secret-value"}})
        with self.assertRaisesRegex(live.LiveError, "responses_validation_failed") as caught:
            await asyncio.wait_for(run, 1)
        self.assertNotIn("secret-value", str(caught.exception))

    async def test_server_closed_is_finalized_even_if_session_ended_unexpectedly(self):
        run = self.run_session()
        await asyncio.wait_for(self.ready.wait(), 1)
        self.wire.feed({"type": "session.closed", "usage": {"seconds": 91}})
        with self.assertRaisesRegex(live.LiveError, "ended the conversation"):
            await asyncio.wait_for(run, 1)
        self.assertIn(("usage", {"seconds": 91}), self.events)
        self.assertNotIn("session.close", [m["type"] for m in self.wire.sent])
        self.assertEqual(self.events[-1], ("closed", {"reason": "unavailable", "finalized": True}))

    async def test_real_websocket_handshake_audio_and_close_budget(self):
        # Exercise aiohttp's actual transport against loopback, including its shutdown.
        seen = []
        async def handler(request):
            self.assertEqual(request.headers["Authorization"], "Bearer test")
            self.assertFalse(request.query)
            peer = web.WebSocketResponse()
            await peer.prepare(request)
            config = await peer.receive_json()
            seen.append(config["type"])
            await peer.send_json({"type": "session.started", "session": {"id": "socket-session"}})
            frame = await peer.receive_json()
            seen.append(frame["type"])
            await peer.send_json({"type": "session.output_audio.delta", "delta": frame["audio"]})
            seen.append((await peer.receive_json())["type"])
            # Simulate a provider that closes transport without returning final usage.
            await peer.close()
            return peer

        app = web.Application()
        app.router.add_get("/v1/live/sessions", handler)
        async with TestServer(app) as server:
            address = str(server.make_url("/v1/live/sessions").with_scheme("ws"))
            with patch.object(live, "_connect", REAL_CONNECT), patch.object(live, "LIVE_URL", address):
                run = self.run_session()
                self.mic.put_nowait(b"\x42\x00" * 320)
                self.assertEqual(await asyncio.wait_for(self.speaker.get(), 2), b"\x42\x00" * 320)
                run.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(run, 2)
            self.assertEqual(seen, ["session.start", "session.input_audio.append", "session.close"])
            self.assertEqual(self.events[-1], ("closed", {"reason": "cancelled", "finalized": False}))

    async def test_greeting_generated_with_silence_and_verified(self):
        render = asyncio.create_task(live.render_greeting(SETTINGS))
        await self.wire.wait_sent("session.input_audio.append")
        pcm = bytes(6400) + struct.pack("<h", 1200) * 4800 + bytes(6400)
        self.wire.feed(output(pcm))
        self.wire.feed({"type": "session.output_transcript.delta", "delta": "YES, sir!"})
        clip = await asyncio.wait_for(render, 2)
        self.assertGreaterEqual(len(clip), 9600)
        self.assertLess(len(clip), len(pcm))
        start = self.wire.sent[0]["session"]
        self.assertEqual(start["audio"]["output"]["voice"], "vesper")
        self.assertEqual(start["delegation"], {"type": "client"})
        self.assertTrue(all(not any(base64.b64decode(e["audio"])) for e in self.wire.sent if "audio" in e))
        self.assertIn("session.close", [e["type"] for e in self.wire.sent])

    async def test_greeting_cannot_be_published_with_wrong_words(self):
        render = asyncio.create_task(live.render_greeting(SETTINGS))
        await self.wire.wait_sent("session.input_audio.append")
        self.wire.feed(output(struct.pack("<h", 2000) * 1600))
        self.wire.feed({"type": "session.output_transcript.delta", "delta": "How are you?"})
        self.wire.feed({"type": "session.closed"})
        with self.assertRaisesRegex(live.LiveError, "before the spoken phrase was verified"):
            await asyncio.wait_for(render, 1)


if __name__ == "__main__":
    unittest.main()
