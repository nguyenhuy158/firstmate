from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import dispatch
import hosts
import slots

MINI = "vm-mini"
TECHCOOP = "vm-techcoop"
ROOT = Path(__file__).resolve().parents[1]
RUN = subprocess.run


class SlotsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        registry = self.home / hosts.REGISTRY
        registry.parent.mkdir()
        (self.home / "state").mkdir()
        self.workers = {}
        rows = []
        for name, alias in ((MINI, "mini"), (TECHCOOP, "techcoop")):
            home = self.home / name
            home.mkdir()
            (home / slots.MARKER).write_text(name + "\n")
            directory = home / slots.CONFIG
            directory.mkdir()
            self.workers[name] = directory / slots.FILE
            rows.append(
                f"- {name} - Build (host: {alias}; root: {ROOT}; home: {home}; scope: build; projects: ; added 2026-12-16)\n"
            )
            (self.home / "state" / f"{name}.meta").write_text(
                f"kind=secondmate\nremote_host={alias}\nremote_root={ROOT}\nhome={home}\nendpoint_task_id={name}\n"
            )
        registry.write_text("".join(rows))
        self.lost = False
        env = patch.dict(os.environ, FM_HOME=str(self.home), FM_CONFIG_OVERRIDE="/bad")
        env.start()
        self.addCleanup(env.stop)
        remote = patch.object(slots.subprocess, "run", side_effect=self.emulate)
        remote.start()
        self.addCleanup(remote.stop)

    def emulate(self, args, **options):
        tool, name, command, *rest = args
        self.assertEqual(tool, self.home / "bin" / hosts.REMOTE)
        self.assertIn(name, self.workers)
        env = options["env"].copy()
        self.assertNotIn("FM_CONFIG_OVERRIDE", env)
        env[dispatch.HOME] = str(self.workers[name].parents[1])
        env[slots.ROOT] = str(ROOT)
        if command == hosts.CONTROL:
            return subprocess.CompletedProcess(args, 0, "alive")
        if command == slots.HELPER:
            self.assertEqual(rest[:3], [name, str(ROOT), env[dispatch.HOME]])
            self.assertTrue((Path(env[slots.DATA]) / hosts.REGISTRY.name).is_file())
        else:
            self.assertEqual(command, hosts.CAPACITY)
        result = RUN(
            ["bash", ROOT / "bin" / command, *rest],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=40,
        )
        if self.lost:
            raise subprocess.TimeoutExpired("private", 1)
        return result

    def test_first_registration_independent_edit_auto_and_zero(self):
        original = b"# worker\n  8  # limit\nmin-disk-gb 4\nmin-avail-gb 2\nmax-load1 8\nadmit-spawns\n"
        self.workers[TECHCOOP].write_bytes(original)
        before = slots.request(MINI)
        self.assertEqual(before["machine"]["cap"]["status"], "none")
        mini = slots.request(MINI, before["token"], "3")
        self.assertEqual(mini["machine"]["cap"]["target"], 3)
        self.assertEqual(self.workers[TECHCOOP].read_bytes(), original)
        state = self.workers[TECHCOOP].parents[1] / "state"
        state.mkdir()
        lane = state / "busy.meta"
        lane.write_text("kind=ship\n")
        (state / "mate.meta").write_text("kind=secondmate\n")
        other = slots.request(TECHCOOP)
        off = slots.request(TECHCOOP, other["token"], "0")
        self.assertEqual(
            self.workers[TECHCOOP].read_bytes(), original.replace(b"  8 ", b"  0 ")
        )
        self.assertEqual(off["machine"]["lanes"]["count"], 1)
        self.assertEqual(lane.read_text(), "kind=ship\n")
        self.assertFalse(off["machine"]["verdict"]["admit"])
        self.assertEqual(off["machine"]["verdict"]["free_lanes"], 0)
        self.assertEqual(self.workers[MINI].read_text(), "3\n")
        sent = dispatch.main([TECHCOOP, "0123456789abcdef"], BytesIO(b"test"))
        self.assertEqual(sent["state"], dispatch.BLOCKED)
        auto = slots.request(MINI, mini["token"], "auto")
        self.assertEqual(auto["machine"]["cap"]["mode"], "auto")
        self.assertEqual(slots.request(MINI)["token"], auto["token"])

    def test_conflicts_invalid_configuration_and_symlinks(self):
        first = slots.request(MINI)
        self.assertEqual(
            slots.main([TECHCOOP, first["token"], "1"])["error"], slots.CONFLICT
        )
        path = self.workers[MINI]
        path.write_text("4\n")
        self.assertEqual(
            slots.main([MINI, first["token"], "1"])["error"], slots.CONFLICT
        )
        self.assertEqual(path.read_text(), "4\n")
        path.write_text("invalid\n")
        self.assertEqual(slots.main([MINI])["error"], slots.BROKEN)
        path.unlink()
        path.symlink_to(self.workers[TECHCOOP])
        self.assertIn("error", slots.main([MINI, first["token"], "1"]))
        self.assertFalse(self.workers[TECHCOOP].exists())
        for name in ("main", "../other", "unknown"):
            self.assertIn("error", slots.main([name]))

    def test_lost_reply_needs_read_before_retry(self):
        first = slots.request(MINI)
        self.lost = True
        result = slots.main([MINI, first["token"], "2"])
        self.assertEqual(result, {"error": slots.UNCERTAIN})
        self.lost = False
        self.assertEqual(slots.request(MINI)["machine"]["cap"]["target"], 2)
        self.assertEqual(
            slots.main([MINI, first["token"], "2"])["error"], slots.CONFLICT
        )

    def test_preserve_rules_and_reject_bad_input(self):
        base = b"# config\r\n\t4   # chosen\r\nreserve-flag /tmp/reserve busy\r\n"
        self.assertEqual(slots.rewrite(base, "auto"), base.replace(b"4", b"auto"))
        for value in ("-1", "0\nmalicious", "3.5", "1000000000", "true"):
            with self.assertRaises(ValueError):
                slots.rewrite(base, value)
        for extra in (b"max-lanes 3", b"min-gpu-free-gb 1"):
            with self.assertRaisesRegex(ValueError, slots.AUTO_ONLY):
                slots.rewrite(b"auto\n" + extra, "2")
        with patch.object(slots, "worker", side_effect=PermissionError):
            self.assertEqual(slots.main([slots.WORKER])["error"], slots.NO_ACCESS)

    def test_invalid_cap_is_distinct_from_offline(self):
        def failure(*args):
            raise subprocess.CalledProcessError(
                1, "failure", output=json.dumps(payload)
            )

        payload = {
            "home": MINI,
            "cap": {"status": "invalid"},
            "verdict": {"admit": False},
        }
        self.assertTrue(hosts.capacity(MINI, failure)["online"])
        payload["verdict"]["admit"] = True
        self.assertFalse(hosts.capacity(MINI, failure)["online"])
