from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import projects as p


class ProjectTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        (self.home / "bin").symlink_to(Path(__file__).resolve().parents[1] / "bin")
        self.registry = self.home / "data/projects.md"
        self.path = self.home / "projects/demo"

    def save(
        self,
        action=p.CREATE,
        mode=p.LOCAL,
        source=p.LOCAL_REPO,
        name="demo",
        desc="Dự án",
        remote="",
    ):
        return p.save(
            self.home,
            action,
            p.catalog(self.home)["revision"],
            name,
            desc,
            mode,
            source,
            remote,
        )

    def test_create_and_edit(self):
        data = self.save()
        self.assertEqual(len(data["rows"]), 1)
        self.assertTrue(data["rows"][0]["valid"])
        self.assertTrue((self.path / ".git").is_dir())
        self.assertEqual(
            p.command(
                self.home,
                [self.home / p.MODE_TOOL, "demo"],
                extra={p.HOME: str(self.home)},
            ),
            "local-only off",
        )
        changed = self.save(action=p.UPDATE, desc="Ghi chú mới")
        self.assertEqual(changed["rows"][0]["desc"], "Ghi chú mới")
        self.assertEqual(changed["rows"][0]["added"], data["rows"][0]["added"])
        with self.assertRaises(p.Problem):
            p.save(
                self.home,
                p.UPDATE,
                data["revision"],
                "demo",
                "stale",
                p.LOCAL,
                p.IMPORT,
                "",
            )
        self.assertIn("Ghi chú mới", self.registry.read_text())

    def test_existing_import_and_options(self):
        self.path.mkdir(parents=True)
        p.command(self.path, p.NEW)
        p.command(
            self.path,
            ["git", "remote", "add", "origin", "https://github.com/example/demo.git"],
        )
        self.assertEqual(p.catalog(self.home)["available"], ["demo"])
        self.save(mode=p.DIRECT, source=p.IMPORT)
        self.registry.write_bytes(
            b"# list\r\n- demo [direct-PR +yolo branch=fm/] - Before (added 2025-12-01)\r\n"
        )
        self.save(p.UPDATE, p.DIRECT, desc="After")
        self.assertEqual(
            self.registry.read_bytes(),
            b"# list\r\n- demo [direct-PR +yolo branch=fm/] - After (added 2025-12-01)\r\n",
        )

    def test_flags_before_mode(self):
        self.path.mkdir(parents=True)
        p.command(self.path, p.NEW)
        p.command(
            self.path,
            ["git", "remote", "add", "origin", "https://github.com/example/demo.git"],
        )
        self.registry.parent.mkdir()
        self.registry.write_text(
            "- demo [+yolo branch=fm/ direct-PR] - Before (added 2025-12-01)\n"
        )
        row = p.catalog(self.home)["rows"][0]
        self.assertEqual(row["mode"], p.DIRECT)
        self.assertEqual(row["flags"], "+yolo branch=fm/")
        self.save(p.UPDATE, p.DIRECT, desc="After")
        self.assertEqual(
            self.registry.read_text(),
            "- demo [direct-PR +yolo branch=fm/] - After (added 2025-12-01)\n",
        )

    def test_options_only_default_to_gated(self):
        self.registry.parent.mkdir()
        self.registry.write_text("- x [+yolo branch=fm/] - d (added 2026-01-01)\n")
        row = p.catalog(self.home)["rows"][0]
        self.assertEqual(row["mode"], p.GATED)
        self.assertEqual(row["flags"], "+yolo branch=fm/")

    def test_guard_paths_and_duplicate(self):
        self.save()
        before = self.registry.read_bytes()
        for name in ("../outside", "-bad", "demo", "Demo", ".git"):
            with self.assertRaises(p.Problem):
                self.save(name=name)
        with self.assertRaises(p.Problem):
            self.save(p.UPDATE, p.DIRECT)
        with self.assertRaises(p.Problem):
            self.save(p.UPDATE, desc="bad\n- other")
        self.assertEqual(self.registry.read_bytes(), before)

    def test_remote_clone_and_gate_failure(self):
        run = p.command

        def fake(cwd, args, *rest, **kwargs):
            if tuple(args[:3]) == p.CLONE:
                run(cwd, [*p.NEW, args[-1]])
                run(
                    args[-1],
                    [
                        "git",
                        "remote",
                        "add",
                        "origin",
                        "git@github.com:example/demo.git",
                    ],
                )
                return ""
            if args == p.INIT:
                return None
            return run(cwd, args, *rest, **kwargs)

        with patch.object(p, "command", side_effect=fake):
            with self.assertRaisesRegex(p.Problem, p.SETUP):
                self.save(mode=p.CONDITIONAL, source=p.REMOTE, remote="example/demo")
            self.assertFalse(self.path.exists())
            self.assertFalse(self.registry.exists())
            data = self.save(mode=p.DIRECT, source=p.REMOTE, remote="example/demo")
            self.assertEqual(data["rows"][0]["repo"], "example/demo")

    def test_refuses_link_and_credential_in_url(self):
        for url in (
            "https://user:pass@github.com/o/r",
            "file:///tmp/example",
            "-broken",
        ):
            with self.assertRaises(p.Problem):
                self.save(mode=p.DIRECT, source=p.REMOTE, remote=url)
        self.path.symlink_to(self.home)
        with self.assertRaises(p.Problem):
            self.save()
        self.assertFalse(self.registry.exists())

    def test_owner_scope_and_legacy(self):
        self.registry.parent.mkdir()
        (self.registry.parent / p.ROUTES).write_text(
            "- mini - Worker (scope: web; projects: demo; added 2025-01-01)\n"
        )
        with self.assertRaisesRegex(p.Problem, p.NO_OWNER):
            self.save()
        self.registry.write_text("- older - Demo (added 2020-01-01)\n")
        self.assertEqual(p.catalog(self.home)["rows"][0]["mode"], p.GATED)

    def test_blank_options_default_to_gated(self):
        self.registry.parent.mkdir()
        self.registry.write_text("- x [ ] - d (added 2026-01-01)\n")
        data = p.catalog(self.home)
        self.assertEqual(data["rows"][0]["mode"], p.GATED)
        self.assertEqual(data["rows"][0]["flags"], "")
        self.assertEqual(data["skipped"], 0)
