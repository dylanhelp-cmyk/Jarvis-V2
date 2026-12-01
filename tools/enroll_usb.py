"""Enroll this Voice PE's existing native encryption key over the physical USB cable."""

import argparse
import base64
from pathlib import Path
import re
import sys

import yaml

from provision_wifi import command, fields, list_ports, named_secrets, packets, query, serial


QUERY = 0xF1
ENROLL = 0xF2
MARKER = "JRVS-WIRED-1"


def mapping_child(node, name):
    if isinstance(node, yaml.MappingNode):
        matches = [value for key, value in node.value
                   if isinstance(key, yaml.ScalarNode) and key.value == name]
        if len(matches) == 1:
            return matches[0]
    return None


def key_for_device(device_yaml, device_name, parent_secrets):
    if device_yaml.stem.casefold() != device_name.casefold():
        raise ValueError("The device YAML filename does not match the verified device name")
    try:
        doc = yaml.compose(device_yaml.read_text(encoding="utf-8-sig"), Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        raise ValueError("Device YAML is invalid") from None
    node = mapping_child(mapping_child(mapping_child(doc, "api"), "encryption"), "key")
    if not isinstance(node, yaml.ScalarNode) or node.tag != "!secret":
        raise ValueError("The selected device must declare api.encryption.key as a !secret reference")
    value, = named_secrets(device_yaml.parent / "secrets.yaml", parent_secrets, [node.value])
    try:
        key = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("The referenced native encryption key is invalid") from None
    if len(key) != 32 or not any(key):
        raise ValueError("The referenced native encryption key is invalid")
    return key


def capability(data, expected_name, expected_mac):
    if (len(data) != 4 or data[0] != MARKER or data[2] != expected_name
            or data[3].casefold() != expected_mac.casefold()):
        raise ValueError("Wired enrollment capability or full device identity does not match")
    return data[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--usb-serial", required=True)
    parser.add_argument("--device-name", required=True)
    parser.add_argument("--network-mac", required=True)
    parser.add_argument("--device-yaml", type=Path)
    parser.add_argument("--parent-secrets", type=Path)
    parser.add_argument("--check", action="store_true", help="Check capability and lock state only")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", args.network_mac):
        parser.error("Use a six-byte colon-separated network MAC")
    if not args.check and (not args.device_yaml or not args.parent_secrets):
        parser.error("Enrollment needs --device-yaml and --parent-secrets")
    port = next((p for p in list_ports.comports() if p.device.casefold() == args.port.casefold()), None)
    if not port or (port.serial_number or "").casefold() != args.usb_serial.casefold():
        raise ValueError("USB serial identity does not match")
    connection = serial.Serial(port=None, baudrate=115200, timeout=.15)
    connection.dtr = connection.rts = False
    connection.port = args.port
    with connection:
        info = query(connection, 3, 4)
        if info[:4] != ["Nabu Casa.Home Assistant Voice PE", "0.1.0", "ESP32-S3", args.device_name]:
            raise ValueError("USB project, firmware version, chip or device name does not match")
        status = capability(query(connection, QUERY, 4), args.device_name, args.network_mac)
        if status not in ("ready", "locked"):
            raise ValueError("Unexpected USB enrollment state")
        print("Physical USB identity verified. Enrollment state: " + status)
        if args.check or status == "locked":
            return
        key = key_for_device(args.device_yaml, args.device_name, args.parent_secrets)
        command(connection, ENROLL, [key])
        del key
        for kind, payload in packets(connection, 5):
            if kind != 4 or payload[:1] != bytes([ENROLL]):
                continue
            result = capability(fields(payload), args.device_name, args.network_mac)
            if result != "stored":
                raise ValueError("The PE declined wired enrollment")
            print("The PE confirmed persistence and activation of its native encryption key.")
            return
        raise ValueError("No enrollment acknowledgement. Use --check and verify encrypted reconnection.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(str(error))
