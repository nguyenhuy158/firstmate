import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import pr_badges as badges


def review(login, commit):
    return {"state": "APPROVED", "author": {"login": login}, "commit": {"oid": commit}}


class TestBadges(unittest.TestCase):
    def setUp(self):
        self.url = "https://github.com/example/project/pull/12"
        self.pr = dict(
            state="OPEN",
            headRefOid="abcd",
            isDraft=False,
            mergeable="MERGEABLE",
            mergeStateStatus="CLEAN",
            reviewDecision="APPROVED",
            reviews=dict(totalCount=1, nodes=[review("Sam", "abcd")]),
            reviewThreads=dict(totalCount=1, nodes=[{"isResolved": True}]),
            commits={
                "nodes": [
                    {
                        "commit": {
                            "oid": "abcd",
                            "statusCheckRollup": {"state": "SUCCESS"},
                        }
                    }
                ]
            },
        )
        self.repo = dict(viewerPermission="WRITE", pullRequest=self.pr)

    def check(self, expected):
        self.assertEqual(badges.summarize(self.repo)["merge"], expected)

    def test_approval_identity_and_head(self):
        rows = [review("Sam", "abcd"), review("sam", "abcd"), review("lee", "old")]
        self.pr["reviews"] = dict(totalCount=len(rows), nodes=rows)
        self.assertEqual(badges.summarize(self.repo)["approvals"], 1)
        self.check("READY")
        self.pr["reviews"] = dict(totalCount=1, nodes=[rows[-1]])
        self.check("OLD_REVIEW")
        self.pr["headRefOid"] = "new"
        self.assertIsNone(badges.summarize(self.repo))

    def test_ci(self):
        commit = self.pr["commits"]["nodes"][0]["commit"]
        for state in ("ERROR", "PENDING", "EXPECTED", "FAILURE", "UNRECOGNIZED"):
            commit["statusCheckRollup"] = {"state": state}
            self.check("CHECKS")
        commit["statusCheckRollup"] = None
        self.assertEqual(badges.summarize(self.repo)["ci"], "NONE")

    def test_only_required_status_and_check_run_gate_merge(self):
        self.pr["mergeStateStatus"] = "UNSTABLE"
        optional = dict(isRequired=False, status="COMPLETED", conclusion="FAILURE")
        required = dict(isRequired=True, state="SUCCESS")
        contexts = dict(totalCount=2, nodes=[optional, required])
        commit = self.pr["commits"]["nodes"][0]["commit"]
        commit["statusCheckRollup"] = dict(state="FAILURE", contexts=contexts)
        self.assertEqual(badges.summarize(self.repo)["ci"], "SUCCESS")
        self.check("READY")
        required.update(state="FAILURE")
        self.assertEqual(badges.summarize(self.repo)["ci"], "FAILURE")
        self.check("CHECKS")
        required.clear()
        required.update(isRequired=True, status="IN_PROGRESS", conclusion=None)
        self.assertEqual(badges.summarize(self.repo)["ci"], "PENDING")
        self.check("CHECKS")
        required.update(status="COMPLETED", conclusion="TIMED_OUT")
        self.assertEqual(badges.summarize(self.repo)["ci"], "FAILURE")
        required.update(conclusion="NEUTRAL")
        self.check("READY")
        required.update(isRequired=False, conclusion="FAILURE")
        self.check("READY")
        self.pr.update(mergeStateStatus="BLOCKED")
        self.check("BLOCKED")
        contexts.update(totalCount=101)
        self.assertEqual(badges.summarize(self.repo)["ci"], "UNKNOWN")
        self.check("CHECKS")

    def test_incomplete_connections(self):
        for field in ("reviews", "reviewThreads"):
            self.pr[field]["totalCount"] = 110
            self.check("UNKNOWN")
            self.pr[field]["totalCount"] = 1
        self.pr["reviewThreads"]["nodes"][0]["isResolved"] = False
        self.check("DISCUSSION")
        self.assertEqual(badges.summarize(self.repo)["threads"], 1)

    def test_merge_gates(self):
        for key, value, expected in [
            ("state", "CLOSED", "CLOSED"),
            ("state", "MERGED", "MERGED"),
            ("isDraft", True, "DRAFT"),
            ("mergeable", "CONFLICTING", "CONFLICTING"),
            ("reviewDecision", "CHANGES_REQUESTED", "CHANGES_REQUESTED"),
            ("reviewDecision", "REVIEW_REQUIRED", "REVIEW_REQUIRED"),
            ("mergeStateStatus", "BEHIND", "BEHIND"),
            ("mergeStateStatus", "BLOCKED", "BLOCKED"),
            ("mergeStateStatus", "UNKNOWN", "UNKNOWN"),
            ("mergeable", "UNKNOWN", "UNKNOWN"),
        ]:
            with patch.dict(self.pr, {key: value}):
                self.check(expected)
        self.repo["viewerPermission"] = "READ"
        self.check("NO_WRITE")

    @patch("pr_badges.subprocess.run")
    def test_batch_partial_permissions(self, run):
        result = {
            "data": {"item0": self.repo, "item1": None},
            "errors": [{"path": ["item1", "pullRequest"]}],
        }
        run.return_value = Mock(stdout=json.dumps(result), returncode=1)
        urls = [self.url, self.url, self.url + "1", self.url + "?bad"]
        self.assertEqual(list(badges.fetch(urls)), [self.url])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["input"].count("repository("), 2)

    @patch("pr_badges.subprocess.run")
    def test_offline(self, run):
        run.side_effect = subprocess.TimeoutExpired("gh", 1)
        self.assertEqual(badges.fetch([self.url]), {})
        run.side_effect = OSError()
        self.assertEqual(badges.fetch([self.url]), {})
