import hashlib
import io
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import updater as update


def release(version, content=b"zip"):
    tag = f"desktop-v{version}"
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "body": "Test release",
        "assets": [
            {
                "name": "Firstmate-macos-arm64.zip",
                "browser_download_url": f"https://github.com/nguyenhuy158/firstmate/releases/download/{tag}/Firstmate-macos-arm64.zip",
                "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
            }
        ],
    }


class ReleaseTest(unittest.TestCase):
    def test_only_newer_stable_desktop_release(self):
        releases = [
            release("1.10.0"),
            release("1.9.0"),
            dict(release("1.11.0"), prerelease=True),
            dict(release("2.0.0"), draft=True),
            dict(release("3.0.0"), tag_name="v3.0.0"),
        ]
        with patch.object(update, "fetch", return_value=json.dumps(releases)):
            found = update.run("check", "1.9.0")
            self.assertEqual(found["version"], "1.10.0")
            self.assertTrue(found["available"])
            self.assertFalse(update.run("check", "1.10.0")["available"])
            self.assertFalse(update.run("check", "1.10.1")["available"])
            with self.assertRaises(update.UpdateError):
                update.run("install", "1.9.0", "77", "1.9.9")

    def test_reject_wrong_url_bad_hash_and_path_traversal(self):
        item = release("1.1.0")
        with patch.object(update, "fetch", return_value=b"tampered") as fetch:
            with self.assertRaises(update.UpdateError):
                update.download(item)
            item["assets"][0]["browser_download_url"] = "https://example.org/payload"
            with self.assertRaises(update.UpdateError):
                update.download(item)
            fetch.assert_called_once()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("Firstmate.app/../file", "invalid")
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(update.UpdateError):
                update.unpack(data.getvalue(), Path(folder))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_offline_keeps_installed_bundle(self):
        with (
            patch.object(update.request, "build_opener") as opener,
            patch.object(update, "stage") as stage,
        ):
            opener.return_value.open.side_effect = OSError("offline")
            for action in ("check", "install"):
                with self.assertRaisesRegex(update.UpdateError, "GitHub"):
                    update.run(action, "1.0.0")
            stage.assert_not_called()

    def test_reject_wrong_install_target(self):
        with (
            patch.object(update, "app_running", return_value=False),
            patch.object(update, "download") as fetch,
        ):
            with self.assertRaises(update.UpdateError):
                update.stage(release("1.0.0"), 17, "0.9.0", "1.0.0")
            fetch.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "Requires macOS codesign and renamex_np")
class BundleTest(unittest.TestCase):
    def make_bundle(self, bundle, version):
        binary = bundle / "Contents/MacOS/Firstmate"
        binary.parent.mkdir(parents=True)
        shutil.copy("/usr/bin/true", binary)
        helper = bundle / update.HELPER
        helper.parent.mkdir(parents=True)
        shutil.copy(update.__file__, helper)
        manifest = {
            "CFBundleIdentifier": "io.github.firstmate.fleet",
            "CFBundleExecutable": "Firstmate",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
        }
        (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(manifest))
        subprocess.run(
            ["/usr/bin/codesign", "--force", "--sign", "-", bundle],
            check=True,
            capture_output=True,
        )

    def test_zip_roundtrip_and_atomic_launch_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            original = root / "Firstmate.app"
            built = root / "build/Firstmate.app"
            archive = root / "Firstmate-macos-arm64.zip"
            self.make_bundle(original, "0.9.0")
            self.make_bundle(built, "1.0.0")
            subprocess.run(
                [
                    "/usr/bin/ditto",
                    "-c",
                    "-k",
                    "--keepParent",
                    "--norsrc",
                    built,
                    archive,
                ],
                check=True,
            )
            data = archive.read_bytes()
            profile = patch.object(Path, "home", return_value=root)
            profile.start()
            self.addCleanup(profile.stop)
            staging = update.storage.directory(update.storage.UPDATES)
            work = Path(tempfile.mkdtemp(dir=staging, prefix=update.STAGE_PREFIX))
            with (
                patch.object(update, "TARGET", original),
                patch.object(update, "fetch", return_value=data),
            ):
                with (
                    patch.object(update, "__file__", str(original / update.HELPER)),
                    patch.object(update, "app_running", return_value=True),
                    patch.object(update.platform, "machine", return_value="arm64"),
                    patch.object(update.tempfile, "mkdtemp", return_value=str(work)),
                    patch.object(update, "subprocess", wraps=subprocess) as processes,
                ):
                    popen = processes.Popen = Mock()
                    update.stage(release("1.0.0", data), 77, "0.9.0", "1.0.0")
                    self.assertEqual(
                        popen.call_args.args[0],
                        [
                            sys.executable,
                            "-I",
                            "-B",
                            str(original / update.HELPER),
                            "_apply",
                            str(work),
                            "77",
                            "0.9.0",
                            "1.0.0",
                        ],
                    )
                    self.assertTrue(popen.call_args.kwargs["start_new_session"])
                candidate = work / original.name
                update.verify(candidate, "1.0.0")
                with self.assertRaises(update.UpdateError):
                    update.verify(candidate, "2.0.0")
                with patch.object(
                    update, "launch", side_effect=[OSError("cannot launch"), None]
                ) as launch:
                    with self.assertRaises(OSError):
                        update.replace(candidate, "0.9.0", "1.0.0")
                    self.assertEqual(launch.call_count, 2)
                update.verify(original, "0.9.0")
                with (
                    patch.object(update, "launch"),
                    patch.object(update, "app_running", return_value=False),
                ):
                    update.apply(work, 77, "0.9.0", "1.0.0")
                update.verify(original, "1.0.0")
                self.assertFalse(work.exists())
