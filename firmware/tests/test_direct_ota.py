import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from firmware import build, release


class ServedImage(io.BytesIO):
    status = 200


class DirectOTATests(unittest.TestCase):
    def test_release_bytes_and_channels_across_retries(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / "channels"
            remote = root / "origin.git"
            store = root / "store"
            repo.mkdir()
            release.git(repo, "init", "-b", "main")
            (repo / "firmware").mkdir()
            (repo / "firmware" / "README").write_text("Firmware channels")
            release.git(repo, "add", "firmware/README")
            release.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-m", "Initialize test")
            release.git(repo, "branch", "firmware-assets")
            release.git(root, "clone", "--bare", str(repo), str(remote))
            release.git(repo, "remote", "add", "origin", str(remote))
            release.git(root, "clone", "-b", "firmware-assets", str(remote), str(store))

            def serve(url, timeout):
                revision, path = url.removeprefix(release.RAW + "/").split("/", 1)
                return ServedImage(subprocess.check_output(["git", "-C", str(remote), "show", f"{revision}:{path}"]))

            files = {}
            with patch.object(release, "build_opener") as client:
                client.return_value.open.side_effect = serve
                for version in ("0.1.2", "0.1.3"):
                    tag = "v" + version
                    for kind in ("factory", "ota"):
                        (root / f"firmware.{kind}.bin").write_bytes(b"\xe9" + (kind + version).encode())
                    dist = root / version
                    build.package(root, dist, version)
                    release.mirror(dist, store, tag)
                    files[tag] = (dist / release.MANIFEST).read_bytes()
                    release.publish_channel(dist, repo, tag, "preview")
                stable = repo / "firmware" / "stable-manifest.json"
                self.assertFalse(stable.exists())
                release.mirror(root / "0.1.2", store, "v0.1.2")
                self.assertEqual((root / "0.1.2" / release.MANIFEST).read_bytes(), files["v0.1.2"])
                release.publish_channel(root / "0.1.2", repo, "v0.1.2", "preview")
                preview = repo / "firmware" / "preview-manifest.json"
                self.assertEqual(preview.read_bytes(), files["v0.1.3"])
                release.publish_channel(root / "0.1.2", repo, "v0.1.2", "stable")
                self.assertEqual(stable.read_bytes(), files["v0.1.2"])

                client.return_value.open.side_effect = lambda *a, **kw: ServedImage(b"changed")
                with self.assertRaisesRegex(ValueError, "does not match"):
                    release.publish_channel(root / "0.1.3", repo, "v0.1.3", "stable")
                self.assertEqual(stable.read_bytes(), files["v0.1.2"])

                manifest = json.loads(files["v0.1.3"])
                client.return_value.open.side_effect = HTTPError("https://example.com", 302, "Found", {}, None)
                with self.assertRaises(HTTPError):
                    release.verify_hosted(manifest, b"ignored")
                self.assertIsNone(release.DirectOnly().redirect_request(None, None, 302, "", {}, "https://example.com"))
