import base64
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import enroll_usb as usb


class WiredEnrollmentTests(unittest.TestCase):
    def test_enrollment_frames_match_improv_payload_layout(self):
        key = bytes(range(32))
        for code, values, length in ((usb.QUERY, [], 12), (usb.ENROLL, [key], 45)):
            stream = io.BytesIO()
            usb.command(stream, code, values)
            frame = stream.getvalue()[:-1]
            self.assertEqual(len(frame), length)
            self.assertEqual(frame[:8], b"IMPROV\x01\x03")
            self.assertEqual(frame[8], length - 10)
            self.assertEqual(frame[9], code)
            self.assertEqual(frame[10], length - 12)
            self.assertEqual(frame[-1], sum(frame[:-1]) & 255)
            if values:
                self.assertEqual(frame[11], 32)
                self.assertEqual(frame[12:44], key)

    def test_only_selected_device_key_is_resolved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            device = root / "satellite.yaml"
            device.write_text("api:\n  encryption:\n    key: !secret satellite_key\n")
            key = bytes(range(32))
            (root / "secrets.yaml").write_text("<<: !include shared.yaml\nother: unused\n")
            parent = root / "shared.yaml"
            parent.write_text("satellite_key: " + base64.b64encode(key).decode())
            self.assertEqual(usb.key_for_device(device, "satellite", parent), key)
            with self.assertRaisesRegex(ValueError, "filename"):
                usb.key_for_device(device, "other", parent)

    def test_verified_capability_and_blank_key_required_before_read(self):
        name, mac = "satellite", "11:22:33:44:55:66"
        args = ["--port", "COM1", "--usb-serial", "TEST", "--device-name", name,
                "--network-mac", mac, "--device-yaml", "unused", "--parent-secrets", "unused"]
        info = ["Nabu Casa.Home Assistant Voice PE", "0.1.0", "ESP32-S3", name]
        for response in ([usb.MARKER, "ready", name, "wrong"], [usb.MARKER, "locked", name, mac]):
            with self.subTest(response=response), patch.object(usb.list_ports, "comports",
                    return_value=[Mock(device="COM1", serial_number="TEST")]), \
                    patch.object(usb.serial, "Serial"), patch.object(usb, "query", side_effect=[info, response]), \
                    patch.object(usb, "key_for_device") as read, patch("builtins.print"):
                if response[1] == "ready":
                    with self.assertRaisesRegex(ValueError, "identity"):
                        usb.main(args)
                else:
                    usb.main(args)
                read.assert_not_called()
