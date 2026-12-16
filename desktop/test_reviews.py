import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import reviews

PR = "https://github.com/example/catalog/pull/123"
SECOND = "https://github.com/example/mobile/pull/42"
HEAD = "a" * 40


class ReviewReaderTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve()
        self.state = self.home / "state"
        self.state.mkdir()
        self.config = self.home / "config"
        self.config.mkdir()
        self.owner = [{"url": PR, "tasks": ["catalog"], "final": False}]
        self.cache = {
            "schema": "fm-pr-health.v1",
            "prs": {PR: {"checks": [{"name": "build", "head": HEAD}]}},
            "notifications": {"pending": [PR], "swept_at": 123},
        }
        self.meta = self.state / "catalog.meta"
        self.meta.write_text(f"pr={PR}\nkind=ship\n")

    def test_park_never_assumes_lane_is_idle(self):
        (self.state / "catalog.check.sh").touch()
        self.assertEqual(
            reviews.local_parks(self.home, False, False)[0]["label"],
            "Chỉ theo dõi merge",
        )
        self.assertEqual(
            reviews.local_parks(self.home, True, False)[0]["label"], "Chờ xét park"
        )
        self.meta.write_text(f"pr={PR}\nkind=secondmate")
        self.assertFalse(reviews.local_parks(self.home, True, True))

    def test_park_continues_after_flag_is_off_and_recovers_from_pending(self):
        record = self.state / "catalog.review-park"
        for extra, expected in [
            ("pending=1", "check"),
            ("", "watch"),
            ("resume_error=123", "bad"),
        ]:
            record.write_text(f"pr={PR}\nhead={HEAD}\nparked_at=1700000000\n{extra}")
            row = reviews.local_parks(self.home, False, False)[0]
            self.assertEqual(row["group"], expected)
            self.assertIn("aaaaaaaaaa", row["note"])
        (self.state / "catalog.review-park-land").touch()
        self.assertEqual(
            reviews.local_parks(self.home, False, False)[0]["label"],
            "Chờ dọn sau merge",
        )

    def test_health_excludes_retired_preserves_pending_and_history(self):
        self.cache["prs"][SECOND] = {"final": True}
        warnings = []
        rows, sweep = reviews.health_rows(self.cache, self.owner, warnings)
        self.assertEqual((len(rows), sweep, warnings), (1, 123, []))
        self.assertEqual(rows[0]["group"], "check")
        self.assertIn("build", rows[0]["details"][0])
        self.owner.append({"url": SECOND, "tasks": ["mobile"], "final": False})
        self.cache["notifications"]["pending"] = []
        self.assertEqual(
            [r["group"] for r in reviews.health_rows(self.cache, self.owner, [])[0]],
            ["watch", "history"],
        )

    def test_missing_ownership_and_malformed_cache(self):
        warnings = []
        rows, _ = reviews.health_rows(self.cache, None, warnings)
        self.assertTrue(warnings)
        self.assertEqual(rows[0]["group"], "bad")
        warnings = []
        rows, _ = reviews.health_rows({}, self.owner, warnings)
        self.assertIn(reviews.NO_CACHE, warnings)
        self.assertEqual(rows[0]["group"], "check")

    def test_no_unsafe_links_or_sensitive_check_names(self):
        self.cache["prs"][PR]["checks"][0]["name"] = "token=private"
        self.assertNotIn(
            "private", json.dumps(reviews.health_rows(self.cache, self.owner, []))
        )
        self.assertFalse(
            reviews.entry("task", "file:///tmp/demo", "test", "watch")["url"]
        )
        self.assertFalse(
            reviews.entry(
                "task", "https://github.com.attacker.net/a/b/pull/1", "test", "watch"
            )["url"]
        )

    def test_read_only_inspection_distinguishes_enabled_from_watcher(self):
        (self.config / "pr-health-monitor").touch()
        (self.home / reviews.HEALTH_FILE).write_text(json.dumps(self.cache))

        def reader(home, machine, *args):
            if args == reviews.INBOX:
                return CompletedProcess(args, 0, b'{"wake_consumer":{"state":"down"}}')
            if args == reviews.OWNED:
                return CompletedProcess(args, 0, json.dumps(self.owner).encode())
            self.assertEqual(args, (*reviews.BASH, reviews.REGISTERED))
            return CompletedProcess(args, 1)

        with patch.object(reviews, "command", side_effect=reader):
            data = reviews.collect(self.home, "main", "health")
        self.assertTrue(data["enabled"])
        self.assertFalse(data["registered"])
        self.assertEqual(data["watcher"], "down")
        self.assertEqual(
            json.loads((self.home / reviews.HEALTH_FILE).read_text()), self.cache
        )

    def test_remote_list_offline_and_pending(self):
        with self.assertRaises(ValueError):
            reviews.remote_parks(None)
        with self.assertRaises(ValueError):
            reviews.collect(self.home, "vm-unregistered", "health")
        line = f"catalog\tPR {PR}\thead abcdef123456\tparked 2026-12-16T06:00Z\tparking; stop not yet confirmed"
        self.assertEqual(reviews.remote_parks(line.encode())[0]["group"], "check")
        with patch.object(reviews, "command", return_value=None):
            self.assertIsNone(reviews.flag(self.home, "vm-mini", "park-on-review"))
