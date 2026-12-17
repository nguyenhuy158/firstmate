from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import task_journal as journal
import tasks as t

BASE = 1700000000
MINI = "vm-mini"
SHARED = "vm-techcoop"


def task(now, machine=MINI, state=t.WORKING, events=(), skewed=False):
    return dict(
        id="search",
        machine=machine,
        worker="worker-1",
        project="catalog",
        state=state,
        pr="",
        epoch=BASE + now,
        observed=t.timestamp(BASE + now),
        updated="",
        event="",
        title="sensitive request",
        branch="sensitive branch",
        stale=False,
        unverified=False,
        timeline=[(key, BASE + stamp) for key, stamp in events],
        skewed=skewed,
    )


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def read(self, seconds, *rows, offline=False):
        probes = {
            MINI: {"online": not offline, "checked": BASE + seconds},
            SHARED: {"online": True, "checked": BASE + seconds},
        }
        reports = {row["machine"]: [row] for row in rows}
        return journal.collect(self.db, probes, reports, BASE + seconds, 60)

    def test_unique_after_handoff_and_delayed_state(self):
        self.read(0, task(0))
        report = self.read(20, task(12), task(15, SHARED, t.DECISION))
        self.assertEqual(len(report["cards"]), 1)
        card = report["cards"][0]
        self.assertEqual((card["machine"], card["alert"]), (SHARED, journal.CHECK))
        self.assertEqual(report["events"][0]["attempt"], 2)
        self.read(21, task(21, SHARED, t.DONE))
        later = self.read(22, task(13))["cards"][0]
        self.assertEqual((later["machine"], later["state"]), (SHARED, t.DONE))

    def test_delayed_queue_does_not_replace_current_work(self):
        self.read(20, task(20))
        late = self.read(25, task(5, state=t.QUEUED))
        self.assertEqual(late["cards"][0]["state"], t.WORKING)
        empty = journal.collect(
            self.db, {MINI: {"online": True}}, {MINI: []}, BASE + 30, 60
        )
        self.assertEqual(empty["cards"], [])
        self.assertEqual(self.read(32, offline=True)["cards"], [])

    def test_duration_per_attempt_and_repeated_events(self):
        events = [
            (t.CREATED, 0),
            (t.ASSIGNED, 20),
            (t.RECEIVED, 25),
            (t.WORKING, 40),
            (t.WORKING, 40),
            (t.BLOCKED, 80),
            (t.WORKING, 110),
            (t.DONE, 180),
        ]
        row = task(180, state=t.DONE, events=events)
        self.read(180, row)
        result = self.read(181, row)["events"]
        self.assertEqual(len(result), 7)
        self.assertEqual(sum(e["duration"] or 0 for e in result if e["waiting"]), 70)
        self.assertEqual(
            sum(e["duration"] or 0 for e in result if not e["waiting"]), 110
        )
        events.extend([(t.RETRY, 200), (t.WORKING, 201)])
        result = self.read(205, task(205, events=events))["events"]
        self.assertEqual(result[0]["attempt"], 2)
        self.assertEqual(result[1]["duration"], 1)

    def test_attempt_number_survives_history_window(self):
        self.read(0, task(0))
        self.read(20, task(20, SHARED))
        for index in range(journal.HISTORY_LIMIT - 1):
            other = task(30, events=[(t.WORKING, 30)])
            other["id"] = "filler-%d" % index
            self.read(30 + index, other)
        shown = [e for e in self.read(900)["events"] if e["id"] == "search"]
        self.assertEqual([e["attempt"] for e in shown], [2])

    def test_clock_skew_between_milestones_never_implies_wait(self):
        events = [(t.ASSIGNED, 200), (t.RECEIVED, 100)]
        report = self.read(400, task(400, state=t.QUEUED, events=events, skewed=True))
        self.assertTrue(all(e["duration"] is None for e in report["events"]))
        self.assertTrue(all(not e["measured"] for e in report["events"]))
        self.assertEqual(report["cards"][0]["alert"], "")

    def test_missing_or_skewed_stamps_never_imply_duration(self):
        events = [(t.WORKING, 100), (t.DONE, 80)]
        report = self.read(105, task(105, state=t.DONE, events=events, skewed=True))
        self.assertTrue(all(e["duration"] is None for e in report["events"]))

    def test_older_status_history_after_row_milestones_is_still_measured(self):
        events = [(t.WORKING, 200), (t.DONE, 300), (t.WORKING, 100)]
        report = self.read(400, task(400, state=t.DONE, events=events))
        self.assertTrue(all(e["measured"] for e in report["events"]))
        self.assertIn(100, [e["duration"] for e in report["events"]])

    def awaiting_alert(self, events):
        self.read(0, task(0, state=t.QUEUED, events=events))
        step = journal.POLL_GAP - 10
        for now in range(step, journal.DEFAULT_THRESHOLD + 2 * step, step):
            card = self.read(now, task(now, state=t.QUEUED, events=events))["cards"][0]
        return card["alert"]

    def test_reassign_after_older_working_status_awaits_acceptance(self):
        events = [(t.ASSIGNED, 0), (t.WORKING, -100)]
        self.assertEqual(self.awaiting_alert(events), journal.NOT_ACCEPTED)

    def test_equal_stamps_keep_listed_order(self):
        events = [(t.ASSIGNED, 0), (t.RECEIVED, 0)]
        self.assertEqual(self.awaiting_alert(events), "")

    def test_no_progress_sleep_gap_network_and_recovery(self):
        self.read(0, task(0))
        wake = journal.POLL_GAP + 10
        self.assertFalse(self.read(wake, task(wake))["cards"][0]["alert"])
        card = self.read(wake + 61, task(wake + 61))["cards"][0]
        self.assertEqual(
            (card["state"], card["alert"]), (t.WORKING, journal.NO_PROGRESS)
        )
        report = self.read(wake + 80, task(wake + 80, events=[(t.PROGRESS, wake + 78)]))
        self.assertFalse(report["cards"][0]["alert"])
        offline = self.read(wake + 90, offline=True)["cards"][0]
        self.assertEqual(offline["alert"], journal.OFFLINE)
        self.assertEqual(offline["state"], t.UNKNOWN)
        self.assertEqual(offline["progress"], t.timestamp(BASE + wake + 78))
        self.assertEqual(offline["contact"], t.timestamp(BASE + wake + 80))
        self.assertFalse(self.read(wake + 100, task(wake + 100))["cards"][0]["alert"])

    def test_assignment_pending_decision_and_stale_data(self):
        self.read(0, task(0, state=t.QUEUED, events=[(t.ASSIGNED, 0)]))
        self.assertEqual(
            self.read(61, task(61, state=t.QUEUED))["cards"][0]["alert"],
            journal.NOT_ACCEPTED,
        )
        self.assertEqual(
            self.read(80, task(80, state=t.DECISION))["cards"][0]["alert"],
            journal.CHECK,
        )
        self.read(90, task(90))
        for when in (100, 130):
            stale = task(when, state=t.UNKNOWN)
            stale["stale"] = True
            self.assertEqual(self.read(when, stale)["cards"][0]["alert"], journal.OLD)

    def test_history_survives_restart_without_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "state").mkdir()
            (home / "config").mkdir()
            (home / journal.CONFIG).write_text("120")
            with (
                patch("task_journal.time.time", return_value=BASE),
                patch("pathlib.Path.home", return_value=home),
            ):
                result = journal.capture(
                    home, {MINI: {"online": True}}, {MINI: [task(0)]}
                )
                self.assertEqual(result["threshold"], 120)
                again = journal.capture(home, {MINI: {"online": False}}, {})
                self.assertEqual(result["events"], again["events"])
            db = next((home / journal.JOURNALS).glob("*/" + journal.DB))
            self.assertNotIn(b"sensitive", db.read_bytes())
            self.assertEqual(db.stat().st_mode & 0o777, 0o600)

    def test_replayed_snapshot_cannot_undo_decision_and_home_isolation(self):
        self.read(10, task(10, state=t.DECISION))
        self.assertEqual(self.read(11, task(10))["cards"][0]["state"], t.DECISION)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch("pathlib.Path.home", return_value=home):
                journal.capture(home, {MINI: {"online": True}}, {MINI: [task(0)]})
                self.assertEqual(journal.capture(home / "second", {}, {})["events"], [])

    def test_missing_stamp_and_machine_change_never_bridge_intervals(self):
        row = task(30, events=[(t.WORKING, 10), (t.BLOCKED, 20), (t.WORKING, 30)])
        row["timeline"][1] = (t.BLOCKED, 0)
        self.read(30, row)
        moved = task(60, SHARED, t.DONE, [(t.DONE, 60)])
        moved["project"] = ""
        result = self.read(60, moved)
        self.assertEqual(result["cards"][0]["project"], "catalog")
        self.assertEqual(result["events"][0]["attempt"], 2)
        self.assertTrue(all(event["duration"] is None for event in result["events"]))
