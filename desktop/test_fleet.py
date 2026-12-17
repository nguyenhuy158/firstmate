import sqlite3
import unittest
from unittest.mock import patch
import fleet


class OwnershipTest(unittest.TestCase):
    def test_pick_only_available_hosts(self):
        free = {"verdict": {"admit": True}}
        busy = {"verdict": {"admit": False}}
        with patch.object(fleet, "probe", side_effect=[free]) as check:
            self.assertEqual(fleet.select_owner(), fleet.MINI)
            check.assert_called_once_with(fleet.MINI)
        with patch.object(fleet, "probe", side_effect=[TimeoutError(), free]):
            self.assertEqual(fleet.select_owner(), fleet.SHARED)
        with patch.object(fleet, "probe", side_effect=[None, busy]):
            with self.assertRaises(RuntimeError):
                fleet.select_owner()

    def test_transfer_requires_expiry_and_checkpoint(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute(fleet.SCHEMA)
        task = "drill-0123456789abcdef"
        sha = "a" * 40

        def apply(template, owner=fleet.MINI, generation=1, checkpoint=sha):
            sql = fleet.statement(template, task, owner, generation, checkpoint)
            return db.execute(sql).fetchall()

        self.assertTrue(apply(fleet.CLAIM))
        with self.assertRaises(sqlite3.IntegrityError):
            apply(fleet.CLAIM, fleet.SHARED)
        self.assertTrue(apply(fleet.SAVE))
        self.assertFalse(apply(fleet.TAKE))
        db.execute("UPDATE fleet_drills SET expires=unixepoch()")
        self.assertFalse(apply(fleet.SAVE))
        self.assertFalse(apply(fleet.TAKE, checkpoint="b" * 40))
        self.assertTrue(apply(fleet.TAKE))
        self.assertFalse(apply(fleet.TAKE))
        self.assertFalse(apply(fleet.FINISH))
        self.assertFalse(apply(fleet.FINISH, fleet.SHARED))
        self.assertTrue(apply(fleet.FINISH, fleet.SHARED, 2))
        self.assertFalse(apply(fleet.SAVE, fleet.SHARED, 2))
        with self.assertRaises(ValueError):
            apply(fleet.SAVE, checkpoint="'")


class StreamTest(unittest.TestCase):
    def test_unavailable_d1_and_one_offline_machine(self):
        machines = [fleet.MINI, fleet.SHARED]

        def probe(machine, *_):
            return {fleet.hosts.ONLINE: machine != fleet.MINI}

        def collect(home, machine, *_):
            return [{"id": machine}]

        with (
            patch.object(fleet.hosts, "discover", return_value=machines),
            patch.object(fleet.hosts, "inspect_host", side_effect=probe),
            patch.object(fleet, "query", side_effect=TimeoutError()),
            patch.object(fleet.tasks, "collect", side_effect=collect),
            patch.object(fleet.maintenance, "collect", return_value={}),
            patch.object(fleet.quota, "collect", return_value=[]),
        ):
            with patch.object(fleet.task_journal, "capture", return_value=None) as capture:
                events = list(fleet.snapshot_events(archive=True))
            capture.assert_called_once()
            _, probes, reports = capture.call_args.args
            self.assertEqual(set(probes), {"main", *machines})
            self.assertEqual(set(reports), {"main", fleet.SHARED})
            self.assertEqual([e["value"] for e in events if e["kind"] == "journal"], [None])
        self.assertEqual(events[0]["value"], ["main", *machines])
        self.assertEqual([e["value"] for e in events if e["kind"] == "history"], [None])
        self.assertEqual(
            {e["home"] for e in events if e["kind"] == "tasks"}, {"main", fleet.SHARED}
        )
