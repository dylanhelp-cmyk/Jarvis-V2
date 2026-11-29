import hashlib
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

import commission as c


def table():
    rows = [(1, 2, 0x9000, 0x4000), (1, 0, 0xD000, 0x2000),
            (1, 4, 0xF000, 0x1000), (0, 0x10, 0x10000, 0x400000)]
    entries = b"".join(struct.pack("<HBBII16sI", 0x50AA, *row, b"", 0) for row in rows)
    result = entries + b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(entries).digest()
    return result.ljust(c.SECTOR, b"\xff")


class CommissionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist = Path(temp.name)
        header = b"\xe9" + b"\0" * 11 + b"\x09\0" + b"\0" * 10
        self.ota = header + b"application"
        image = bytearray(b"\xff" * 0x10000)
        image[:24] = header
        image[c.TABLE:c.TABLE + c.SECTOR] = table()
        self.factory = bytes(image) + self.ota
        images = {c.FACTORY: self.factory, c.OTA: self.ota}
        records = {k: {"path": k, "sha256": hashlib.sha256(v).hexdigest()} for k, v in images.items()}
        manifest = {"version": "1.0.0", "builds": [{"chipFamily": "ESP32-S3",
                    "parts": [dict(records[c.FACTORY], offset=0)], "ota": records[c.OTA]}]}
        images[c.MANIFEST] = json.dumps(manifest).encode()
        for k, v in images.items():
            (self.dist / k).write_bytes(v)
        sums = "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in images.items())
        (self.dist / "SHA256SUMS").write_text(sums, encoding="ascii")

    def test_verify_release_and_reject_tampering_before_usb(self):
        self.assertEqual(c.load_release(self.dist), self.factory)
        (self.dist / c.OTA).write_bytes(self.ota + b"corrupt")
        with patch("commission.board") as board, self.assertRaisesRegex(ValueError, "SHA-256"):
            c.main(["flash", "--dist", str(self.dist), "--port", "fake", "--mac", "020000000001"])
        board.assert_not_called()

    def test_ranges_preserve_every_nvs_erase_sector(self):
        writes, nvs = c.nvs_preserving_ranges(self.factory, table())
        self.assertEqual([(p.start, p.size) for p in nvs], [(0x9000, 0x4000), (0xF000, 0x1000)])
        self.assertEqual([(address, len(data)) for address, data in writes],
                         [(0, 0x9000), (0xD000, 0x2000), (0x10000, len(self.ota))])
        for address, data in writes:
            self.assertEqual(self.factory[address:address + len(data)], data)
        with self.assertRaisesRegex(ValueError, "tables differ"):
            c.nvs_preserving_ranges(self.factory, b"\xff" * c.SECTOR)
        bad = bytearray(self.factory)
        bad[0x9000] = 0
        with self.assertRaisesRegex(ValueError, "requires initial data"):
            c.nvs_preserving_ranges(bytes(bad), table())

    def test_corrupt_partition_checksum(self):
        bad = bytearray(table())
        bad[12] = 3
        with self.assertRaisesRegex(ValueError, "checksum"):
            c.partitions(bad)

    def test_backup_provenance_and_restore(self):
        backup = self.factory.ljust(c.FLASH, b"\xff")
        path = self.dist / "backup.bin"
        path.write_bytes(backup)
        digest = hashlib.sha256(backup).hexdigest()
        fake_mac = "02:00:00:00:00:01"
        self.assertEqual(c.load_backup(path, fake_mac, digest), backup)
        with self.assertRaisesRegex(ValueError, "independently recorded"):
            c.load_backup(path, fake_mac, None)
        c.backup_files(path)[1].write_text(json.dumps({"mac": fake_mac, "sha256": digest}))
        with self.assertRaisesRegex(ValueError, "identity"):
            c.load_backup(path, "02:00:00:00:00:02", None)
        with self.assertRaisesRegex(ValueError, "checksum conflicts"):
            c.load_backup(path, fake_mac, "0" * 64)

    def test_layout_mismatch_resets_without_writing(self):
        tool, esp = Mock(), Mock()
        tool.read_flash.return_value = b"\xff" * c.SECTOR
        with patch("commission.board", return_value=nullcontext((tool, esp, "02:00:00:00:00:01"))):
            with self.assertRaisesRegex(ValueError, "tables differ"):
                c.main(["flash", "--dist", str(self.dist), "--port", "fake",
                        "--mac", "020000000001", "--preserve-nvs"])
        tool.write_flash.assert_not_called()
        tool.reset_chip.assert_called_once_with(esp)

    def test_wrong_device_stops_before_flashing_stub(self):
        tool, rom = Mock(), Mock()
        tool.detect_chip.return_value = nullcontext(rom)
        rom.CHIP_NAME = "ESP32-S3"
        rom.secure_download_mode = False
        rom.read_mac.return_value = bytes.fromhex("020000000001")
        with patch.dict("sys.modules", {"esptool": tool}), patch("commission.version", return_value="5.7.0"):
            with self.assertRaisesRegex(ValueError, "does not match"):
                with c.board("fake", "02:00:00:00:00:02"):
                    self.fail("mismatched board was accepted")
        tool.run_stub.assert_not_called()
        tool.write_flash.assert_not_called()
