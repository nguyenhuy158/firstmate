import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import hosts

BIN = Path("/test/bin")
MACHINE = "vm-mini"
STATE_CALL = call(
    BIN / "fm-on.sh", MACHINE, "fm-remote-secondmate-control.sh", "state", MACHINE
)
CAPACITY_CALL = call(BIN / "fm-on.sh", MACHINE, "fm-capacity.sh", "--json")


class HostsTest(unittest.TestCase):
    def test_discovery(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            self.assertEqual(hosts.discover(home), [])
            registry = home / "data/secondmates.md"
            registry.parent.mkdir()
            fields = (
                "home: /mate; scope: build (one; two); projects: ; added 2026-12-16)"
            )
            remote = " - Build (host: mini; root: /root; " + fields
            rows = [
                "- local - Text (host: mini) (home: /local; scope: dev; projects: ; added 2026-12-16)"
            ]
            rows.extend(
                "- " + name + remote
                for name in (MACHINE, "main", "../bad", "-x", MACHINE, "vm2")
            )
            registry.write_text("\n".join(rows), encoding="utf-8")
            self.assertEqual(hosts.discover(home), [MACHINE, "vm2"])

    @patch("hosts.time.time", return_value=1234.9)
    def test_main(self, clock):
        payload = {"home": "main", "verdict": {"admit": True}, "lanes": {"count": 1}}
        run = Mock(return_value=json.dumps(payload))
        result = hosts.inspect_host("main", run, BIN)
        run.assert_called_once_with(BIN / "fm-capacity.sh", "--json")
        self.assertEqual(
            result, {**payload, "online": True, "error": "", "checked": 1234}
        )

    def test_busy_is_online(self):
        payload = {"home": MACHINE, "verdict": {"admit": False}}
        run = Mock(side_effect=["alive", json.dumps(payload)])
        result = hosts.inspect_host(MACHINE, run, BIN)
        self.assertEqual(run.call_args_list, [STATE_CALL, CAPACITY_CALL])
        self.assertTrue(result["online"])
        self.assertEqual(result["verdict"], payload["verdict"])

    def test_offline_and_missing(self):
        for cause in (
            "missing",
            "dead",
            subprocess.TimeoutExpired("private", 1),
            subprocess.CalledProcessError(255, "private", stderr="private"),
        ):
            with self.subTest(cause=cause):
                run = Mock(side_effect=[cause])
                result = hosts.inspect_host(MACHINE, run, BIN)
                self.assertEqual(run.call_args_list, [STATE_CALL])
                self.assertFalse(result["online"])
                self.assertTrue(result["error"])
                self.assertNotIn("private", str(result))
                self.assertIsInstance(result["checked"], int)

    def test_invalid_route_never_runs(self):
        run = Mock()
        for name in ("..", "-help", "bad/name", "bad name", ""):
            self.assertFalse(hosts.inspect_host(name, run, BIN)["online"])
        run.assert_not_called()

    def test_malformed_or_wrong_home(self):
        for raw in (
            "private",
            "[]",
            "{}",
            '{"home":"vm-mini"}',
            '{"home":"main","verdict":{"admit":true}}',
            '{"home":"vm-mini","verdict":{"admit":1}}',
        ):
            with self.subTest(raw=raw):
                result = hosts.inspect_host(
                    MACHINE, Mock(side_effect=["alive", raw]), BIN
                )
                self.assertFalse(result["online"])
                self.assertNotIn("private", str(result))
                self.assertNotIn("verdict", result)
