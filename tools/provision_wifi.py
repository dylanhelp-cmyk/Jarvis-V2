"""Provision a known Voice PE through Improv Serial using existing ESPHome secrets."""

import argparse
from pathlib import Path
import sys
import time

import serial
from serial.tools import list_ports
import yaml


def named_secrets(source, parent, names):
    """Resolve only the named fields through the explicitly selected secrets files."""
    allowed = {source.resolve(), parent.resolve()}
    documents = {}

    def lookup(path, name, visited):
        key = (path.resolve(), name)
        if key in visited or key[0] not in allowed:
            return None
        visited.add(key)
        if key[0] not in documents:
            documents[key[0]] = yaml.compose(path.read_text(encoding="utf-8-sig"), Loader=yaml.BaseLoader)
        node = documents[key[0]]
        if isinstance(node, yaml.ScalarNode) and node.tag == "!include":
            return lookup(path.parent / node.value, name, visited)
        if not isinstance(node, yaml.MappingNode):
            return None
        # Explicit values take precedence over merge keys in either YAML order.
        for label, value in node.value:
            if label.value != name or not isinstance(value, yaml.ScalarNode):
                continue
            if value.tag == "!secret":
                return lookup(parent, value.value, visited)
            if value.tag == "tag:yaml.org,2002:str":
                return value.value
        for label, value in node.value:
            if label.value == "<<" and isinstance(value, yaml.ScalarNode) and value.tag == "!include":
                return lookup(path.parent / value.value, name, visited)
        return None
    values = []
    try:
        for name in names:
            value = lookup(source, name, set()) if source.is_file() else None
            if value is None and parent.is_file():
                value = lookup(parent, name, set())
            if not value:
                raise ValueError("A required ESPHome secret is missing")
            values.append(value.encode("utf-8"))
    except yaml.YAMLError:
        raise ValueError("The ESPHome secrets file contains invalid YAML") from None
    return values


def wifi_secrets(source, parent):
    values = named_secrets(source, parent, ("wifi_ssid", "wifi_password"))
    if len(values[0]) > 32 or len(values[1]) > 64:
        raise ValueError("Configured Wi-Fi credential lengths are invalid")
    return values


def command(device, code, values=()):
    body = b"".join(bytes([len(value)]) + value for value in values)
    rpc = bytes([code, len(body)]) + body
    frame = b"IMPROV" + bytes([1, 3, len(rpc)]) + rpc
    device.write(frame + bytes([sum(frame) & 255]) + b"\n")


def packets(device, seconds):
    buf = bytearray()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        buf.extend(device.read(max(1, min(device.in_waiting, 4096))))
        while True:
            at = buf.find(b"IMPROV\x01")
            if at < 0:
                del buf[:-6]
                break
            del buf[:at]
            if len(buf) < 9:
                break
            size = 10 + buf[8]
            if len(buf) < size:
                break
            if sum(buf[:size - 1]) & 255 != buf[size - 1]:
                del buf[0]
                continue
            yield buf[7], bytes(buf[9:size-1])
            del buf[:size]


def fields(payload):
    if len(payload) < 2:
        return []
    end = payload[1] + 2
    # ESPHome includes a NUL outside the RPC data in its serial response.
    if len(payload) < end or payload[end:] not in (b"", b"\x00"):
        return []
    values = []
    i = 2
    while i < end:
        size = payload[i]
        if i + 1 + size > end:
            return []
        values.append(payload[i + 1:i + 1 + size].decode(errors="replace"))
        i += 1 + size
    return values


def query(device, code, kind):
    # Improv may start several seconds after the serial port appears.
    for attempt in range(4):
        command(device, code)
        for packet_kind, payload in packets(device, 2):
            if packet_kind != kind:
                continue
            if kind == 1 and len(payload) == 1:
                return payload[0]
            if kind == 4 and payload[:1] == bytes([code]):
                data = fields(payload)
                if len(data) >= 4:
                    return data
    raise ValueError("No Improv response received for query " + str(code))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--usb-serial", required=True)
    parser.add_argument("--device-name", required=True, help="Expected Improv device name")
    parser.add_argument("--secrets", required=True, type=Path)
    parser.add_argument("--parent-secrets", required=True, type=Path)
    args = parser.parse_args(argv)
    usb = next((p for p in list_ports.comports() if p.device.casefold() == args.port.casefold()), None)
    if not usb or (usb.serial_number or "").casefold() != args.usb_serial.casefold():
        raise ValueError("USB serial identity does not match the intended Voice PE")
    dev = serial.Serial(port=None, baudrate=115200, timeout=.15)
    dev.dtr = dev.rts = False
    dev.port = args.port
    with dev:
        data = query(dev, 3, 4)
        if data[3] != args.device_name or data[2] != "ESP32-S3":
            raise ValueError("Improv device identity does not match")
        state = query(dev, 2, 1)
        if state == 4:
            print("The PE is already connected to Wi-Fi.")
            return
        if state != 2:
            raise ValueError("PE is not ready for Wi-Fi provisioning")
        command(dev, 1, wifi_secrets(args.secrets, args.parent_secrets))
        for kind, payload in packets(dev, 50):
            if kind == 1 and payload == b"\x04":
                print("The PE confirmed its Wi-Fi connection.")
                return
            if kind == 2 and any(payload):
                raise ValueError("Improv reported Wi-Fi provisioning error " + str(payload[0]))
        raise ValueError("Wi-Fi connection was not confirmed before the deadline")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
