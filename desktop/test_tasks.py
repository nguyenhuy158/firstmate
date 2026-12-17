import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import tasks


class TaskTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.state = self.home / "state"
        self.state.mkdir()
        self.bin = self.home / "bin"
        self.run = Mock(side_effect=AssertionError("Unexpected command"))
        self.summary = {
            "home": str(self.home),
            "schema": "fm-secondmate-home-summary.v1",
            "hold_classifier_schema": "fm-captain-hold-buckets.v1",
            "valid": True,
            "generated_epoch": int(time.time()),
            "active_children": [
                {
                    "id": "task-1",
                    "name": "Tìm kiếm",
                    "state": "working",
                    "repo": "catalog",
                }
            ],
            "endpoints": [
                {"id": "task-1", "state": "working"},
                {"id": "docs", "state": "blocked"},
            ],
            "holds": [{"id": "docs", "title": "Bản xem trước"}],
            "decisions_open": [{"id": "docs", "verb": "blocked"}],
            "landed": [
                {
                    "id": "release",
                    "title": "Phát hành",
                    "completion": {"date": "2026-11-01"},
                    "pr_url": "https://github.com/example/catalog/pull/10",
                }
            ],
        }

    def local_rows(self):
        (self.state / "home-summary.json").write_text(json.dumps(self.summary))
        rows = tasks.collect(self.home, "main", self.run, self.bin)
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        return {row["id"]: row for row in rows}

    def test_latest_event_is_newest_stamp_not_listed_last(self):
        (self.state / "task-1.status").write_text("paused [at=1700000030]: note\n")
        self.summary["queued"] = [
            {"id": "task-1", "decision_epoch": 1700000100, "retry_epoch": 1700000050}
        ]
        row = self.local_rows()["task-1"]
        self.assertEqual(row["event"], "needs-decision")
        self.assertEqual(row["updated"], "2023-11-14 22:15 UTC")
        self.assertEqual(
            [stamp for _, stamp in row["timeline"]],
            [1700000100, 1700000050, 1700000030],
        )

    def test_skew_is_checked_within_each_source(self):
        (self.state / "task-1.status").write_text("working [at=1700000030]: note\n")
        self.summary["queued"] = [
            {"id": "task-1", "started_epoch": 1700000100, "completed_epoch": 1700000200}
        ]
        self.assertFalse(self.local_rows()["task-1"]["skewed"])
        self.summary["queued"] = [
            {"id": "task-1", "assigned_epoch": 1700000200, "received_epoch": 1700000100}
        ]
        self.assertTrue(self.local_rows()["task-1"]["skewed"])

    def test_retry_decision_and_reassign_are_not_skew(self):
        self.summary["queued"] = [
            {"id": "task-1", "retry_epoch": 1700000050, "decision_epoch": 1700000100},
            {"id": "docs", "started_epoch": 1700000200, "assigned_epoch": 1700000300},
        ]
        rows = self.local_rows()
        self.assertFalse(rows["task-1"]["skewed"])
        self.assertFalse(rows["docs"]["skewed"])

    def test_states_details_and_sanitized_log(self):
        (self.state / "task-1.meta").write_text("branch=feat/catalog\n")
        (self.state / "task-1.status").write_text(
            "working [at=1700000000]: private note\npaused [wait=job] [at=1700000060]: private note"
        )
        rows = self.local_rows()
        self.assertEqual(
            {k: v["state"] for k, v in rows.items()},
            {"task-1": "working", "docs": "blocked", "release": "done"},
        )
        self.assertEqual(rows["task-1"]["branch"], "feat/catalog")
        self.assertEqual(rows["task-1"]["event"], "paused")
        self.assertEqual(rows["task-1"]["updated"], "2023-11-14 22:14 UTC")
        self.assertNotIn("private note", json.dumps(rows))
        self.assertEqual(rows["release"]["project"], "catalog")
        self.assertEqual(rows["release"]["updated"], "2026-11-01")
        self.assertEqual(
            rows["release"]["pr"], "https://github.com/example/catalog/pull/10"
        )

    def test_decision_precedes_block_even_with_multiple_open_keys(self):
        self.summary["decisions_open"] = [
            {"id": "docs", "verb": "needs-decision"},
            {"id": "docs", "verb": "blocked"},
            {"id": "task-1", "verb": "captain-hold"},
        ]
        rows = self.local_rows()
        self.assertEqual(rows["docs"]["state"], "needs-decision")
        self.assertEqual(rows["task-1"]["state"], "needs-decision")

    def test_unknown_when_stale_inconsistent_future_or_missing(self):
        for delta, valid in [(-tasks.MAX_AGE - 1, True), (60, True), (0, False)]:
            self.summary.update(generated_epoch=int(time.time()) + delta, valid=valid)
            rows = self.local_rows()
            self.assertEqual(rows["task-1"]["state"], "unknown")
            self.assertEqual(rows["docs"]["state"], "unknown")
            self.assertEqual(rows["docs"]["stale"], delta != 0)
            self.assertEqual(rows["docs"]["unverified"], not valid)
            self.assertEqual(rows["release"]["state"], "done")
        self.summary.update(
            valid=True,
            generated_epoch=int(time.time()),
            endpoints=[],
            active_children=[{"id": "task-1"}],
        )
        self.assertEqual(self.local_rows()["task-1"]["state"], "unknown")

    def test_missing_or_malformed_evidence_never_counts_as_work(self):
        self.summary.update(
            active_children=[], endpoints=[{"id": "task-1", "state": ["working"]}]
        )
        (self.state / "task-1.status").write_text(
            "working [at=1700000000]: not a current state"
        )
        rows = self.local_rows()
        self.assertEqual(rows["task-1"]["state"], "unknown")
        self.assertEqual(rows["task-1"]["event"], "working")
        self.summary["endpoints"] = None
        with self.assertRaises(ValueError):
            self.local_rows()

    def test_no_secrets_paths_or_managers(self):
        self.summary["queued"] = [
            {"id": "../escape"},
            {"id": "coordinator"},
            {"id": "access", "title": "password hidden", "repo": "secret-value"},
        ]
        self.summary["landed"][0]["pr_url"] = (
            "https://github.com/example/catalog/pull/10?token=hidden"
        )
        (self.state / "coordinator.meta").write_text("kind=secondmate")
        (self.state / "access.meta").write_text("branch=feat/token-hidden\n")
        (self.home / "outside").write_text("branch=hidden")
        (self.state / "docs.meta").symlink_to(self.home / "outside")
        rows = self.local_rows()
        self.assertNotIn("../escape", rows)
        self.assertNotIn("coordinator", rows)
        self.assertNotIn("hidden", json.dumps(rows))
        self.assertEqual(rows["access"]["project"], "")
        self.assertEqual(rows["docs"]["branch"], "")

    def test_bounded_remote_read_and_identity(self):
        (self.state / "vm-mini.meta").write_text("home=/srv/fleet\n")
        (self.state / "task-1.meta").write_text("branch=local")
        self.summary["home"] = "/srv/fleet"
        run = Mock(return_value=json.dumps(self.summary))
        rows = tasks.collect(self.home, "vm-mini", run, self.bin)
        run.assert_called_once_with(
            self.bin / "fm-on.sh",
            "vm-mini",
            "fm-remote-file.sh",
            "get",
            "state/home-summary.json",
            str(tasks.MAX_BYTES),
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(
            all(row["machine"] == "vm-mini" and not row["branch"] for row in rows)
        )
        self.summary["home"] = "/srv/other"
        run.return_value = json.dumps(self.summary)
        with self.assertRaises(ValueError):
            tasks.collect(self.home, "vm-mini", run, self.bin)
        with self.assertRaises(ValueError):
            tasks.collect(self.home, "-bad", self.run, self.bin)
