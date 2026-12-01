from array import array
import hashlib
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

from jarvis.storage import Store, checked_settings
from jarvis.voice_level import FRAME, PEAK_LIMIT, VoiceLevel


def sine(amplitude, count):
    return b"".join(struct.pack("<h", round(amplitude * math.sin(i * math.tau / 32))) for i in range(count))


class VoiceLevelTests(unittest.TestCase):
    def test_quiet_speech_is_raised_smoothly_without_buffering(self):
        level = VoiceLevel(12)
        source = sine(600, FRAME)
        first = level.process(source)
        self.assertEqual(len(first), len(source))
        for _ in range(49):
            final = level.process(source)
        self.assertGreater(max(array("h", final)), max(array("h", first)))
        report = level.levels()
        lift = report["output_active_rms_dbfs"] - report["input_active_rms_dbfs"]
        self.assertGreater(lift, 10.0)
        self.assertLessEqual(lift, 12.0)
        self.assertEqual(level.process(bytes(14)), bytes(14))
        background = struct.pack("<hh", 20, -20)
        self.assertEqual(level.process(background), background)

    def test_loud_transients_after_quiet_speech_are_bounded_and_bypass_is_exact(self):
        level = VoiceLevel(18)
        level.process(sine(600, 8000))
        transient = struct.pack("<hhhh", 32767, -32768, 21000, -20000)
        out = level.process(transient)
        self.assertEqual(len(out), len(transient))
        self.assertLessEqual(max(map(abs, struct.unpack("<hhhh", out))), PEAK_LIMIT)
        self.assertGreater(max(struct.unpack("<hhhh", out)), 28000)
        self.assertEqual(VoiceLevel(0).process(transient), transient)

    def test_legacy_cache_migrates_and_relevels_from_original_without_rendering(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pcm = sine(800, 8000)
            source = hashlib.sha256(pcm).hexdigest()
            (root / (source + ".pcm")).write_bytes(pcm)
            old = {"settings": {"voice": "vesper", "greeting": "Hello"},
                   "cache": {"voice": "vesper", "greeting": "Hello", "sha256": source}}
            (root / "state.json").write_text(json.dumps(old))
            store = Store(root)
            play = store.audio()
            self.assertNotEqual(play, pcm)
            self.assertEqual(store.data["cache"]["source_sha256"], source)
            self.assertEqual(store.data["cache"]["sha256"], hashlib.sha256(play).hexdigest())
            self.assertEqual(store.data["cache"]["levels"], VoiceLevelTests.measure(pcm))
            store.data["settings"] = checked_settings(store.data["settings"], {"voice_boost_db": 0})
            store.relevel_greeting()
            self.assertEqual(store.audio(), pcm)
            store.data["settings"]["voice_boost_db"] = 12
            store.relevel_greeting()
            self.assertEqual(Store(root).audio(), play)

    @staticmethod
    def measure(pcm):
        meter = VoiceLevel()
        meter.process(pcm)
        return meter.levels()
