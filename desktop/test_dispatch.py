import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import dispatch

MACHINE = "vm-mini"
FIRST = "0123456789abcdef"
SECOND = "abcdef0123456789"
TASK = b"/command\n$private body"
CAPACITY = json.dumps({"home": MACHINE, "verdict": {"admit": True}})


class DispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        environment = patch.dict(
            os.environ, HOME=str(self.home), FM_HOME=str(self.home), FM_STATE_OVERRIDE="/bad"
        )
        environment.start()
        self.addCleanup(environment.stop)
        registry = self.home / "data/secondmates.md"
        registry.parent.mkdir()
        registry.write_text(
            "- vm-mini - Build (host: mini; root: /repo; home: /mate; scope: build; projects: ; added 2026-12-16)\n"
        )
        self.meta = self.home / "state/vm-mini.meta"
        self.meta.parent.mkdir()
        self.meta.write_text(
            "kind=secondmate\nremote_host=mini\nremote_root=/repo\nhome=/mate\nendpoint_task_id=vm-mini\n"
        )
        self.sends = []
        self.transport = self.home / "bin/fm-send.sh"
        self.transport.parent.mkdir()
        self.transport.symlink_to(Path(__file__).resolve().parents[1] / "bin/fm-send.sh")
        self.probe = subprocess.run
        self.outcome = None
        self.capacity = CAPACITY

    def run_tool(self, args, **kwargs):
        if args[0].name == "fm-send.sh":
            if args == [self.transport, "--supports-single-attempt"]:
                self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                return self.probe(args, **kwargs)
            self.sends.append((args, kwargs))
            if self.outcome:
                raise self.outcome
            return Mock(stdout="private")
        return Mock(stdout="alive" if args[-1] == MACHINE else self.capacity)

    def send(self, key=FIRST, machine=MACHINE, body=TASK):
        with patch.object(dispatch.subprocess, "run", side_effect=self.run_tool):
            result = dispatch.main([machine, key], BytesIO(body))
        self.assertNotIn("private", str(result))
        return result["state"]

    def test_maintenance_retains_pinned_request_until_capacity_returns(self):
        def resume():
            with patch.object(dispatch.subprocess, "run", side_effect=self.run_tool):
                return dispatch.main([dispatch.RESUME, MACHINE, FIRST], BytesIO())["state"]

        self.meta.write_text(self.meta.read_text() + "spawn_gen=original\n")
        original = self.meta.read_text()
        dispatch.maintenance.change(self.home, MACHINE, "pause")
        self.assertEqual(self.send(), dispatch.HELD)
        self.assertEqual(resume(), dispatch.HELD)
        with patch.object(dispatch.subprocess, "run") as probe:
            self.assertEqual(dispatch.check_receipt(FIRST), dispatch.UNAVAILABLE)
            probe.assert_not_called()
        self.assertEqual(dispatch.receipts()["receipts"], [
            {"id": FIRST, "machine": MACHINE, "state": "held"}
        ])
        with patch.object(dispatch.maintenance, "healthy", return_value=True):
            dispatch.maintenance.change(self.home, MACHINE, "resume")
        self.meta.write_text(original.replace("original", "different"))
        self.assertEqual(resume(), dispatch.BLOCKED)
        self.meta.write_text(original)
        self.capacity = json.dumps({"home": MACHINE, "verdict": {"admit": False}})
        self.assertEqual(resume(), dispatch.BLOCKED)
        self.assertFalse(self.sends)
        self.capacity = CAPACITY
        self.assertEqual(resume(), dispatch.SENT)
        with patch.object(dispatch.subprocess, "run", return_value=Mock(stdout="acknowledged\n")) as probe:
            self.assertEqual(dispatch.check_receipt(FIRST), dispatch.ACKNOWLEDGED)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[0][-1], FIRST)
        self.assertEqual(resume(), dispatch.BLOCKED)
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.sends[0][0][-2:], [FIRST, dispatch.PREFIX + TASK.decode()])

    def test_updated_transport_allows_first_dispatch(self):
        self.assertEqual(self.send(), "sent")
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(dispatch.receipts()["receipts"], [
            {"id": FIRST, "machine": MACHINE, "state": "sent"}
        ])

    def test_unverified_transport_never_sends_or_reserves(self):
        for failure in (
            subprocess.CalledProcessError(1, "legacy fm-send"),
            subprocess.TimeoutExpired("fm-send", 1),
            Mock(stdout=b"fire-and-forget-single-attempt-v1\nextra\n"),
        ):
            with self.subTest(failure=failure):
                self.probe = Mock(side_effect=[failure])
                self.assertEqual(self.send(), "blocked")
                self.probe.assert_called_once()
                self.assertFalse(self.sends)
                self.assertEqual(dispatch.receipts(), {"receipts": [], "error": ""})

    def test_failed_retry_probe_preserves_pending_receipt_without_alias(self):
        self.meta.write_text(self.meta.read_text() + "spawn_gen=original\n")
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        self.outcome = None
        self.probe = Mock(return_value=Mock(stdout=b""))
        self.assertEqual(self.send(SECOND), "blocked")
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(dispatch.receipts()["receipts"], [
            {"id": FIRST, "machine": MACHINE, "state": "uncertain"}
        ])
        self.probe = subprocess.run
        self.assertEqual(self.send(SECOND, body=b"other"), "sent")

    def test_durable_retry_after_reopening(self):
        self.meta.write_text(self.meta.read_text() + "spawn_gen=original\n")
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        self.outcome = None
        self.assertEqual(self.send(SECOND), "sent")
        self.assertEqual(self.send(FIRST), "sent")
        self.assertEqual(self.send(SECOND), "sent")
        self.assertEqual(self.send(SECOND, body=b"changed"), "blocked")
        self.assertEqual(len(self.sends), 2)
        for args, options in self.sends:
            self.assertEqual(
                args,
                [
                    self.home / "bin/fm-send.sh",
                    MACHINE,
                    "--fire-and-forget",
                    FIRST,
                    dispatch.PREFIX + TASK.decode(),
                ],
            )
            self.assertEqual(options["env"]["FM_HOME"], str(self.home))
            self.assertEqual(options["env"]["FM_SEND_EXPECTED_REMOTE_HOST"], "mini")
            self.assertEqual(options["env"]["FM_SEND_EXPECTED_SPAWN_GEN"], "original")
            self.assertEqual(options["env"]["FM_SEND_SINGLE_ATTEMPT"], "1")
            self.assertNotIn("FM_STATE_OVERRIDE", options["env"])
            self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertNotIn(b"private", dispatch.receipt_database(self.home).read_bytes())

    def test_private_history_is_separate_for_each_home(self):
        self.assertEqual(self.send(), dispatch.SENT)
        database = dispatch.receipt_database(self.home)
        self.assertTrue(database.is_relative_to(self.home / ".config/firstmate/receipts"))
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.meta.parent / dispatch.DB).exists())
        self.assertFalse(dispatch.receipt_database(self.home / "other").exists())

    def test_unsafe_storage_blocks_dispatch(self):
        (self.home / ".config").symlink_to(self.home)
        self.assertEqual(self.send(), dispatch.BLOCKED)
        self.assertFalse(self.sends)
        self.assertTrue(dispatch.receipts()["error"])
        self.assertFalse((self.home / "firstmate").exists())

    def test_invalid_and_wrong_targets(self):
        for machine in ("main", "mini", "../../bad", "unknown"):
            self.assertEqual(self.send(machine=machine), "blocked")
        for body in (b"  ", b"a\0b", b"a" * 16385):
            self.assertEqual(self.send(body=body), "blocked")
        self.assertEqual(self.send("INVALID"), "blocked")
        self.meta.write_text("kind=secondmate\nremote_host=other")
        self.assertEqual(self.send(), "blocked")
        self.assertFalse(self.sends)

    def test_capacity_checked_again_and_nonzero_is_uncertain(self):
        self.outcome = subprocess.CalledProcessError(3, "private", stderr="private")
        self.assertEqual(self.send(), "uncertain")
        self.assertEqual(self.sends[0][1]["env"]["FM_SEND_SINGLE_ATTEMPT"], "1")
        self.assertEqual(dispatch.receipts()["receipts"][0]["state"], "uncertain")
        self.capacity = json.dumps({"home": MACHINE, "verdict": {"admit": False}})
        self.assertEqual(self.send(), "blocked")
        self.capacity = json.dumps({"home": "other", "verdict": {"admit": True}})
        self.assertEqual(self.send(), "blocked")
        self.assertEqual(len(self.sends), 1)

    def test_history_reads_receipt_without_sending_or_storing_body(self):
        self.meta.write_text(self.meta.read_text() + "spawn_gen=original\n")
        self.assertEqual(dispatch.main([dispatch.RECEIPTS], BytesIO()), {"receipts": [], "error": ""})
        self.assertFalse((self.meta.parent / dispatch.DB).exists())
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        pending = dispatch.main([dispatch.RECEIPTS], BytesIO())
        self.assertEqual(len(pending["receipts"]), 1)
        row = pending["receipts"][0]
        self.assertEqual((row["id"], row["machine"], row["state"]), (FIRST, MACHINE, "uncertain"))
        self.assertNotIn("private", str(pending))
        self.assertEqual(len(self.sends), 1)
        self.outcome = None
        self.assertEqual(self.send(SECOND), "sent")
        delivered = dispatch.main([dispatch.RECEIPTS], BytesIO())["receipts"]
        self.assertEqual([(row["id"], row["state"]) for row in delivered], [(FIRST, "sent")])

    def test_unknown_delivery_cannot_be_retried_on_another_route(self):
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        self.outcome = None
        replacement = "vm-techcoop"
        registry = self.home / dispatch.hosts.REGISTRY
        registry.write_text(
            registry.read_text()
            + "- vm-techcoop - Build (host: techcoop; root: /repo; home: /mate; scope: build; projects: ; added 2026-12-16)\n"
        )
        (self.meta.parent / f"{replacement}.meta").write_text(
            self.meta.read_text().replace("mini", "techcoop")
        )
        self.capacity = CAPACITY.replace(MACHINE, replacement)
        original_tool = self.run_tool

        def run(args, **kwargs):
            if args[-1] == replacement:
                return Mock(stdout="alive")
            return original_tool(args, **kwargs)

        with patch.object(dispatch.subprocess, "run", side_effect=run):
            receipt = dispatch.main([replacement, SECOND], BytesIO(TASK))
        self.assertEqual(receipt["state"], "blocked")
        self.assertEqual(len(self.sends), 1)

    def test_missing_original_generation_blocks_retry_even_if_marker_appears(self):
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        self.outcome = None
        self.assertEqual(self.send(), "blocked")
        self.assertEqual(self.send(SECOND), "blocked")
        self.meta.write_text(self.meta.read_text() + "spawn_gen=replacement\n")
        self.assertEqual(self.send(SECOND), "blocked")
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.send(SECOND, body=b"other"), "sent")

    def test_confirmed_markerless_request_is_not_resent(self):
        self.assertEqual(self.send(), "sent")
        self.assertEqual(self.send(), "sent")
        self.assertEqual(len(self.sends), 1)

    def test_generation_change_blocks_retry(self):
        original = self.meta.read_text()
        self.meta.write_text(self.meta.read_text() + "spawn_gen=before\n")
        self.outcome = subprocess.TimeoutExpired("private", 1)
        self.assertEqual(self.send(), "uncertain")
        self.meta.write_text(self.meta.read_text().replace("before", "after"))
        self.outcome = None
        self.assertEqual(self.send(), "blocked")
        self.meta.write_text(original)
        self.assertEqual(self.send(SECOND), "blocked")
        self.assertEqual(len(self.sends), 1)

    def test_legacy_same_address_retry_cannot_adopt_current_generation(self):
        self.meta.write_text(self.meta.read_text() + "spawn_gen=replacement\n")
        digest = dispatch.fingerprint(MACHINE, TASK.decode())
        route = dispatch.fingerprint("mini", "/repo", "/mate")
        with closing(sqlite3.connect(self.meta.parent / dispatch.DB)) as db, db:
            db.execute(dispatch.CREATE)
            db.execute(dispatch.RESERVE, (FIRST, FIRST, digest, route, "uncertain"))
        before = dispatch.main([dispatch.RECEIPTS], BytesIO())
        with patch.object(dispatch.subprocess, "run", side_effect=self.run_tool):
            for key in (FIRST, SECOND):
                receipt = dispatch.main([MACHINE, key], BytesIO(TASK))
                self.assertEqual(receipt["state"], "blocked")
                self.assertIn(FIRST, receipt["message"])
        self.assertFalse(self.sends)
        self.assertEqual(dispatch.main([dispatch.RECEIPTS], BytesIO()), before)

    def test_old_unknown_receipt_remains_visible_and_blocks_unmatched_send(self):
        with closing(sqlite3.connect(self.meta.parent / dispatch.DB)) as db, db:
            db.execute(dispatch.CREATE)
            db.execute(dispatch.RESERVE, (FIRST, FIRST, "old-digest", "old-route", dispatch.UNCERTAIN))
            for number in range(dispatch.HISTORY_LIMIT + 1):
                key = f"{number:016x}"
                db.execute(dispatch.RESERVE, (key, key, "other", "legacy-route", dispatch.SENT))

        restored = dispatch.main([dispatch.RECEIPTS], BytesIO())["receipts"]
        current = dispatch.receipt_database(self.home)
        self.assertNotEqual(current, self.meta.parent / dispatch.DB)
        self.assertEqual(current.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.meta.parent / dispatch.DB).is_file())
        self.assertEqual(len(restored), dispatch.HISTORY_LIMIT + 1)
        self.assertEqual(restored[-1]["id"], FIRST)
        self.assertEqual(restored[-1]["state"], dispatch.UNCERTAIN)
        self.assertEqual(self.send(SECOND), "blocked")
        self.assertFalse(self.sends)
        self.assertEqual(dispatch.receipts()["receipts"], restored)

    def test_remote_receipt_uses_saved_route_without_sending(self):
        self.assertEqual(self.send(), dispatch.SENT)
        database = dispatch.receipt_database(self.home)
        before = database.read_bytes()
        with patch.object(dispatch.subprocess, "run", return_value=Mock(stdout="acknowledged\n")) as run:
            reply = dispatch.main([dispatch.CHECK_RECEIPT, FIRST], BytesIO())
        self.assertEqual(reply, {"state": dispatch.ACKNOWLEDGED})
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command, [self.home / "bin/fm-on.sh", "--expect-route",
                                   "mini", "/repo", "/mate", MACHINE,
                                   "fm-remote-secondmate-receipt.sh", MACHINE, FIRST])
        self.assertEqual(database.read_bytes(), before)
        self.assertFalse((self.meta.parent / dispatch.DB).exists())

    def test_remote_receipt_rejects_changed_route_and_untrusted_output(self):
        self.assertEqual(self.send(), dispatch.SENT)
        with patch.object(dispatch.subprocess, "run", return_value=Mock(stdout="token=private")):
            self.assertEqual(dispatch.check_receipt(FIRST), dispatch.UNAVAILABLE)
        with patch.object(dispatch.subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 1)):
            self.assertEqual(dispatch.check_receipt(FIRST), dispatch.UNAVAILABLE)
        self.meta.write_text(self.meta.read_text() + "spawn_gen=replacement\n")
        with patch.object(dispatch.subprocess, "run") as run:
            self.assertEqual(dispatch.check_receipt(FIRST), dispatch.UNAVAILABLE)
            run.assert_not_called()

    def test_lost_reply_disconnect_and_maintenance_keep_one_execution(self):
        mailbox = set()
        lose_reply = [True]
        online = [True]
        other = "vm-techcoop"
        registry = self.home / dispatch.hosts.REGISTRY
        registry.write_text(
            registry.read_text()
            + f"- {other} - Build (host: techcoop; root: /repo; home: /mate; scope: build; projects: ; added 2026-12-16)\n"
        )
        (self.meta.parent / f"{other}.meta").write_text(self.meta.read_text().replace("mini", "techcoop"))
        self.meta.write_text(self.meta.read_text() + "spawn_gen=original\n")

        def run(args, **kwargs):
            if args[0].name == "fm-send.sh" and args[1] != "--supports-single-attempt":
                mailbox.add((args[1], args[3]))
                if lose_reply[0]:
                    raise subprocess.TimeoutExpired("fm-send", 1)
                return Mock(stdout="")
            if args[0].name == "fm-send.sh":
                return self.probe(args, **kwargs)
            if not online[0]:
                raise subprocess.CalledProcessError(255, "ssh")
            return Mock(stdout="alive" if args[-1] in (MACHINE, other) else self.capacity)

        def send(key, machine=MACHINE, body=TASK):
            with patch.object(dispatch.subprocess, "run", side_effect=run):
                return dispatch.main([machine, key], BytesIO(body))["state"]

        self.assertEqual(send(FIRST), dispatch.UNCERTAIN)
        self.assertEqual(mailbox, {(MACHINE, FIRST)})

        online[0] = False
        self.assertEqual(send(FIRST), dispatch.BLOCKED)
        self.assertEqual(send(SECOND, other), dispatch.BLOCKED)
        online[0] = True
        self.capacity = json.dumps({"home": MACHINE, "verdict": {"admit": False}})
        self.assertEqual(send(FIRST), dispatch.BLOCKED)
        self.capacity = CAPACITY.replace(MACHINE, other)
        self.assertEqual(send(SECOND, other), dispatch.BLOCKED)
        self.assertEqual(mailbox, {(MACHINE, FIRST)})

        self.capacity = CAPACITY
        lose_reply[0] = False
        self.assertEqual(send(SECOND), dispatch.SENT)
        self.assertEqual(send(FIRST), dispatch.SENT)
        self.assertEqual(mailbox, {(MACHINE, FIRST)})
