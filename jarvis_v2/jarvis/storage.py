"""Private app settings, audio cache, and persistent TLS identity."""

import datetime as dt
import hashlib
import ipaddress
import json
import math
import os
import re
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .voice_level import DEFAULT_BOOST_DB, PROFILE_VERSION, VoiceLevel


DEFAULTS = {
    "api_key": "", "voice": "vesper", "personality": (
        "You are Jarvis, a composed British home assistant. Speak concisely, "
        "with warmth and occasional understated wit."
    ), "greeting": "Yes sir, how can I help?", "idle_timeout": 30,
    "mic_gain": 2.0, "volume": 0.5, "voice_boost_db": DEFAULT_BOOST_DB,
}
VOICES = ("vesper", "ripple", "pearl", "quartz", "halo", "willow", "stone",
          "gleam", "meridian", "marin", "cedar", "ash", "ballad", "coral",
          "echo", "sage", "verse")


def atomic_write(path: Path, data: bytes):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def checked_settings(current, changes):
    if not isinstance(changes, dict) or changes.keys() - DEFAULTS.keys():
        raise ValueError("Unrecognized settings")
    result = {**current, **changes}
    if result["voice"] not in VOICES:
        raise ValueError("Choose a supported Live voice")
    for key, minimum, maximum in (("idle_timeout", 5, 600), ("mic_gain", 0.25, 16), ("volume", 0, 1),
                                  ("voice_boost_db", 0, 18)):
        value = result[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"{key} must be between {minimum} and {maximum}")
    for key, limit in (("greeting", 100), ("personality", 2000), ("api_key", 1024)):
        value = result[key]
        if not isinstance(value, str) or len(value) > limit or (key != "api_key" and not value.strip()):
            raise ValueError(f"Invalid {key}")
        result[key] = value.strip()
    return result


def checked_host(value):
    host = str(value).strip().lower().strip("[]")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                      for label in host.split(".")):
            raise ValueError("Enter the LAN hostname or IP address of Home Assistant")
        return host


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "state.json"
        self.data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self.data["settings"] = {**DEFAULTS, **self.data.get("settings", {})}
        self.data.setdefault("devices", {})
        self.data.setdefault("host", "homeassistant.local")
        self.data.setdefault("diagnostics", {})
        self.data.setdefault("cache", {})
        self.relevel_greeting()

    def save(self):
        atomic_write(self.path, json.dumps(self.data, allow_nan=False).encode())

    def audio(self):
        return self._read_audio(self.data["cache"].get("sha256", ""))

    def _read_audio(self, digest):
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            path = self.root / f"{digest}.pcm"
            if path.is_file():
                pcm = path.read_bytes()
                if hashlib.sha256(pcm).hexdigest() == digest:
                    return pcm
        return b""

    def relevel_greeting(self):
        cache = self.data["cache"]
        if not cache or (cache.get("level_version") == PROFILE_VERSION
                         and cache.get("voice_boost_db") == self.data["settings"]["voice_boost_db"]):
            return
        # The original verified clip was the only file saved by app versions before leveling.
        source = self._read_audio(cache.get("source_sha256", cache.get("sha256", "")))
        if source:
            self.save_audio(cache, source)

    def save_audio(self, settings, pcm):
        if not pcm or len(pcm) % 2 or len(pcm) > 256000:
            raise ValueError("Greeting must fit eight seconds of mono PCM")
        boost_db = self.data["settings"]["voice_boost_db"]
        processor = VoiceLevel(boost_db)
        playback = processor.process(pcm)
        source = hashlib.sha256(pcm).hexdigest()
        digest = hashlib.sha256(playback).hexdigest()
        atomic_write(self.root / f"{source}.pcm", pcm)
        if digest != source:
            atomic_write(self.root / f"{digest}.pcm", playback)
        self.data["cache"] = {k: settings[k] for k in ("voice", "greeting")}
        self.data["cache"].update(sha256=digest, source_sha256=source, voice_boost_db=boost_db,
                                  level_version=PROFILE_VERSION, levels=processor.levels())
        self.save()
        for candidate in self.root.glob("*.pcm"):
            if candidate.stem not in (digest, source) and re.fullmatch(r"[0-9a-f]{64}", candidate.stem):
                candidate.unlink(missing_ok=True)

    def tls(self, host, context=None):
        """Keep one private CA across app restarts and host-address changes."""
        now = dt.datetime.now(dt.timezone.utc)
        ca_file = self.root / "ca.pem"
        ca_key_file = self.root / "ca-key.pem"
        def name(cn):
            return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        def write_key(path, key):
            atomic_write(path, key.private_bytes(serialization.Encoding.PEM,
                         serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        def certificate(subject, issuer, key, days):
            return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days)))
        if ca_file.exists():
            ca = x509.load_pem_x509_certificate(ca_file.read_bytes())
            ca_key = serialization.load_pem_private_key(ca_key_file.read_bytes(), None)
        else:
            ca_key = ec.generate_private_key(ec.SECP256R1())
            ca_name = name("Jarvis V2 local device CA")
            ca = (certificate(ca_name, ca_name, ca_key, 3650)
                  .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                  .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
                  .sign(ca_key, hashes.SHA256()))
            write_key(ca_key_file, ca_key)
            atomic_write(ca_file, ca.public_bytes(serialization.Encoding.PEM))
        key = ec.generate_private_key(ec.SECP256R1())
        try:
            san = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            san = x509.DNSName(host)
        leaf = (certificate(name("Jarvis V2 audio"), ca.subject, key, 365)
                .add_extension(x509.SubjectAlternativeName([san]), False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(ca_key, hashes.SHA256()))
        key_file, cert_file = self.root / "server-key.pem", self.root / "server.pem"
        write_key(key_file, key)
        atomic_write(cert_file, leaf.public_bytes(serialization.Encoding.PEM))
        context = context or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_file, key_file)
        return context
