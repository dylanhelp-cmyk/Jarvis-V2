"""Verify, back up, install, or restore a retail 16 MiB Voice PE over USB.

Use "python tools/commission.py COMMAND --help" for command arguments.
Device operations require esptool==5.7.0. Release verification uses the standard library.
"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re
import struct
import sys
from urllib.parse import urlsplit


FLASH = 16 * 1024 * 1024
SECTOR = 4096
TABLE = 0x8000
FACTORY = "jarvis-voice-pe.factory.bin"
OTA = "jarvis-voice-pe.ota.bin"
MANIFEST = "jarvis-voice-pe.manifest.json"


def mac(value):
    compact = value.replace(":", "").replace("-", "").lower()
    if not re.fullmatch(r"[0-9a-f]{12}", compact):
        raise ValueError("Expected the device's 12-digit Wi-Fi MAC.")
    return bytes.fromhex(compact).hex(":")


@dataclass(frozen=True)
class Partition:
    kind: int
    subtype: int
    start: int
    size: int


def partitions(sector):
    """Parse and validate the IDF partition table at offset 0x8000."""
    if len(sector) != SECTOR:
        raise ValueError("Truncated ESP-IDF partition sector.")
    entries = []
    for offset in range(0, 0xC00, 32):
        row = sector[offset:offset + 32]
        if row[:16] == b"\xeb\xeb" + b"\xff" * 14:
            if (not entries or row[16:] != hashlib.md5(sector[:offset]).digest()
                    or sector[offset + 32:0xC00].strip(b"\xff")):
                raise ValueError("ESP-IDF partition table checksum or terminator is invalid.")
            break
        if row[:2] != b"\xaa\x50":
            raise ValueError("Expected a checksummed ESP-IDF partition table.")
        entries.append(Partition(*struct.unpack_from("<BBII", row, 2)))
    else:
        raise ValueError("ESP-IDF partition checksum is missing.")
    entries.sort(key=lambda p: p.start)
    previous_end = TABLE + SECTOR
    for p in entries:
        if (p.start < previous_end or p.start % SECTOR or not p.size or p.size % SECTOR
                or p.start + p.size > FLASH or p.kind == 0 and p.start % 65536):
            raise ValueError("Overlapping, unaligned, or out-of-range partitions.")
        previous_end = p.start + p.size
    return entries


def image_header(image):
    if len(image) < 24 or image[0] != 0xE9 or int.from_bytes(image[12:14], "little") != 9:
        raise ValueError("Expected an ESP32-S3 boot image.")


def load_release(dist):
    """Validate both images and the release manifest with the CI-generated SHA256SUMS."""
    digests = {}
    for line in (dist / "SHA256SUMS").read_text("utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](\S+)", line)
        if not match or match[2] in digests:
            raise ValueError("Invalid or duplicate entry in SHA256SUMS.")
        digests[match[2]] = match[1].lower()
    blobs = {}
    for name in (FACTORY, OTA, MANIFEST):
        blobs[name] = (dist / name).read_bytes()
        if digests.get(name) != hashlib.sha256(blobs[name]).hexdigest():
            raise ValueError(f"SHA-256 mismatch or missing checksum for {name}.")
    manifest = json.loads(blobs[MANIFEST])
    builds = [b for b in manifest["builds"] if b["chipFamily"] == "ESP32-S3"]
    if len(builds) != 1 or len(builds[0]["parts"]) != 1 or builds[0]["parts"][0]["offset"] != 0:
        raise ValueError("Expected a single merged ESP32-S3 factory image at offset zero.")
    build = builds[0]
    for entry, name in ((build["parts"][0], FACTORY), (build["ota"], OTA)):
        if (Path(urlsplit(entry["path"]).path).name != name
                or entry.get("sha256", "").lower() != digests[name]):
            raise ValueError(f"The manifest does not identify the verified {name}.")
    factory, ota = blobs[FACTORY], blobs[OTA]
    image_header(factory)
    image_header(ota)
    if len(factory) > FLASH:
        raise ValueError("Factory image exceeds the target flash capacity.")
    entries = partitions(factory[TABLE:TABLE + SECTOR])
    if not any(p.kind == 0 and p.subtype in (0, 0x10) and len(ota) <= p.size
               and factory[p.start:p.start + len(ota)] == ota for p in entries):
        raise ValueError("The verified OTA image does not match a factory or ota_0 slot in this release.")
    print(f"Verified Jarvis {manifest['version']} release and both ESP32-S3 images.")
    return factory


def nvs_preserving_ranges(factory, current_table):
    """Produce erase-sector-aligned writes that never touch NVS on a compatible PE."""
    if current_table != factory[TABLE:TABLE + SECTOR]:
        raise ValueError("Partition tables differ. Use a normal factory flash and provision Wi-Fi via Home Assistant.")
    entries = partitions(current_table)
    nvs = [p for p in entries if p.kind == 1 and p.subtype in (2, 4)]
    if not any(p.subtype == 2 for p in nvs):
        raise ValueError("No NVS partition to preserve.")
    if any(p.start + p.size > len(factory) for p in entries if p.kind == 1 and p.subtype == 0):
        raise ValueError("Factory image does not cover the OTA boot-selection partition.")
    start = 0
    writes = []
    for p in nvs:
        if p.start >= len(factory):
            break
        if factory[p.start:p.start + p.size].strip(b"\xff"):
            raise ValueError("The release requires initial data in an NVS partition.")
        if start < p.start:
            writes.append((start, factory[start:p.start]))
        start = p.start + p.size
    if start < len(factory):
        writes.append((start, factory[start:]))
    return writes, nvs


@contextmanager
def board(port, expected_mac):
    import esptool

    if version("esptool") != "5.7.0":
        raise ValueError("Install esptool==5.7.0 in the Python environment running this tool.")
    with esptool.detect_chip(port) as rom:
        if rom.CHIP_NAME != "ESP32-S3" or rom.secure_download_mode:
            raise ValueError("Expected a retail ESP32-S3 in standard download mode.")
        identity = bytes(rom.read_mac()).hex(":")
        if expected_mac and identity != expected_mac:
            raise ValueError("Connected chip MAC does not match --mac.")
        if rom.get_secure_boot_enabled() or rom.get_flash_encryption_enabled():
            raise ValueError("This helper supports unencrypted retail Voice PE flash with secure boot disabled.")
        esp = esptool.run_stub(rom)
        esp.change_baud(460800)
        esptool.attach_flash(esp)
        if esptool.detect_flash_size(esp) != "16MB":
            raise ValueError("Expected a retail Voice PE with 16 MiB flash.")
        print(f"Connected ESP32-S3, 16 MiB flash, MAC {identity}.")
        yield esptool, esp, identity
        esptool.reset_chip(esp)


def backup_files(path):
    return path, path.with_name(path.name + ".json")


def load_backup(path, identity, sha):
    image, metadata = backup_files(path)
    if metadata.exists():
        info = json.loads(metadata.read_text("utf-8"))
        if mac(info["mac"]) != identity or sha and sha.lower() != info["sha256"]:
            raise ValueError("Backup identity or checksum conflicts with the supplied arguments.")
        sha = info["sha256"]
    if not sha or not re.fullmatch("[a-fA-F0-9]{64}", sha):
        raise ValueError("An external backup requires its independently recorded --sha256.")
    if image.stat().st_size != FLASH:
        raise ValueError("Restore requires a full 16 MiB flash dump.")
    data = image.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha.lower():
        raise ValueError("Backup SHA-256 mismatch.")
    image_header(data)
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("verify", "inspect", "backup", "flash", "restore"):
        sub = commands.add_parser(name)
        if name != "verify":
            sub.add_argument("--port", required=True, help="USB serial port, for example COM4 or /dev/ttyACM0")
            sub.add_argument("--mac", required=name != "inspect", type=mac, help="expected PE Wi-Fi MAC")
        if name in ("verify", "flash"):
            sub.add_argument("--dist", required=True, type=Path, help="directory containing all four release assets")
        if name == "verify":
            sub.add_argument("--compare-backup", type=Path, help="preview NVS preservation using a private full-flash backup")
        if name in ("backup", "restore"):
            sub.add_argument("--image", required=True, type=Path, help="private full-flash backup file")
        if name == "restore":
            sub.add_argument("--sha256", help="previously recorded digest for externally created backup")
        if name == "flash":
            sub.add_argument("--preserve-nvs", action="store_true", help="skip NVS only after checking matching flash layouts")
    args = parser.parse_args(argv)
    if args.command in ("verify", "flash"):
        factory = load_release(args.dist)
        if args.command == "verify":
            if args.compare_backup:
                if args.compare_backup.stat().st_size != FLASH:
                    raise ValueError("Layout preview requires a full 16 MiB flash dump.")
                with args.compare_backup.open("rb") as dump:
                    dump.seek(TABLE)
                    writes, saved = nvs_preserving_ranges(factory, dump.read(SECTOR))
                print(f"Layouts match. {len(saved)} NVS partition(s) preserved across {len(writes)} flash range(s).")
            return
    if args.command == "restore":
        backup = load_backup(args.image, args.mac, args.sha256)
    if args.command == "backup":
        image, metadata = backup_files(args.image)
        if image.exists() or metadata.exists():
            raise ValueError("A backup or its metadata already exists at that path.")
    with board(args.port, args.mac) as (tool, esp, identity):
        if args.command == "inspect":
            return
        if args.command == "backup":
            data = tool.read_flash(esp, 0, FLASH)
            if not data or len(data) != FLASH:
                raise ValueError("Incomplete flash read.")
            tool.verify_flash(esp, [(0, data)])
            digest = hashlib.sha256(data).hexdigest()
            with image.open("xb") as out:
                out.write(data)
            with metadata.open("x", encoding="utf-8") as out:
                json.dump({"mac": identity, "sha256": digest}, out)
            print(f"Verified full-flash backup. SHA-256 {digest}")
            return
        writes = [(0, backup if args.command == "restore" else factory)]
        nvs_digests = {}
        if args.command == "flash" and args.preserve_nvs:
            try:
                writes, preserved = nvs_preserving_ranges(factory, tool.read_flash(esp, TABLE, SECTOR))
            except ValueError:
                tool.reset_chip(esp)  # The image layout was rejected before writing.
                raise
            nvs_digests = {p: esp.flash_md5sum(p.start, p.size) for p in preserved}
        print("USB flash ranges:", ", ".join(f"0x{start:x}+0x{len(data):x}" for start, data in writes))
        tool.write_flash(esp, writes)
        tool.verify_flash(esp, writes)
        for partition, before in nvs_digests.items():
            if esp.flash_md5sum(partition.start, partition.size) != before:
                raise ValueError("NVS verification failed. Restore the device backup before provisioning.")
        print("Flash readback verification passed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
        sys.exit(str(exc))
