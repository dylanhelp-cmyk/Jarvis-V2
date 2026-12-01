"""Build the temporary, key-free USB enrollment firmware from the 0.1.0 release source."""

import argparse
from importlib import metadata
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
COMMIT = "72a801724c9b412d8ef0dde69abc54c3fd265481"
MARKER = b"JRVS-WIRED-1"


def replace_once(path, before, after):
    source = path.read_text(encoding="utf-8")
    if source.count(before) != 1:
        raise ValueError("Expected pinned source pattern missing from " + path.name)
    path.write_text(source.replace(before, after), encoding="utf-8")


def main():
    import esphome

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-cache", type=Path, help="Existing private ESPHome build root")
    args = parser.parse_args()
    if metadata.version("esphome") != "2026.6.0":
        raise ValueError("Use the ESPHome 2026.6.0 Python environment")
    local = Path(os.environ["LOCALAPPDATA"]).resolve()
    private = local / "Jarvis-V2" / "enrollment"
    private.mkdir(parents=True, exist_ok=True)
    source = Path(tempfile.mkdtemp(prefix="source-", dir=private))
    cache = (args.build_cache or (source / "build")).resolve()
    if not cache.is_relative_to(local) or cache.is_relative_to(ROOT):
        raise ValueError("Use a build cache inside the private LocalAppData tree")
    archive = subprocess.check_output(["git", "archive", COMMIT, "firmware"], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
        tree.extractall(source, filter="data")
    firmware = source / "firmware"
    installed = Path(esphome.__file__).parent / "components"
    for name in ("api", "improv_serial"):
        shutil.copytree(installed / name, firmware / "components" / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    replace_once(firmware / "jarvis.yaml", "components: [voice_kit, jarvis_voice]",
                 "components: [voice_kit, jarvis_voice, api, improv_serial]")
    # ESPHome's unprovisioned legacy server normally accepts plaintext. Withhold every
    # native API client until the key is loaded from NVS or written through wired USB.
    api = firmware / "components" / "api" / "api_server.cpp"
    replace_once(api, "if (this->socket_ && this->socket_->ready()) {",
                 "if (this->get_noise_ctx().has_psk() && this->socket_ && this->socket_->ready()) {")
    serial = firmware / "components" / "improv_serial" / "improv_serial_component.cpp"
    replace_once(serial, '#include "improv_serial_component.h"',
                 '#include "improv_serial_component.h"\n#include "esphome/components/api/api_server.h"')
    replace_once(serial, '  ESP_LOGV(TAG, "Byte: 0x%02X", byte);', "")
    entry = "bool ImprovSerialComponent::parse_improv_payload_(improv::ImprovCommand &command) {"
    shim = (ROOT / "tools" / "usb_enrollment.inc").read_text(encoding="utf-8")
    replace_once(serial, entry, entry + "\n" + shim)
    env = os.environ.copy()
    env["ESPHOME_BUILD_PATH"] = str(cache)
    log = source / "build.log"
    print(f"Building private USB-only firmware in {source}. Compiler log: {log}", flush=True)
    # This private copy uses the release's full dependency-lock checks and packager.
    with log.open("wb") as output:
        subprocess.run([sys.executable, str(firmware / "build.py")], env=env,
                       stdout=output, stderr=subprocess.STDOUT, check=True)
    dist = firmware / "dist"
    for image in dist.glob("*.bin"):
        if MARKER not in image.read_bytes():
            raise ValueError("Wired enrollment marker missing from " + image.name)
    print(f"Private USB-only firmware, release source {COMMIT}: {dist}")


if __name__ == "__main__":
    main()
