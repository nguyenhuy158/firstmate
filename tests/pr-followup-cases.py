import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(sys.argv.pop())
URL = "https://github.com/example/project/pull/12"
HEAD = "a" * 40
NEXT_HEAD = "b" * 40
SCHEMA = "fm-pr-review-followup.v1"
TOOL = r'''
import json, os, pathlib, sys
h = pathlib.Path(os.environ["FM_HOME"])
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
with (h / "calls").open("a") as f:
    f.write(json.dumps([name, *args]) + "\n")
def read(name):
    return json.loads((h / name).read_text())
if name == "git":
    project = args[1]
    if args[2:] == ["remote", "get-url", "origin"]:
        print("https://github.com/example/project.git")
    elif "show-ref" in args:
        sys.exit(0 if (h / "branch-exists").exists() else 1)
    elif "--show-toplevel" in args:
        print(project)
    elif "--absolute-git-dir" in args:
        print(h / "common" if (h / "primary").exists() else h / "common/worktrees/worker")
    elif "--git-common-dir" in args:
        print(h / "common")
    elif "symbolic-ref" in args:
        print(read("pr.json")["head"]["ref"])
    elif args[2:] == ["rev-parse", "HEAD"]:
        print(read("pr.json")["head"]["sha"])
    elif args[2:] == ["status", "--porcelain"]:
        print(" M file" if (h / "dirty").exists() else "")
    else:
        sys.exit(1)
elif name == "fm-contributions.sh":
    print(json.dumps(read("owned.json"))) if args == ["owned"] else None
elif name in ("fm-send.sh", "fm-park.sh", "fm-spawn.sh"):
    if args[0] in ("gate", "gate-url"):
        reason = (h / "gate").read_text().strip()
        print(reason or "clean head=" + read("pr.json")["head"]["sha"])
        sys.exit(3 if reason else 0)
    if (h / "delivery-fails").exists():
        sys.exit(1)
elif name in ("gh", "gh-axi"):
    if args[0] != "api":
        sys.exit(1)
    if args[1] == "-i":
        sys.exit(1)
    if any("/rules/branches/" in arg for arg in args):
        print("[]")
        sys.exit(0)
    if any("/branches/" in arg for arg in args):
        print('{"protected":false}')
        sys.exit(0)
    if args[1] == "graphql":
        pr = read("pr.json")
        g = read("gql.json")
        if any("reviewThreads" in a for a in args):
            print(json.dumps([read("park-gql.json")]))
        elif any("checkSuites(first:100,after:$suiteCursor)" in a for a in args):
            print(json.dumps({"data":{"repository":{"pullRequest":{"headRefOid":pr["head"]["sha"],"commits":{"nodes":[{"commit":{"oid":pr["head"]["sha"],"checkSuites":{"pageInfo":{"hasNextPage":False},"nodes":[]}}}]}}}}}))
        else:
            print(json.dumps([g]))
    elif args[1].endswith("/reviews"):
        if "--slurp" in args or "--full" not in args:
            sys.exit(1)
        print("\n".join(json.dumps(page) for page in read("reviews.json")))
    else:
        print(json.dumps(read("pr.json")))
else:
    sys.exit(1)
'''


class FollowupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.TemporaryDirectory(prefix="fm-pr-followup-tests-")
        cls.tools = Path(cls.root.name) / "root"
        shutil.copytree(ROOT / "bin", cls.tools / "bin")
        cls.fakebin = Path(cls.root.name) / "fakebin"
        cls.fakebin.mkdir()
        for name in ("git", "gh", "gh-axi"):
            cls.shim(cls.fakebin / name)
        for name in ("fm-contributions.sh", "fm-send.sh", "fm-park.sh", "fm-spawn.sh"):
            cls.shim(cls.tools / "bin" / name)

    @classmethod
    def tearDownClass(cls):
        cls.root.cleanup()

    @staticmethod
    def shim(path):
        path.write_text("#!" + sys.executable + "\n" + TOOL)
        path.chmod(0o700)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.root.name)
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for name in ("state", "data", "config", "project", "copy"):
            (self.home / name).mkdir()
        self.env = dict(os.environ, FM_HOME=str(self.home), FM_ROOT_OVERRIDE=str(self.tools),
                        FM_STATE_OVERRIDE=str(self.home / "state"), FM_DATA_OVERRIDE=str(self.home / "data"),
                        FM_CONFIG_OVERRIDE=str(self.home / "config"),
                        PATH=str(self.fakebin) + os.pathsep + os.environ["PATH"])
        (self.home / "gate").write_text("")
        (self.home / "config/pr-health-monitor").touch()
        (self.home / "config/review.md").write_text("Authorized synthetic review destination.\n")
        self.policy = dict(schema=SCHEMA, prs={URL: dict(project=str(self.home / "project"),
                           author="owner", reviewer="reviewer", instructions=str(self.home / "config/review.md"),
                           intent="Repair and review this existing synthetic PR.")})
        self.write("config/pr-review-followup.json", self.policy)
        self.pr = dict(state="open", merged_at=None, draft=False, user=dict(login="owner"),
                       mergeable=True, requested_reviewers=[], labels=[],
                       head=dict(sha=HEAD, ref="fix/external-review", repo=dict(full_name="example/project")),
                       base=dict(ref="main", repo=dict(full_name="example/project")))
        self.g = dict(data=dict(repository=dict(pullRequest=dict(headRefOid=HEAD, reviewDecision="REVIEW_REQUIRED",
                      latestReviews=dict(nodes=[]), reviewRequests=dict(nodes=[]),
                      statusCheckRollup=dict(contexts=dict(pageInfo=dict(hasNextPage=False), nodes=[dict(
                          __typename="CheckRun", name="test", status="COMPLETED", conclusion="SUCCESS",
                          startedAt="2026-01-01T00:00:00Z", isRequired=True)]))))))
        self.write("pr.json", self.pr)
        self.write("gql.json", self.g)
        self.write("reviews.json", [[]])
        self.write("owned.json", [dict(url=URL, tasks=["external"], recorded=["external"], final=False)])

    def write(self, name, value):
        (self.home / name).write_text(json.dumps(value))

    def call(self, *args, success=True):
        result = subprocess.run([sys.executable, str(self.tools / "bin/fm-pr-followup.py"), *args],
                                env=self.env, capture_output=True, text=True, timeout=30)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def observe(self, success=True):
        return self.call("observe", URL, str(self.home / "pr.json"), str(self.home / "gql.json"), success=success)

    def row(self):
        return json.loads(self.call("list").stdout)[0]

    def calls(self, name):
        path = self.home / "calls"
        return [row for row in map(json.loads, path.read_text().splitlines()) if row[0] == name] if path.exists() else []

    def owner(self, task="external-review", parked=False):
        (self.home / f"state/{task}.meta").write_text(
            f"kind=ship\nproject={self.home}/project\nworktree={self.home}/copy\nbranch=fix/external-review\npr={URL}\n")
        program = ('. "$1/fm-pr-lib.sh"; fm_pr_poll_prepare "$2" "$3" github "$4" '
                   'github.com example/project 12 "$1/fm-pr-poll.sh" && fm_pr_poll_publish_prepared')
        result = subprocess.run(["bash", "-c", program, "_", str(self.tools / "bin"),
                                 str(self.home / "state"), task, URL],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        if parked:
            (self.home / f"state/{task}.review-park").write_text(f"pr={URL}\nhead={HEAD}\n")

    def ready(self):
        self.observe()
        self.call("route", URL)
        self.owner()
        self.call("attach", URL, "external-review")

    def review(self, state="APPROVED", head=HEAD, reviewer="reviewer", review_id=1):
        return dict(id=review_id, state=state, commit_id=head, user=dict(login=reviewer))

    def test_health_poll_to_ownerless_claim_and_existing_branch_attachment(self):
        result = subprocess.run(["bash", str(self.tools / "bin/fm-pr-health.sh"), "poll"],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pr-review-followup:", result.stdout)
        self.assertIn("pr-review-followup", (self.home / "state/.wake-queue").read_text())
        self.call("route", URL)
        self.assertEqual(self.row()["phase"], "claimed")
        self.assertEqual(self.row()["branch"], "fix/external-review")
        self.call("route", URL)
        self.assertEqual(self.row()["phase"], "claimed")
        self.owner()
        self.call("attach", URL, "external-review")
        self.assertEqual(self.row()["phase"], "watching")

    def pending_reads(self):
        return json.loads((self.home / "state/pr-health.json").read_text())["notifications"]["pending"]

    def health_poll(self):
        result = subprocess.run(["bash", str(self.tools / "bin/fm-pr-health.sh"), "poll"],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_observation_refused_by_lock_is_retried_without_full_sweep(self):
        self.health_poll()
        self.assertEqual(self.call("list").stdout.strip() != "[]", True)
        self.call("route", URL)
        self.pr["head"]["sha"] = NEXT_HEAD
        self.g["data"]["repository"]["pullRequest"]["headRefOid"] = NEXT_HEAD
        self.write("pr.json", self.pr)
        self.write("gql.json", self.g)
        with (self.home / "state/.pr-review-followup.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            refused = self.health_poll()
        self.assertNotIn("observation refused", refused.stdout)
        self.assertEqual(self.pending_reads(), [URL])
        self.assertEqual(self.row()["head"], HEAD)
        retried = self.health_poll()
        self.assertNotIn("observation refused", retried.stdout)
        self.assertEqual(self.row()["head"], NEXT_HEAD)
        wake = (self.home / "state/.wake-queue").read_text()
        self.health_poll()
        self.assertEqual((self.home / "state/.wake-queue").read_text(), wake)
        self.assertEqual(len(json.loads(self.call("list").stdout)), 1)
        self.assertFalse(self.calls("fm-send.sh"))

    def test_permanent_refusal_is_not_reread_or_rewoken(self):
        self.health_poll()
        self.pr["draft"] = True
        self.pr["head"]["sha"] = NEXT_HEAD
        self.g["data"]["repository"]["pullRequest"]["headRefOid"] = NEXT_HEAD
        self.write("pr.json", self.pr)
        self.write("gql.json", self.g)
        self.call("observe", URL, str(self.home / "pr.json"), str(self.home / "gql.json"), success=False)
        refused = self.health_poll()
        self.assertIn("observation refused", refused.stdout)
        self.assertEqual(self.pending_reads(), [])

    def test_live_owner_and_duplicate_sweeps_steer_once(self):
        self.owner()
        self.observe()
        self.call("route", URL)
        self.observe()
        self.call("route", URL)
        self.assertEqual(len(self.calls("fm-send.sh")), 1)
        self.assertEqual(self.row()["phase"], "watching")

    def test_parked_owner_uses_resume_and_preserves_pending_guard(self):
        self.owner(parked=True)
        self.observe()
        self.call("route", URL)
        self.assertEqual(self.calls("fm-park.sh")[0][1:3], ["resume", "external-review"])
        self.assertFalse(self.calls("fm-send.sh"))

    def test_park_pending_refuses_and_never_dispatches(self):
        self.owner(parked=True)
        with (self.home / "state/external-review.review-park").open("a") as handle:
            handle.write("pending=1\n")
        self.observe()
        self.call("route", URL, success=False)
        self.call("route", URL)
        self.assertFalse(self.calls("fm-send.sh"))
        self.assertFalse(self.calls("fm-park.sh"))

    def test_unknown_delivery_survives_restart(self):
        self.owner()
        self.observe()
        (self.home / "delivery-fails").touch()
        self.call("route", URL, success=False)
        self.assertEqual(self.row()["phase"], "delivering")
        self.call("route", URL)
        self.assertEqual(len(self.calls("fm-send.sh")), 1)

    def test_competing_routes_dispatch_one_owner(self):
        self.owner()
        self.observe()
        with concurrent.futures.ThreadPoolExecutor() as pool:
            results = list(pool.map(lambda _: subprocess.run(
                [sys.executable, str(self.tools / "bin/fm-pr-followup.py"), "route", URL],
                env=self.env, capture_output=True, text=True, timeout=30), range(4)))
        self.assertEqual(len(results), 4)
        self.assertTrue(any(result.returncode == 0 for result in results))
        self.assertEqual(len(self.calls("fm-send.sh")), 1)

    def test_dispatch_calls_normal_owner_once_and_attaches_existing_pr(self):
        self.observe()
        self.call("route", URL)
        brief = self.home / "data/external-review/brief.md"
        brief.parent.mkdir()
        brief.write_text("Synthetic completed existing-PR brief.\n")
        self.call("dispatch", URL, "--mode", "no-mistakes", "--yolo", "off", "--harness", "codex")
        self.assertEqual(self.row()["phase"], "launching")
        self.call("dispatch", URL, "--mode", "no-mistakes", "--yolo", "off", success=False)
        calls = self.calls("fm-spawn.sh")
        self.assertEqual(len(calls), 1)
        self.assertIn("fix/", calls[0])
        self.assertIn("--base-branch", calls[0])
        self.owner()
        self.call("attach", URL, "external-review")
        self.assertEqual(self.row()["phase"], "watching")

    def test_unknown_spawn_never_retries(self):
        self.observe()
        self.call("route", URL)
        brief = self.home / "data/external-review/brief.md"
        brief.parent.mkdir()
        brief.write_text("Synthetic completed existing-PR brief.\n")
        (self.home / "delivery-fails").touch()
        self.call("dispatch", URL, "--mode", "direct-PR", "--yolo", "off", success=False)
        self.call("dispatch", URL, "--mode", "direct-PR", "--yolo", "off", success=False)
        self.assertEqual(len(self.calls("fm-spawn.sh")), 1)

    def test_red_pending_unresolved_and_unknown_checks_prevent_request(self):
        self.ready()
        for reason in ("unclean: CI is failure", "unclean: CI is pending", "unclean: 1 review thread(s) unresolved",
                       "unclean: required checks could not be read"):
            with self.subTest(reason=reason):
                (self.home / "gate").write_text(reason)
                self.call("request", URL, "external-review", success=False)
                self.assertEqual(self.row()["requests"], {})

    def test_green_reserves_once_and_records_receipt(self):
        self.ready()
        self.call("request", URL, "external-review")
        self.assertEqual(self.row()["requests"][HEAD]["state"], "reserved")
        self.call("request", URL, "external-review", success=False)
        self.call("receipt", URL, "external-review", HEAD, "https://example.invalid/review/1")
        self.assertEqual(self.row()["requests"][HEAD]["state"], "sent")
        self.call("request", URL, "external-review", success=False)

    def test_existing_github_request_prevents_ping(self):
        self.ready()
        self.pr["requested_reviewers"] = [dict(login="reviewer")]
        self.write("pr.json", self.pr)
        self.call("request", URL, "external-review", success=False)
        self.assertEqual(self.row()["requests"], {})

    def test_changed_head_requeues_owner_and_old_approval_does_not_complete(self):
        self.ready()
        self.call("request", URL, "external-review")
        self.pr["head"]["sha"] = NEXT_HEAD
        self.write("pr.json", self.pr)
        self.call("complete", URL, "external-review", success=False)
        self.g["data"]["repository"]["pullRequest"]["headRefOid"] = NEXT_HEAD
        self.write("gql.json", self.g)
        self.observe()
        self.assertEqual(self.row()["phase"], "queued")
        self.call("route", URL)
        self.write("reviews.json", [[self.review()]])
        self.call("complete", URL, "external-review", success=False)
        self.call("request", URL, "external-review")
        self.assertEqual(len(self.row()["requests"]), 2)

    def test_current_head_approval_requires_latest_active_configured_reviewer(self):
        self.ready()
        for reviews in ([[self.review(head=NEXT_HEAD)]], [[self.review(reviewer="someone")]],
                        [[self.review()], [self.review("DISMISSED", review_id=2)]],
                        [[self.review()], [self.review("CHANGES_REQUESTED", review_id=2)]]):
            self.write("reviews.json", reviews)
            self.call("complete", URL, "external-review", success=False)
        self.write("reviews.json", [[self.review()]])
        self.call("complete", URL, "external-review")
        self.assertEqual(self.row()["phase"], "approved")

    def test_already_approved_never_dispatches(self):
        self.observe()
        self.write("reviews.json", [[self.review()]])
        self.call("route", URL)
        self.assertEqual(self.row()["phase"], "approved")
        self.assertFalse(self.calls("fm-send.sh"))

    def test_stale_changes_can_be_rerequested_but_current_changes_cannot(self):
        self.ready()
        (self.home / "gate").write_text("unclean: changes are requested")
        self.write("reviews.json", [[self.review("CHANGES_REQUESTED")]])
        self.call("request", URL, "external-review", success=False)
        self.write("reviews.json", [[self.review("CHANGES_REQUESTED", head=NEXT_HEAD)]])
        self.call("request", URL, "external-review")
        self.call("complete", URL, "external-review", success=False)

    def test_unauthorized_unowned_draft_fork_stale_and_local_branch_refuse(self):
        self.policy["prs"] = {}
        self.write("config/pr-review-followup.json", self.policy)
        self.observe()
        self.assertEqual(self.call("list").stdout.strip(), "[]")
        self.call("route", URL, success=False)
        self.setUp()
        self.pr["draft"] = True
        self.write("pr.json", self.pr)
        self.observe(success=False)
        self.pr["draft"] = False
        self.pr["head"]["repo"]["full_name"] = "foreign/project"
        self.write("pr.json", self.pr)
        self.observe(success=False)
        self.pr["head"]["repo"]["full_name"] = "example/project"
        self.write("pr.json", self.pr)
        self.observe()
        (self.home / "branch-exists").touch()
        self.call("route", URL, success=False)
        (self.home / "branch-exists").unlink()
        self.pr["head"]["sha"] = NEXT_HEAD
        self.write("pr.json", self.pr)
        self.call("route", URL, success=False)
        self.write("owned.json", [])
        self.call("route", URL, success=False)

    def test_multiple_owners_and_primary_attachment_refuse(self):
        self.observe()
        self.owner("one")
        self.owner("two")
        self.call("route", URL, success=False)
        (self.home / "state/one.meta").unlink()
        (self.home / "state/two.meta").unlink()
        self.call("route", URL)
        self.owner()
        (self.home / "primary").touch()
        self.call("attach", URL, "external-review", success=False)

    def test_personal_buzz_and_unsafe_config_refuse(self):
        self.policy["prs"][URL]["transport"] = "buzz"
        self.write("config/pr-review-followup.json", self.policy)
        self.observe(success=False)
        self.policy["prs"][URL]["business"] = True
        self.policy["prs"][URL]["instructions"] = str(self.home / "gate")
        self.write("config/pr-review-followup.json", self.policy)
        self.observe(success=False)

    def test_disabled_leaves_state_untouched(self):
        (self.home / "config/pr-review-followup.json").unlink()
        self.observe()
        self.assertEqual(self.call("list").stdout.strip(), "[]")
        self.assertFalse((self.home / "state/pr-review-followup.json").exists())
        self.assertFalse(self.calls("gh-axi"))

    def test_untrusted_poll_and_unpublished_changes_prevent_review(self):
        self.ready()
        (self.home / "dirty").touch()
        self.call("request", URL, "external-review", success=False)
        (self.home / "dirty").unlink()
        (self.home / "state/external-review.check.sh").write_text("untrusted replacement\n")
        self.call("request", URL, "external-review", success=False)
        self.assertEqual(self.row()["requests"], {})

    def test_url_gate_uses_real_park_readiness_without_a_task(self):
        timestamp = "2026-01-01T00:00:00Z"
        checks = dict(state="SUCCESS", contexts=dict(pageInfo=dict(hasNextPage=False), nodes=[dict(
            __typename="CheckRun", name="test", status="COMPLETED", conclusion="SUCCESS",
            startedAt=timestamp, completedAt=timestamp)]))
        pr = dict(state="OPEN", isDraft=False, headRefOid=HEAD, baseRefName="main", mergeable="MERGEABLE",
                  mergeStateStatus="BLOCKED", reviewDecision="REVIEW_REQUIRED",
                  commits=dict(nodes=[dict(commit=dict(oid=HEAD, committedDate=timestamp,
                       checkSuites=dict(nodes=[dict(createdAt=timestamp)]), statusCheckRollup=checks))]),
                  reviewThreads=dict(totalCount=0, nodes=[]), reviews=dict(totalCount=0, nodes=[]),
                  comments=dict(totalCount=0, nodes=[], pageInfo=dict(hasNextPage=False)))
        for expected, head, draft in ((0, HEAD, False), (3, NEXT_HEAD, False), (3, HEAD, True)):
            pr["isDraft"] = draft
            self.write("park-gql.json", dict(data=dict(repository=dict(pullRequest=pr))))
            result = subprocess.run(["bash", str(ROOT / "bin/fm-park.sh"), "gate-url", URL,
                                     "--expect-head", head], env=self.env, capture_output=True,
                                    text=True, timeout=30)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_explicit_blocker_cannot_be_cleared_by_a_worker_approval(self):
        self.ready()
        self.call("block", URL, "Needs a scope decision")
        self.write("reviews.json", [[self.review()]])
        self.call("complete", URL, "external-review", success=False)
        self.call("request", URL, "external-review", success=False)

    def test_foreign_author_refuses_before_any_owner_dispatch(self):
        self.pr["user"]["login"] = "foreign-author"
        self.write("pr.json", self.pr)
        self.observe(success=False)
        self.assertFalse(self.calls("fm-send.sh"))
        self.assertFalse(self.calls("fm-spawn.sh"))

    def test_approval_does_not_override_another_reviewers_stale_change_request(self):
        self.ready()
        (self.home / "gate").write_text("unclean: changes are requested")
        self.write("reviews.json", [[self.review(), self.review("CHANGES_REQUESTED", head=NEXT_HEAD,
                                                               reviewer="another", review_id=2)]])
        self.call("request", URL, "external-review", success=False)
        self.assertEqual(self.row()["phase"], "watching")
        self.assertEqual(self.row()["requests"], {})

    def scope_only(self):
        rule = self.policy["prs"].pop(URL)
        self.policy["projects"] = {"example/project": rule}
        self.write("config/pr-review-followup.json", self.policy)

    def test_scoped_enrollment_wakes_supervisor_then_materializes_exact_policy(self):
        self.scope_only()
        result = subprocess.run(["bash", str(self.tools / "bin/fm-pr-health.sh"), "poll"],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("policy-required", result.stdout)
        self.assertEqual(self.row()["phase"], "policy-required")
        wake = (self.home / "state/.wake-queue").read_text()
        self.observe()
        self.assertEqual((self.home / "state/.wake-queue").read_text(), wake)
        self.call("route", URL, success=False)
        self.assertFalse(self.calls("fm-spawn.sh"))
        self.assertFalse(self.calls("fm-send.sh"))
        self.call("authorize", URL)
        saved = json.loads((self.home / "config/pr-review-followup.json").read_text())
        self.assertEqual(saved["prs"][URL]["project"], self.policy["projects"]["example/project"]["project"])
        self.assertEqual(saved["prs"][URL]["author"], "owner")
        self.assertEqual(self.row()["phase"], "queued")
        self.call("authorize", URL, success=False)
        self.call("route", URL)
        self.assertEqual(self.row()["phase"], "claimed")

    def test_scoped_intake_never_authorizes_foreign_or_unowned_links(self):
        self.scope_only()
        self.pr["user"]["login"] = "foreign"
        self.write("pr.json", self.pr)
        self.observe()
        self.assertEqual(self.call("list").stdout.strip(), "[]")
        self.call("authorize", URL, success=False)
        self.pr["user"]["login"] = "owner"
        self.write("pr.json", self.pr)
        self.write("owned.json", [])
        self.observe(success=False)
        self.assertEqual(self.call("list").stdout.strip(), "[]")
        self.assertFalse(self.calls("fm-spawn.sh"))

    def test_scoped_intake_rechecks_head_and_preserves_withdrawal(self):
        self.scope_only()
        self.observe()
        self.pr["head"]["sha"] = NEXT_HEAD
        self.write("pr.json", self.pr)
        self.call("authorize", URL, success=False)
        self.pr["head"]["sha"] = HEAD
        self.write("pr.json", self.pr)
        self.call("authorize", URL)
        self.write("config/pr-review-followup.json", self.policy)
        self.observe()
        self.assertEqual(self.row()["phase"], "blocked")
        self.call("authorize", URL, success=False)
        self.call("route", URL, success=False)

    def test_scoped_intake_can_be_blocked_without_creating_authority(self):
        self.scope_only()
        self.observe()
        self.call("block", URL, "Private route requires clarification")
        self.call("authorize", URL, success=False)
        self.assertEqual(json.loads((self.home / "config/pr-review-followup.json").read_text())["prs"], {})


unittest.main()
