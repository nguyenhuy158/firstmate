from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

import quota


def provider(identity, percent=58):
    now = datetime.now(timezone.utc)
    return dict(
        provider="claude",
        state=dict(status="fresh", refreshedAt=now.isoformat()),
        account=dict(accountId=identity, email="private@example.org"),
        windows=[
            dict(
                id="session",
                resetsAt=datetime.fromtimestamp(
                    now.timestamp() + 3600, timezone.utc
                ).isoformat(),
            )
        ],
        quotaSemantics=dict(
            effectiveAvailability=[
                dict(
                    scope="all_models",
                    status="known",
                    effectivePercentRemaining=percent,
                    limitingWindowIds=["session"],
                )
            ]
        ),
    )


class QuotaTests(unittest.TestCase):
    def test_shared_and_separate_accounts_redacted(self):
        rows = [
            quota.parse("claude", provider(key))
            for key in ("private-A", "private-A", "private-B")
        ]
        self.assertEqual(rows[0]["group"], rows[1]["group"])
        self.assertNotEqual(rows[1]["group"], rows[2]["group"])
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(len(quota.normalize(rows)), 2)
        self.assertTrue(quota.normalize(rows)[0]["reset"])
        unverified = provider("private-A")
        unverified["account"]["identityStatus"] = "unverified"
        self.assertFalse(quota.parse("claude", unverified)["group"])

    def test_not_configured_exhausted_stale_and_malformed(self):
        exhausted = quota.parse("claude", provider("private", 0))
        self.assertEqual(quota.normalize([exhausted])[0]["status"], "exhausted")
        exhausted["checked"] = int(time.time()) - 2000
        self.assertEqual(quota.normalize([exhausted])[0]["status"], "stale")
        malformed = quota.parse("claude", provider("private", False))
        self.assertIsNone(quota.normalize([malformed])[0]["remaining"])
        missing = quota.parse("claude", dict(state=dict(status="auth_required")))
        self.assertEqual(missing["status"], "login")
        with patch.object(quota.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(quota.local("codex")[0]["status"], "unsupported")

    def test_timeout_does_not_hide_other_provider_or_imply_zero(self):
        def run(args, **options):
            self.assertIn("--no-credential-refresh", args)
            if args[-1] == "codex":
                raise subprocess.TimeoutExpired("private", 1)
            return subprocess.CompletedProcess(
                args, 0, json.dumps({"providers": [provider("private")]})
            )

        with patch.object(quota.subprocess, "run", side_effect=run):
            claude, codex = quota.collect("main", None, Path("/unused"))
        self.assertEqual(claude["remaining"], 58)
        self.assertEqual(codex["status"], "unavailable")
        self.assertIsNone(codex["remaining"])
        self.assertNotIn("private", json.dumps([claude, codex]))
