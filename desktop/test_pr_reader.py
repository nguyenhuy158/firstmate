import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pr_reader as reader

URL = "https://github.com/example/catalog/pull/128"
HEAD = "a" * 40
BASE = "b" * 40
NEW = "c" * 40
INFO = dict(
    title="Catalog",
    body="Mô tả",
    head=dict(sha=HEAD),
    base=dict(sha=BASE),
    changed_files=2,
    additions=3,
    deletions=1,
)
FILES = [
    dict(filename="a.py", additions=3, deletions=1, patch="@@\n-a\n+b"),
    dict(filename="asset.png", additions=0, deletions=0),
]


class ReaderTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.directory = self.home / "cache"
        self.login = "author"
        self.metadata = INFO.copy()
        self.files = FILES
        self.pages = []
        mock = patch.object(reader, "gh", side_effect=self.gh)
        mock.start()
        self.addCleanup(mock.stop)

    def gh(self, *args):
        if args == reader.IDENTITY:
            return self.login.encode()
        if "/files?" in args[0]:
            self.pages.append(args[0])
            return json.dumps(self.files).encode()
        return json.dumps(self.metadata).encode()

    def load(self, action="read", expected="", home=None, url=URL):
        return reader.read(home or self.home, self.directory, url, action, expected)

    def test_cache_usage_and_private_migration(self):
        with patch.object(Path, "home", return_value=self.home):
            self.directory = self.home / reader.LEGACY
            self.load()
            (original,) = self.directory.iterdir()
            self.directory = reader.cache_directory()
            self.assertEqual(self.directory, self.home / ".config/firstmate/cache/pr-reader")
            (self.directory / ("a" * 64 + ".json")).symlink_to(original)
            self.assertTrue(self.load()["cached"])
            self.assertEqual(len(self.pages), 1)
            stats = reader.usage(self.directory)
            self.assertEqual(stats["count"], 1)
            self.assertEqual(stats["size"], original.stat().st_size)
            self.assertEqual(stats["limit"], reader.MAX_BYTES * reader.MAX_ENTRIES)
            (self.directory / original.name).unlink()
            self.assertEqual(reader.usage(reader.cache_directory())["size"], 0)
            self.assertTrue(original.exists())

    def test_unsafe_storage_still_allows_direct_read(self):
        with patch.object(Path, "home", return_value=self.home):
            (self.home / ".config").symlink_to(self.home)
            self.directory = reader.cache_directory()
            self.assertIsNone(self.directory)
            self.assertTrue(reader.usage(self.directory)["error"])
            self.assertEqual(self.load()["warning"], reader.NOT_SAVED)

    def test_private_reuse_and_refresh(self):
        result = self.load()["data"]
        self.assertEqual(result["body"], "Mô tả")
        self.assertEqual(result["changes"][0]["patch"], "@@\n-a\n+b")
        self.assertEqual(result["changes"][1]["patch"], "")
        (entry,) = self.directory.iterdir()
        self.assertEqual(entry.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertTrue(self.load(expected=HEAD[:10])["cached"])
        self.assertEqual(len(self.pages), 1)
        self.metadata.update(body="updated")
        self.assertEqual(self.load(action="refresh")["data"]["body"], "updated")
        self.metadata.update(head=dict(sha=NEW))
        self.assertEqual(self.load(expected=NEW[:10])["data"]["head"], NEW)
        self.assertEqual(len(self.pages), 3)

    def test_symlink_and_login_change_do_not_reveal_cache(self):
        other = self.home / "other"
        other.mkdir(mode=0o700)
        self.directory.symlink_to(other)
        self.assertEqual(self.load()["warning"], reader.NOT_SAVED)
        self.assertFalse(list(other.iterdir()))
        self.directory.unlink()
        self.load()
        with patch.object(reader, "account", side_effect=["author", "second"]):
            self.assertEqual(self.load("refresh"), {"error": reader.LOGIN})

    def test_scope(self):
        self.load()
        self.load(home=self.home / "other")
        self.load(url=URL + "1")
        self.login = "other"
        self.load()
        self.assertEqual(len(self.pages), 4)
        self.assertEqual(len(list(self.directory.iterdir())), 4)

    def test_changed_during_fetch_never_cached(self):
        with patch.object(
            reader,
            "gh",
            side_effect=[
                b"author",
                json.dumps(INFO),
                json.dumps(FILES),
                json.dumps(dict(INFO, head=dict(sha=NEW))),
            ],
        ):
            self.assertEqual(self.load()["error"], reader.CHANGED)
        self.assertFalse(list(self.directory.iterdir()))

    def test_unavailable_stale_expiry_and_denied(self):
        data = self.load()["data"]
        with patch.object(reader, "fetch", side_effect=TimeoutError):
            result = self.load(action="refresh")
            self.assertEqual(result["data"], data)
            self.assertEqual(result["warning"], reader.STALE)
            with patch.object(
                reader.time, "time", return_value=data["fetched"] + reader.RETENTION
            ):
                self.assertNotIn("data", self.load())
        with patch.object(
            reader,
            "fetch",
            side_effect=subprocess.CalledProcessError(
                1, "gh", stderr=b"secret HTTP 404"
            ),
        ):
            self.assertEqual(self.load("refresh"), {"error": reader.UNAVAILABLE})
        self.assertFalse(list(self.directory.iterdir()))

    def test_account_cannot_be_verified(self):
        self.load()
        with patch.object(reader, "gh", side_effect=TimeoutError):
            self.assertEqual(self.load(), {"error": reader.LOGIN})

    def test_budget_missing_patch_paging_and_empty_body(self):
        with (
            patch.object(reader, "PAGE", 1),
            patch.object(reader, "MAX_PAGES", 2),
            patch.object(reader, "PATCH_LIMIT", 3),
        ):
            self.files = FILES[:1]
            self.metadata.update(changed_files=5, body=None)
            data = self.load()["data"]
            self.assertEqual(data["body"], "")
            self.assertEqual(len(data["changes"]), 2)
            self.assertTrue(data["changes"][0]["clipped"])
            self.assertTrue(self.pages[-1].endswith("page=2"))
        with patch.object(reader, "MAX_BYTES", 1):
            result = self.load("refresh")
            self.assertEqual(result["warning"], reader.NOT_SAVED)
            self.assertFalse(result["data"]["changes"])

    def test_bad_cache_cannot_prevent_live_use(self):
        self.load()
        (entry,) = self.directory.iterdir()
        entry.write_bytes(b"broken")
        self.assertEqual(self.load()["data"]["head"], HEAD)
        self.directory.chmod(0o755)
        self.assertEqual(self.load()["warning"], reader.NOT_SAVED)

    def test_cache_limit(self):
        with patch.object(reader, "MAX_ENTRIES", 2):
            self.load()
            self.load(url=URL + "1")
            self.load(url=URL + "2")
        self.assertEqual(len(list(self.directory.iterdir())), 2)

    def test_invalid_urls_never_call_gh(self):
        with patch.object(reader, "gh") as gh:
            for url in (
                URL + "?a=b",
                URL.replace("example", ".."),
                URL.replace("github.com", "invalid"),
                URL + "/files",
                "-h",
            ):
                with self.assertRaises(ValueError):
                    self.load(url=url)
            gh.assert_not_called()
