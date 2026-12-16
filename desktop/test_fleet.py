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
