from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import provision_wifi as wifi


def device_info(name):
    values = (b"Nabu Casa.Home Assistant Voice PE", b"0.1.0", b"ESP32-S3", name)
    body = b"".join(bytes([len(value)]) + value for value in values)
    return bytes([3, len(body)]) + body


class WifiProvisioningTests(unittest.TestCase):
    def test_identity_with_esphome_trailing_nul(self):
        payload = device_info(b"home-assistant-voice-001122")
        expected = ["Nabu Casa.Home Assistant Voice PE", "0.1.0", "ESP32-S3", "home-assistant-voice-001122"]
        self.assertEqual(wifi.fields(payload), expected)
        self.assertEqual(wifi.fields(payload + b"\x00"), expected)
        self.assertEqual(wifi.fields(payload[:-1]), [])
        self.assertEqual(wifi.fields(payload + b"\x01"), [])

    def test_merged_secrets_use_local_override(self):
        with TemporaryDirectory() as temp:
            config = Path(temp)
            shared = config / "secrets.yaml"
            local = config / "esphome" / "secrets.yaml"
            local.parent.mkdir()
            shared.write_text("wifi_ssid: parent\nwifi_password: shared-example\n")
            local.write_text("<<: !include ../secrets.yaml\nwifi_ssid: override\n")
            self.assertEqual(wifi.wifi_secrets(local, shared), [b"override", b"shared-example"])

    def test_secret_loading_requires_expected_identity_and_ready_state(self):
        params = ["--port", "COM1", "--usb-serial", "TEST", "--device-name", "expected",
                  "--secrets", "unused", "--parent-secrets", "unused"]
        for name, state in ((b"other", 2), (b"expected", 4), (b"expected", 3)):
            with self.subTest(name=name, state=state), \
                 patch.object(wifi.list_ports, "comports", return_value=[Mock(device="COM1", serial_number="TEST")]), \
                 patch.object(wifi.serial, "Serial"), patch.object(wifi, "wifi_secrets") as read, \
                 patch.object(wifi, "packets", side_effect=[[(4, device_info(name))], [(1, bytes([state]))]]):
                if name == b"expected" and state == 4:
                    with patch("builtins.print"):
                        wifi.main(params)
                else:
                    with self.assertRaises(ValueError):
                        wifi.main(params)
                read.assert_not_called()
