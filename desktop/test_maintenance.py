from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import maintenance
import tasks

MINI = "vm-mini"
OTHER = "vm-techcoop"


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        environment = patch.dict("os.environ", HOME=str(self.home))
        environment.start()
        self.addCleanup(environment.stop)
        state = self.home / "state"
        state.mkdir()
        self.db = state / "desktop-work.sqlite3"
        registry = self.home / "data/secondmates.md"
        registry.parent.mkdir()
        registry.write_text(
            "".join(
                f"- {machine} - Build (host: mini; root: /repo; home: /mate; scope: build; projects: ; added 2026-12-16)\n"
                for machine in (MINI, OTHER)
            )
        )

    def test_persistent_and_resumes_only_after_healthcheck(self):
        self.assertTrue(maintenance.change(self.home, MINI, "pause")["ok"])
        with maintenance.admission(self.home, MINI) as allowed:
            self.assertFalse(allowed)
        for machine in (OTHER, "main"):
            with maintenance.admission(self.home, machine) as allowed:
                self.assertTrue(allowed)
        self.assertTrue(maintenance.collect(Path(str(self.home)), MINI)["maintenance"])
        with patch.object(maintenance, "healthy", side_effect=[False, True]):
            self.assertFalse(maintenance.change(self.home, MINI, "resume")["ok"])
            self.assertTrue(maintenance.collect(self.home, MINI)["maintenance"])
            self.assertTrue(maintenance.change(self.home, MINI, "resume")["ok"])
        self.assertFalse(maintenance.collect(self.home, MINI)["maintenance"])

    def test_toggle_waits_for_active_handoff(self):
        started = threading.Event()

        def toggle():
            started.set()
            return maintenance.change(self.home, MINI, "pause")

        with ThreadPoolExecutor(max_workers=1) as pool:
            with maintenance.admission(self.home, MINI) as allowed:
                self.assertTrue(allowed)
                future = pool.submit(toggle)
                self.assertTrue(started.wait(2))
                self.assertFalse(future.done())
            self.assertTrue(future.result(timeout=2)["ok"])
        with maintenance.admission(self.home, MINI) as allowed:
            self.assertFalse(allowed)

    def test_missing_or_unreadable_jobs_never_confirms_idle(self):
        maintenance.change(self.home, MINI, maintenance.PAUSE)
        for source in (None, b"", b"invalid sqlite"):
            with self.subTest(source=source):
                if source is not None:
                    self.db.write_bytes(source)
                current = maintenance.collect(self.home, MINI)
                self.assertTrue(current.get("maintenance_error"))
                self.assertNotIn("in_flight", current)
                if source is None:
                    self.assertFalse(self.db.exists())

    def test_unconfirmed_visible_after_disconnect_and_no_unverified_idle(self):
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                db.execute("CREATE TABLE jobs(id TEXT, machine TEXT, state TEXT)")
                db.executemany(
                    "INSERT INTO jobs VALUES (?,?,?)",
                    [
                        ("1234567890abcdef", MINI, "uncertain"),
                        ("2222222222222222", MINI, "received"),
                        ("3333333333333333", MINI, "done"),
                        ("4444444444444444", OTHER, "working"),
                        ("5555555555555555", MINI, "queued"),
                    ],
                )
        maintenance.change(self.home, MINI, "pause")
        current = maintenance.collect(self.home, MINI)
        self.assertEqual(current["in_flight"], ["1234567890abcdef", "2222222222222222"])
        summary = {
            "home": str(self.home),
            "schema": tasks.SCHEMA,
            "hold_classifier_schema": tasks.CLASSIFIER,
            "generated_epoch": int(time.time()) - 1,
            "valid": True,
        }
        (self.home / tasks.SUMMARY).write_text(json.dumps(summary))
        with self.assertRaises(ValueError):
            tasks.collect(self.home, "main", None, self.home, current["since"])

    def test_bad_targets_and_marker_denied(self):
        for machine in ("../bad", "main", "other"):
            self.assertFalse(maintenance.change(self.home, machine, "pause")["ok"])
        marker = maintenance.location(self.home, MINI, maintenance.PAUSED)
        marker.symlink_to(self.db)
        self.assertTrue(maintenance.collect(self.home, MINI)["maintenance_error"])
        with self.assertRaises(ValueError), maintenance.admission(self.home, MINI):
            self.fail("invalid maintenance marker admitted")
