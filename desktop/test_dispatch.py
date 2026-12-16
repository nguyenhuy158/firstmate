from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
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
            os.environ, FM_HOME=str(self.home), FM_STATE_OVERRIDE="/bad"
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
        self.outcome = None
        self.capacity = CAPACITY

    def run_tool(self, args, **kwargs):
        if args[0].name == "fm-send.sh":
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

    def test_durable_retry_after_reopening(self):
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
            self.assertNotIn("FM_STATE_OVERRIDE", options["env"])
            self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertNotIn(b"private", (self.meta.parent / dispatch.DB).read_bytes())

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
        self.outcome = subprocess.CalledProcessError(255, "private", stderr="private")
        self.assertEqual(self.send(), "uncertain")
        self.capacity = json.dumps({"home": MACHINE, "verdict": {"admit": False}})
        self.assertEqual(self.send(), "blocked")
        self.capacity = json.dumps({"home": "other", "verdict": {"admit": True}})
        self.assertEqual(self.send(), "blocked")
        self.assertEqual(len(self.sends), 1)
