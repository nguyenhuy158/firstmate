import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import healthcheck as health


class HealthTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "code tree"
        self.worker = self.home / "mate"
        self.tools = self.root / "bin"
        self.tools.mkdir(parents=True)
        (self.root / "AGENTS.md").touch()
        (self.worker / "state/parent-route").mkdir(parents=True)
        (self.worker / ".fm-secondmate-home").write_text("vm-mini\n")
        self.endpoint = self.worker / "state/parent-route/vm-mini.meta"
        self.endpoint.write_text("harness=codex\nbackend=rex\n")
        (self.home / "data").mkdir()
        (self.home / "state").mkdir()
        (self.home / "bin").mkdir()
        (self.home / "bin/fm-remote-doctor.sh").write_bytes(
            (
                Path(__file__).resolve().parents[1] / "bin/fm-remote-doctor.sh"
            ).read_bytes()
        )
        (self.home / "data/secondmates.md").write_text(
            f"- vm-mini - Build (host: mini; root: {self.root}; home: {self.worker}; scope: build; projects: ; added 2026-12-16)\n"
        )
        self.meta = self.home / "state/vm-mini.meta"
        self.meta.write_text(
            f"kind=secondmate\nremote_host=mini\nremote_root={self.root}\nhome={self.worker}\nendpoint_task_id=vm-mini\nharness=codex\nremote_backend=rex\n"
        )
        (self.tools / "fm-remote-job-lib.sh").write_text(
            'fm_remote_job_compose_operator_path(){ [[ $1 = "$HOME" ]]; }\n'
            'fm_remote_job_build_child_path(){ FM_REMOTE_JOB_CHILD_PATH="$1/bin"; }\n'
        )
        (self.tools / "fm-tasks-axi-lib.sh").write_text(
            "fm_tasks_axi_compatible(){ return 0; }\n"
        )
        for tool in ("git", "jq", "rex", "treehouse", "tasks-axi", "codex", "claude"):
            self.install(tool)

    def install(self, name):
        tool = self.tools / name
        tool.write_text(
            '#!/bin/bash\n[[ "$1" = --version || "$1" = version ]] || exit 1\n'
            'echo "api: revision 5"\necho "version 1.23.4 private-output"\n'
        )
        tool.chmod(0o700)

    def local_ssh(self, command, **kwargs):
        self.assertEqual(command[-3], "mini")
        self.assertIn("BatchMode=yes", command)
        self.assertNotIn("--fix", command)
        self.assertEqual(kwargs["timeout"], health.TIMEOUT)
        return subprocess.run(
            shlex.split(command[-2]) + shlex.split(command[-1]), **kwargs
        )

    def check(self):
        return health.check(self.home, "vm-mini", self.local_ssh)

    def test_runtime_path_agent_versions_and_optional(self):
        report = self.check()
        self.assertEqual(report["label"], health.READY)
        self.assertTrue(report["checked"])
        self.assertNotIn("private-output", json.dumps(report))
        required = {t["tool"] for t in report["rows"] if t["required"]}
        self.assertEqual(
            required, {"git", "jq", "rex", "treehouse", "tasks-axi", "codex"}
        )
        for row in report["rows"]:
            if row["required"]:
                self.assertEqual(row["version"], "1.23.4")
            else:
                self.assertFalse(row["ok"])

    def test_selected_harness_missing_denied_then_recovers(self):
        tool = self.tools / "codex"
        tool.unlink()
        report = self.check()
        self.assertEqual(report["label"], health.REVIEW)
        missing = [
            row["tool"] for row in report["rows"] if row["required"] and not row["ok"]
        ]
        self.assertEqual(missing, ["codex"])
        self.install("codex")
        tool.chmod(0o600)
        self.assertIn(health.PERMISSION, str(self.check()))
        tool.chmod(0o700)
        self.assertEqual(self.check()["label"], health.READY)

    def test_wrong_endpoint_and_malformed_route(self):
        self.endpoint.write_text("harness=claude\nbackend=rex\n")
        self.assertEqual(self.check()["label"], health.CONFIG)
        run = Mock()
        self.meta.write_text(
            self.meta.read_text().replace("harness=codex", "harness=bad;exit")
        )
        for machine in ("vm-mini", "vm-other", "-danger", "main"):
            self.assertEqual(
                health.check(self.home, machine, run)["label"], health.CONFIG
            )
        run.assert_not_called()

    def test_untrusted_diagnostics_do_not_escape(self):
        for code, error, expected in (
            (255, b"offline", health.OFFLINE),
            (255, b"Connection timed out", health.TIMEOUT_LABEL),
            (255, b"Permission denied", health.PERMISSION),
            (126, b"denied", health.PERMISSION),
            (0, b"unexpected", health.CONFIG),
        ):
            run = Mock(
                return_value=subprocess.CompletedProcess(
                    [], code, b"private-output", error + b" private-output"
                )
            )
            report = health.check(self.home, "vm-mini", run)
            self.assertEqual(report["label"], expected)
            self.assertNotIn("private-output", str(report))
            self.assertTrue(report["hint"])
        run = Mock(side_effect=subprocess.TimeoutExpired("private-output", 2))
        self.assertEqual(
            health.check(self.home, "vm-mini", run)["label"], health.TIMEOUT_LABEL
        )
        self.assertEqual(self.check()["label"], health.READY)

    def test_incompatible_tools(self):
        (self.tools / "fm-tasks-axi-lib.sh").write_text(
            "fm_tasks_axi_compatible(){ return 1; }\n"
        )
        tool = self.tools / "rex"
        tool.write_text(tool.read_text().replace("revision 5", "revision 1"))
        report = self.check()
        self.assertEqual(report["label"], health.REVIEW)
        self.assertEqual(
            [row["tool"] for row in report["rows"] if row["status"] == "Cần cập nhật"],
            ["rex", "tasks-axi"],
        )
