"""Build and package the retail Voice PE firmware using the pinned ESPHome toolchain."""

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
NODE = "home-assistant-voice"
PRODUCT = "jarvis-voice-pe"
REPO = "https://github.com/dylanhelp-cmyk/Jarvis-V2"
ESPHOME = "2026.6.0"


def package(build_dir, dist, version):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Invalid firmware version {version!r}")
    release = f"{REPO}/releases/download/v{version}"
    dist.mkdir(parents=True, exist_ok=True)
    records = {}
    for kind in ("factory", "ota"):
        name = f"{PRODUCT}.{kind}.bin"
        src = build_dir / f"firmware.{kind}.bin"
        data = src.read_bytes()
        if not data or data[0] != 0xE9:
            raise ValueError(f"{src} is not an ESP boot image")
        if b"JRVS-WIRED-1" in data:
            raise ValueError("Wired enrollment images cannot be published as release assets")
        shutil.copyfile(src, dist / name)
        records[kind] = {
            # A local bundle can be served as a directory. The tag workflow replaces
            # the relative OTA path with the immutable HTTPS address of these bytes.
            "path": name if kind == "ota" else f"{release}/{name}",
            "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    records["factory"]["offset"] = 0
    records["ota"]["release_url"] = f"{REPO}/releases/tag/v{version}"
    records["ota"]["summary"] = f"Jarvis V2 {version} for Home Assistant Voice Preview Edition."
    manifest = {
        "name": "Jarvis V2 Voice PE",
        "version": version,
        "home_assistant_domain": "esphome",
        "new_install_prompt_erase": False,
        "builds": [{"chipFamily": "ESP32-S3", "parts": [records["factory"]], "ota": records["ota"]}],
    }
    write_manifest(dist, manifest)
    return manifest


def write_manifest(dist, manifest):
    manifest_path = dist / f"{PRODUCT}.manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    files = [dist / f"{PRODUCT}.{kind}.bin" for kind in ("factory", "ota")] + [manifest_path]
    checksums = [f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n" for file in files]
    (dist / "SHA256SUMS").write_bytes("".join(checksums).encode("ascii"))


def main():
    import yaml

    if importlib.metadata.version("esphome") != ESPHOME:
        raise SystemExit(f"Install esphome=={ESPHOME} or use ghcr.io/esphome/esphome:{ESPHOME}")
    config = ROOT / "jarvis.yaml"
    version = re.search(r'^    version: "(\d+\.\d+\.\d+)"$', config.read_text(encoding="utf-8"), re.MULTILINE)[1]
    tag = os.environ.get("GITHUB_REF", "")
    if tag.startswith("refs/tags/") and tag != "refs/tags/v" + version:
        raise SystemExit(f"Tag {tag} must match the firmware version v{version}")
    env = os.environ.copy()
    build_root = Path(env.get("ESPHOME_BUILD_PATH", ROOT / ".esphome" / "build")).resolve()
    env["ESPHOME_BUILD_PATH"] = str(build_root)
    # ESPHome prepares and can recreate the project during generation. Install the component-manager
    # lock after generation and before native compilation, including on clean CI runners.
    cmd = [sys.executable, "-m", "esphome", "compile", str(config)]
    subprocess.run([*cmd, "--only-generate"], check=True, env=env)
    project = build_root / NODE
    defines = (project / "src/esphome/core/defines.h").read_text(encoding="utf-8").splitlines()
    if "#define USE_API_NOISE" not in defines or "#define USE_API_NOISE_PSK_FROM_YAML" in defines:
        raise SystemExit("Public firmware requires a dynamic native encryption key")
    lock = ROOT / "dependencies.lock"
    shutil.copyfile(lock, project / "dependencies.lock")
    subprocess.run(cmd, check=True, env=env)
    if yaml.safe_load(lock.read_text()) != yaml.safe_load((project / "dependencies.lock").read_text()):
        raise SystemExit("ESP-IDF resolved different dependencies. Review the new lock before releasing.")
    package(project / ".pioenvs" / NODE, ROOT / "dist", version)
    print(f"Release assets are in {ROOT / 'dist'}")


if __name__ == "__main__":
    main()
