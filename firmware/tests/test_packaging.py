import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("firmware_build", ROOT / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class FirmwareReleaseTests(unittest.TestCase):
    def test_public_build_refuses_usb_enrollment_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "firmware.factory.bin").write_bytes(b"\xe9...JRVS-WIRED-1")
            with self.assertRaisesRegex(ValueError, "cannot be published"):
                build.package(p, p / "dist", "0.1.0")

    def test_release_manifest_distinguishes_factory_and_ota(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for kind in ("factory", "ota"):
                (p / f"firmware.{kind}.bin").write_bytes(b"\xe9" + kind.encode())
            out = p / "dist"
            build.package(p, out, "1.2.3")
            manifest = json.loads((out / "jarvis-voice-pe.manifest.json").read_text())
            target = manifest["builds"][0]
            self.assertEqual(target["chipFamily"], "ESP32-S3")
            self.assertEqual(target["parts"][0]["offset"], 0)
            for rec, kind in ((target["parts"][0], "factory"), (target["ota"], "ota")):
                name = f"jarvis-voice-pe.{kind}.bin"
                if kind == "ota":
                    self.assertEqual(rec["path"], name)
                else:
                    self.assertTrue(rec["path"].endswith(f"/releases/download/v1.2.3/{name}"))
                self.assertEqual(rec["sha256"], hashlib.sha256((out / name).read_bytes()).hexdigest())
            rows = (out / "SHA256SUMS").read_text().splitlines()
            self.assertEqual(len(rows), 3)
            for row in rows:
                digest, name = row.split("  ", 1)
                self.assertEqual(digest, hashlib.sha256((out / name).read_bytes()).hexdigest())

    def test_fallback_audio_matches_wire_format(self):
        for name in ("greeting", "unavailable"):
            with wave.open(str(ROOT / "components" / "jarvis_voice" / "assets" / f"{name}.wav"), "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 16000))
                self.assertGreater(wav.getnframes(), 2500)
                self.assertLess(wav.getnframes(), 128000)

    def test_jarvis_owns_local_wake_and_native_timer_survives(self):
        config = (ROOT / "jarvis.yaml").read_text(encoding="utf-8")
        self.assertNotIn("- voice_assistant.start:", config)
        self.assertIn("channel_0_stage: AEC", config)
        self.assertIn("channel_1_stage: NS", config)
        self.assertIn("on_timer_finished:", config)
        ring = config.split("  - id: ring_timer\n", 1)[1].split("  - id: enable_repeat_one\n", 1)[0]
        self.assertIn('sound_file: "timer_finished_sound"', ring)
        play = config.split("  - id: play_sound\n", 1)[1].split("  - id: fetch_first_active_timer\n", 1)[0]
        self.assertIn('.set_media_url("audio-file://" + sound_file)', play)
        self.assertIn(".set_announcement(true)", play)
        stable = "https://raw.githubusercontent.com/dylanhelp-cmyk/Jarvis-V2/main/firmware/stable-manifest.json"
        self.assertIn(f"source: {stable}", config)
        self.assertIn(f'set_source_url("{stable}")', config)
        preview = config.split("    id: preview_firmware", 1)[1].split("  # This is the master mute", 1)[0]
        self.assertIn("restore_mode: RESTORE_DEFAULT_OFF", preview)
        self.assertIn("main/firmware/preview-manifest.json", preview)
        self.assertNotIn("firmware.esphome.io", config)
