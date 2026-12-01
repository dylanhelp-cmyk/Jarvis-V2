import asyncio
import hashlib
import struct
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from jarvis.device import FRAME
from jarvis.server import App
from jarvis.storage import Store


class FakeAssist:
    async def native_timers(self, device_id):
        assert device_id == "unit"
        return ["intent__HassStartTimer"]

    async def devices(self):
        return [{"id": "unit", "name": "Voice PE", "mac": "00:11:22:33:44:55"}]

    async def pair(self, device_id, endpoint, ca_pem, token):
        self.token = token


class AppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name))
        self.assist = FakeAssist()
        async def render(settings):
            return b"\x01\x00" * 320
        self.app = App(self.store, self.assist, render)
        self.ui = await self.client(self.app.ingress("127.0.0.1"))
        device = web.Application()
        device.router.add_get("/device", self.app.hub.socket)
        self.device = await self.client(device)
        self.addAsyncCleanup(self.app.close)

    async def client(self, app):
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def post(self, route, data):
        return await self.ui.post("/api/" + route, json=data, headers={"X-Jarvis-UI": "1"})

    async def test_settings_render_and_restart(self):
        self.assertEqual((await self.ui.get("/api/native-timers")).status, 409)
        self.assertEqual((await self.ui.get("/")).status, 200)
        self.assertEqual((await self.ui.get("/assets/ui.js")).status, 200)
        self.assertEqual((await self.ui.post("/api/settings", json={"volume": 0})).status, 403)
        self.assertEqual((await self.post("settings", {"volume": 2})).status, 400)
        self.assertEqual((await self.post("settings", {"api_key": "test-project-secret", "greeting": "Hello"})).status, 200)
        await self.app.render_task
        state = await (await self.ui.get("/api/state")).text()
        self.assertNotIn("test-project-secret", state)
        loaded = Store(self.store.root)
        self.assertEqual(loaded.data["cache"]["greeting"], "Hello")
        self.assertTrue(loaded.audio())

    async def test_paired_device_receives_cache_and_preserves_duplex_frames(self):
        pcm = struct.pack("<hh", 800, -800) * 160
        async def render(settings):
            return pcm
        self.app.render = render
        mic_received = asyncio.get_running_loop().create_future()
        async def live(**params):
            await params["on_event"]("ready", {"native_timer_available": True})
            await params["on_event"]("delegated", {})
            await params["on_event"]("tool_selected", {"name": "HassStartTimer"})
            await params["on_event"]("tool_result", {"status": "confirmed"})
            await params["on_event"]("tool_selected", {"name": "HassTimerStatus"})
            await params["send_audio"](pcm)
            mic_received.set_result(await params["microphone"].get())
            self.assertTrue(params["playback_busy"]())
            await asyncio.sleep(60)
        self.app.hub.runner = live
        await self.post("settings", {"api_key": "test-project-secret"})
        await self.app.render_task
        pair = await self.post("pair", {"device_id": "unit", "host": "192.0.2.2"})
        self.assertEqual(pair.status, 200)
        self.assertEqual((await self.device.get("/device")).status, 401)
        ws = await self.device.ws_connect("/device", headers={"Authorization": "Bearer " + self.assist.token})
        await ws.send_json({"type": "hello", "version": 1, "mac": "001122334455", "cache_sha256": ""})
        self.assertEqual((await ws.receive_json())["type"], "config")
        self.assertEqual(await (await self.ui.get("/api/native-timers")).json(), {"tools": ["intent__HassStartTimer"]})
        cache = await ws.receive_json()
        blob = await ws.receive_bytes()
        self.assertEqual(FRAME.unpack_from(blob), (3, 0))
        self.assertEqual(hashlib.sha256(blob[FRAME.size:]).hexdigest(), cache["sha256"])
        boosted = blob[FRAME.size:]
        self.assertEqual(len(boosted), len(pcm))
        self.assertGreater(struct.unpack("<320h", boosted)[-2], 800)
        self.assertEqual((await ws.receive_json())["type"], "cache_end")
        await ws.send_json({"type": "cache_ack", "sha256": cache["sha256"]})
        await ws.send_json({"type": "wake", "sid": 42})
        self.assertEqual((await ws.receive_json())["type"], "ready")
        self.assertEqual(await ws.receive_bytes(), FRAME.pack(2, 42) + boosted)
        await ws.send_json({"type": "activity", "sid": 42, "playing": True, "greeting_ms": 93})
        await ws.send_bytes(FRAME.pack(1, 41) + bytes(640))
        await ws.send_bytes(FRAME.pack(1, 42) + pcm)
        self.assertEqual(await asyncio.wait_for(mic_received, 2), pcm)
        await ws.send_json({"type": "end", "sid": 42, "reason": "mute"})
        await ws.close()
        self.assertEqual(self.store.data["diagnostics"]["greeting_ms"], 93)
        last_wake = self.store.data["diagnostics"]["recent_wakes"][-1]
        self.assertTrue(last_wake["native_timer_available"])
        self.assertEqual((last_wake["tool_calls"], last_wake["delegations"]), (2, 1))
        self.assertEqual(last_wake["tools"], [{"name": "HassStartTimer", "status": "confirmed"},
                                              {"name": "HassTimerStatus", "status": "unconfirmed"}])

    async def test_volume_readback_dial_reapply_and_reconnect(self):
        await self.post("pair", {"device_id": "unit", "host": "192.0.2.2"})
        headers = {"Authorization": "Bearer " + self.assist.token}

        async def connect():
            ws = await self.device.ws_connect("/device", headers=headers)
            await ws.send_json({"type": "hello", "version": 1, "mac": "001122334455"})
            config = await ws.receive_json()
            self.assertEqual(config["volume"], 0.5)
            return ws, config["volume_request"]

        async def report(ws, request, level, muted=False):
            await ws.send_json({"type": "volume_state", "volume_request": request, "volume": level, "muted": muted})
            # With no API key this wake gets a local end. It confirms receipt of the preceding message.
            await ws.send_json({"type": "wake", "sid": 10})
            self.assertEqual((await ws.receive_json())["reason"], "unavailable")
            return await (await self.ui.get("/api/state")).json()

        ws, first = await connect()
        self.assertIsNone((await report(ws, 0, 1.0))["device_volume"])
        self.assertEqual((await report(ws, first, 0.5))["device_volume"]["level"], 0.5)
        dial = await report(ws, first, 0.8, muted=True)
        self.assertEqual(dial["device_volume"], {"level": 0.8, "muted": True})
        self.assertEqual(dial["settings"]["volume"], 0.5)
        await self.post("settings", {"mic_gain": 3})
        self.assertEqual(await ws.receive_json(), {"type": "config", "mic_gain": 3})
        self.assertEqual((await self.post("settings", {"volume": 0.5})).status, 200)
        reapplied = await ws.receive_json()
        self.assertEqual(reapplied["volume"], 0.5)
        self.assertNotEqual(reapplied["volume_request"], first)
        self.assertIsNone((await report(ws, first, 0.8))["device_volume"])
        confirmed = await report(ws, reapplied["volume_request"], 0.5)
        self.assertEqual(confirmed["device_volume"], {"level": 0.5, "muted": False})
        await ws.close()

        ws, next_request = await connect()
        self.assertIsNone((await (await self.ui.get("/api/state")).json())["device_volume"])
        self.assertEqual((await report(ws, next_request, 0.5))["device_volume"]["level"], 0.5)
        await ws.close()
