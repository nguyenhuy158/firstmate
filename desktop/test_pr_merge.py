import json
import subprocess
import unittest
from unittest.mock import Mock, patch

import pr_merge as merge


HEAD = "a" * 40
URL = "https://github.com/example/repo/pull/20"


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.pr = dict(
            id="id1",
            state="OPEN",
            headRefOid=HEAD,
            baseRefName="main",
            mergeable="MERGEABLE",
            mergeStateStatus="CLEAN",
            isDraft=False,
            reviewDecision=None,
            reviews=dict(totalCount=0, nodes=[]),
            reviewThreads=dict(totalCount=0, nodes=[]),
            commits=dict(
                nodes=[
                    dict(commit=dict(oid=HEAD, statusCheckRollup=dict(state="SUCCESS")))
                ]
            ),
        )
        self.repo = dict(
            viewerPermission="WRITE",
            pullRequest=self.pr,
            squashMergeAllowed=True,
            mergeCommitAllowed=True,
            rebaseMergeAllowed=False,
        )
        self.data = dict(repository=self.repo, viewer=dict(login="dev"))
        query = patch.object(merge.badges, "query", return_value=self.data)
        self.query = query.start()
        self.addCleanup(query.stop)
        run = patch.object(merge.subprocess, "run")
        self.write = run.start()
        self.addCleanup(run.stop)
        self.write.return_value = Mock(
            returncode=0,
            stdout=json.dumps(
                dict(
                    data=dict(
                        mergePullRequest=dict(
                            pullRequest=dict(id="id1", state="MERGED", headRefOid=HEAD)
                        )
                    )
                )
            ),
        )

    def check(self):
        return merge.handle("check", URL, HEAD)

    def confirm(self, method="SQUASH"):
        return merge.handle("confirm", URL, HEAD, "id1", "main", "dev", method)

    def test_check_is_read_only_then_one_pinned_mutation(self):
        self.assertEqual(self.check()["plan"]["methods"], ["SQUASH", "MERGE"])
        self.write.assert_not_called()
        self.assertEqual(self.confirm(), dict(merged=True))
        self.assertEqual(self.query.call_count, 2)
        self.write.assert_called_once()
        payload = json.loads(self.write.call_args.kwargs["input"])
        self.assertEqual(
            payload["variables"]["input"],
            dict(pullRequestId="id1", expectedHeadOid=HEAD, mergeMethod="SQUASH"),
        )

    def test_optional_failures_are_green_but_required_rechecked_on_submit(self):
        self.pr["mergeStateStatus"] = "UNSTABLE"
        check = dict(isRequired=False, status="COMPLETED", conclusion="FAILURE")
        commit = self.pr["commits"]["nodes"][0]["commit"]
        commit["statusCheckRollup"] = dict(
            state="FAILURE", contexts=dict(totalCount=1, nodes=[check])
        )
        self.assertIn("plan", self.check())
        check.update(isRequired=True)
        self.assertIn("error", self.confirm())
        self.write.assert_not_called()
        check.update(isRequired=False)
        self.assertTrue(self.confirm()["merged"])
        self.write.assert_called_once()

    def test_blocked_states_never_write(self):
        for change in (
            dict(isDraft=True),
            dict(mergeStateStatus="UNSTABLE"),
            dict(mergeable="CONFLICTING"),
            dict(reviewDecision="REVIEW_REQUIRED"),
            dict(reviewDecision="CHANGES_REQUESTED"),
            dict(reviewThreads=dict(totalCount=1, nodes=[dict(isResolved=False)])),
            dict(reviewThreads=dict(totalCount=1, nodes=[])),
            dict(
                commits=dict(
                    nodes=[
                        dict(
                            commit=dict(
                                oid=HEAD, statusCheckRollup=dict(state="PENDING")
                            )
                        )
                    ]
                )
            ),
            dict(headRefOid="b" * 40),
            dict(baseRefName="production"),
            dict(id="different"),
        ):
            with patch.dict(self.pr, change):
                self.assertIn("error", self.confirm())
        with patch.dict(self.repo, viewerPermission="READ"):
            self.assertIn("error", self.confirm())
        with patch.dict(self.data, viewer=dict(login="other")):
            self.assertIn("error", self.confirm())
        self.assertIn("error", self.confirm("REBASE"))
        self.write.assert_not_called()

    def test_unknown_outcome_never_retries(self):
        self.write.side_effect = subprocess.TimeoutExpired("gh", 1)
        self.assertEqual(self.confirm(), dict(error=merge.UNKNOWN))
        self.write.assert_called_once()

    def test_graphql_error_and_closed_pr(self):
        self.write.return_value = Mock(returncode=0, stdout='{"errors":[{}]}')
        self.assertEqual(self.confirm(), dict(error=merge.UNKNOWN))
        self.pr.update(state="MERGED")
        self.assertEqual(self.confirm(), dict(merged=True))
        self.write.assert_called_once()

    def test_invalid_input_rejected_before_network(self):
        for url, head in (("https://other/repo/pull/20", HEAD), (URL, HEAD[:10])):
            self.assertIn("error", merge.handle("confirm", url, head))
        self.query.assert_not_called()
        self.write.assert_not_called()
