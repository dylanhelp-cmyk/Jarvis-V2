"""Publish tag-verified Voice PE artifacts through the direct GitHub raw endpoint."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, build_opener

from .build import PRODUCT, write_manifest


RAW = "https://raw.githubusercontent.com/dylanhelp-cmyk/Jarvis-V2"
OTA = f"{PRODUCT}.ota.bin"
MANIFEST = f"{PRODUCT}.manifest.json"


def release_files(dist, tag):
    manifest = json.loads((dist / MANIFEST).read_bytes())
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or tag != "v" + manifest["version"]:
        raise ValueError("The release tag must match the packaged firmware version")
    data = (dist / OTA).read_bytes()
    ota = manifest["builds"][0]["ota"]
    if (not data or data[0] != 0xE9
            or hashlib.sha256(data).hexdigest() != ota["sha256"]
            or hashlib.md5(data, usedforsecurity=False).hexdigest() != ota["md5"]):
        raise ValueError("The OTA bytes do not match the packaged manifest")
    return manifest, data


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def push_file(repo, branch, relative, message):
    git(repo, "add", "--", relative)
    git(repo, "-c", "user.name=github-actions[bot]",
        "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "--only", "-m", message, "--", relative)
    git(repo, "push", "origin", f"HEAD:refs/heads/{branch}")


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_hosted(manifest, data):
    tag = "v" + manifest["version"]
    url = manifest["builds"][0]["ota"]["path"]
    suffix = f"/releases/{tag}/{OTA}"
    if not re.fullmatch(re.escape(RAW) + "/[a-f0-9]{40}" + re.escape(suffix), url):
        raise ValueError("The OTA URL must pin a raw artifact commit for this version")
    opener = build_opener(DirectOnly())
    for attempt in range(8):
        try:
            with opener.open(url, timeout=20) as response:
                if response.status != 200 or response.read(len(data) + 1) != data:
                    raise ValueError("The direct OTA response does not match the CI image")
            return
        except HTTPError as exc:
            # A newly pushed commit may take a few seconds to reach the raw endpoint.
            if exc.code not in (404, 429, 500, 502, 503, 504) or attempt == 7:
                raise
        except (URLError, TimeoutError):
            if attempt == 7:
                raise
        time.sleep(5)


def mirror(dist, checkout, tag):
    manifest, data = release_files(dist, tag)
    relative = f"releases/{tag}/{OTA}"
    target = checkout / relative
    git(checkout, "pull", "--ff-only", "origin", "firmware-assets")
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError("An OTA image with different bytes already exists for this tag")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        push_file(checkout, "firmware-assets", relative, f"Publish {tag} Voice PE OTA image")
    # Re-runs select the original content commit even after newer versions are published.
    revision = git(checkout, "log", "-1", "--format=%H", "--", relative)
    manifest["builds"][0]["ota"]["path"] = f"{RAW}/{revision}/{relative}"
    verify_hosted(manifest, data)
    write_manifest(dist, manifest)


def publish_channel(dist, checkout, tag, channel):
    manifest, data = release_files(dist, tag)
    verify_hosted(manifest, data)
    git(checkout, "pull", "--ff-only", "origin", "main")
    relative = f"firmware/{channel}-manifest.json"
    target = checkout / relative
    contents = (dist / MANIFEST).read_bytes()
    if target.exists():
        current = json.loads(target.read_bytes())
        old = tuple(map(int, current["version"].split(".")))
        new = tuple(map(int, manifest["version"].split(".")))
        if old == new:
            if current != manifest:
                raise ValueError("Different manifests claim the same channel version")
            return
        if old > new:
            if channel == "stable":
                raise ValueError("The stable channel already contains a newer release")
            print("Keeping the newer preview release")
            return
    target.write_bytes(contents)
    push_file(checkout, "main", relative, f"Point {channel} Voice PE firmware at {tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("mirror", "preview", "stable"))
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if args.action == "mirror":
        mirror(args.dist, args.checkout, args.tag)
    else:
        publish_channel(args.dist, args.checkout, args.tag, args.action)


if __name__ == "__main__":
    main()
