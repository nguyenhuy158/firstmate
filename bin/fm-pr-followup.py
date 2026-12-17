#!/usr/bin/env python3
import argparse
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace


POLICY_FILE = "pr-review-followup.json"
STATE_FILE = "pr-review-followup.json"
LOCK_FILE = ".pr-review-followup.lock"
SCHEMA = "fm-pr-review-followup.v1"
PR_PATTERN = r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/pull/([1-9][0-9]*)"
TASK_PATTERN = r"[a-zA-Z0-9][a-zA-Z0-9_-]*"
REPOSITORY_PATTERN = r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+"
HEAD_PATTERN = r"[a-fA-F0-9]{40}"
READ_SECONDS = 20
ACTION_SECONDS = 120
SPAWN_SECONDS = 900
CAPACITY_EXIT = 75
LOCK_BUSY_EXIT = os.EX_TEMPFAIL
PRIVATE_MODE = 0o600
MAX_TASK_LENGTH = 64
PARK_CHANGES_LINE = "unclean: changes are requested"
QUEUED = "queued"
POLICY_REQUIRED = "policy-required"
CLAIMED = "claimed"
LAUNCHING = "launching"
DELIVERING = "delivering"
WATCHING = "watching"
BLOCKED = "blocked"
APPROVED = "approved"
CLOSED = "closed"
RESERVED = "reserved"
SENT = "sent"
SHIP = "ship"
OPEN = "open"
APPROVAL = "APPROVED"
CHANGES = "CHANGES_REQUESTED"
DISMISSED = "DISMISSED"
GITHUB = "github"
BUZZ = "buzz"
OBSERVE = "observe"
LIST = "list"
ROUTE = "route"
AUTHORIZE = "authorize"
DISPATCH = "dispatch"
ATTACH = "attach"
REQUEST = "request"
RECEIPT = "receipt"
COMPLETE = "complete"
BLOCK = "block"
WAKE_PROGRAM = '. "$1/fm-wake-lib.sh"; fm_wake_append check pr-review-followup "$2"'
POLL_TRUST_PROGRAM = '. "$1/fm-pr-lib.sh"; fm_pr_poll_artifacts_valid "$2" "$3" "$1/fm-pr-poll.sh"'
CONTRIBUTIONS_SCRIPT = "fm-contributions.sh"
PARK_SCRIPT = "fm-park.sh"
SEND_SCRIPT = "fm-send.sh"
SPAWN_SCRIPT = "fm-spawn.sh"
FOLLOWUP_SCRIPT = "fm-pr-followup.py"
REVIEW_FIELDS = "[.[] | {id,state,commit_id,user:{login:.user.login}}]"
ORIGIN_REMOTE = "origin"
HEAD_REF = "HEAD"
CONFIG_DIRECTORY = "config"
STATE_DIRECTORY = "state"
DATA_DIRECTORY = "data"
META_SEPARATOR = "="
NO_MISTAKES = "no-mistakes"
DIRECT_PR = "direct-PR"
YOLO_ON = "on"
YOLO_OFF = "off"


@dataclasses.dataclass
class Policy:
    project: str
    author: str
    reviewer: str
    instructions: str
    intent: str
    transport: str = GITHUB
    business: bool = False


@dataclasses.dataclass
class Entry:
    url: str
    head: str
    branch: str
    base: str
    fingerprint: str = ""
    phase: str = QUEUED
    owner: str = ""
    reason: str = ""
    requests: dict = dataclasses.field(default_factory=dict)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(args, timeout=READ_SECONDS):
    return subprocess.run(args, check=True, capture_output=True, text=True,
                          timeout=timeout).stdout.strip()


def read_json(path):
    require(path.is_file() and not path.is_symlink(), f"unsafe or missing file: {path}")
    return json.loads(path.read_text())


def objectify(value):
    return json.loads(json.dumps(value), object_hook=lambda values: SimpleNamespace(**values))


def metadata(path):
    require(path.is_file() and not path.is_symlink(), f"unsafe metadata: {path}")
    return dict(line.split(META_SEPARATOR, 1) for line in path.read_text().splitlines() if META_SEPARATOR in line)


class Followup:
    def __init__(self):
        self.bin = Path(__file__).resolve().parent
        self.home = Path(os.environ.get("FM_HOME", self.bin.parent)).resolve()
        self.state = Path(os.environ.get("FM_STATE_OVERRIDE", self.home / STATE_DIRECTORY))
        self.config = Path(os.environ.get("FM_CONFIG_OVERRIDE", self.home / CONFIG_DIRECTORY))
        self.policy_path = self.config / POLICY_FILE
        self.record_path = self.state / STATE_FILE
        self.entries = {}
        self.policies = {}
        self.projects = {}
        self.policy_document = {}

    def load_policy(self):
        if not self.policy_path.exists():
            return False
        self.policy_document = read_json(self.policy_path)
        raw = objectify(self.policy_document)
        require(raw.schema == SCHEMA, "unsupported follow-up policy schema")
        for url, rule in vars(getattr(raw, "prs", SimpleNamespace())).items():
            require(re.fullmatch(PR_PATTERN, url), "policy requires exact GitHub PR URLs")
            self.policies[url] = self.validate_policy(rule)
        for repository, rule in vars(getattr(raw, "projects", SimpleNamespace())).items():
            require(re.fullmatch(REPOSITORY_PATTERN, repository), "project intake requires an exact repository")
            require(repository.casefold() not in self.projects, "duplicate project scope")
            self.projects[repository.casefold()] = self.validate_policy(rule)
        return True

    def validate_policy(self, rule):
        policy = Policy(**vars(rule))
        require(Path(policy.project).is_absolute(), "project must be an absolute path")
        require(Path(policy.instructions).is_absolute(), "instructions must be an absolute private path")
        require(policy.author and policy.reviewer, "author and reviewer must be explicit")
        require(policy.intent.strip(), "record the exact authorization for this scope")
        require(policy.transport in (GITHUB, BUZZ), "unsupported review transport")
        require(policy.transport != BUZZ or policy.business is True,
                "Buzz requires explicit business repository authorization")
        return policy

    def project_policy(self, url):
        match = re.fullmatch(PR_PATTERN, url)
        return self.projects.get(match.group(1).casefold()) if match else None

    @contextlib.contextmanager
    def locked(self):
        require(self.state.is_dir() and not self.state.is_symlink(), "unsafe state directory")
        lock = self.state / LOCK_FILE
        require(not lock.is_symlink(), "unsafe follow-up lock")
        descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, PRIVATE_MODE)
        with os.fdopen(descriptor, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.record_path.exists():
                raw = objectify(read_json(self.record_path))
                require(raw.schema == SCHEMA, "unsupported follow-up state schema")
                self.entries = {url: Entry(**vars(row))
                                for url, row in vars(raw.prs).items()}
                for entry in self.entries.values():
                    entry.requests = {head: vars(request) for head, request in vars(entry.requests).items()}
            yield

    def save(self):
        self.atomic_write(self.record_path, dict(schema=SCHEMA, prs={url: dataclasses.asdict(entry)
                          for url, entry in self.entries.items()}))

    def atomic_write(self, path, value):
        require(not path.is_symlink(), "unsafe follow-up destination")
        descriptor, name = tempfile.mkstemp(prefix=".pr-review-followup-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w") as handle:
                json.dump(value, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def command(self, name, *args):
        return run([str(self.bin / name), *args], ACTION_SECONDS)

    def owned(self, url):
        rows = objectify(json.loads(self.command(CONTRIBUTIONS_SCRIPT, "owned")))
        return next((row for row in rows if row.url == url and not row.final), None)

    def policy(self, url, intake=False):
        policy = self.policies.get(url) or (self.project_policy(url) if intake else None)
        require(policy is not None, "PR requires exact private policy authorization before action")
        require(self.owned(url), "PR is no longer owned by this home")
        require(Path(policy.instructions).is_file(), "private review instructions missing")
        require(not Path(policy.instructions).is_symlink(), "unsafe private review instructions")
        require(Path(policy.instructions).resolve().is_relative_to(self.config.resolve()),
                "review instructions must remain in this home's private config")
        remote = run(["git", "-C", policy.project, "remote", "get-url", ORIGIN_REMOTE])
        repository = re.fullmatch(PR_PATTERN, url).group(1)
        accepted = (f"https://github.com/{repository}", f"git@github.com:{repository}",
                    f"ssh://git@github.com/{repository}")
        require(remote.removesuffix(".git").lower() in [value.lower() for value in accepted],
                "configured project does not own this PR repository")
        return policy

    def forge(self, url, suffix=""):
        repository, number = re.fullmatch(PR_PATTERN, url).groups()
        endpoint = f"repos/{repository}/pulls/{number}{suffix}"
        args = ["gh-axi", "api", endpoint, "--full"]
        if suffix:
            args += ["--paginate", "--jq", REVIEW_FIELDS]
        raw = run(args)
        if suffix:
            decoder = json.JSONDecoder()
            value = []
            require(raw.strip(), "empty paginated forge result")
            while raw.strip():
                page, end = decoder.raw_decode(raw.lstrip())
                require(isinstance(page, list), "incomplete paginated forge result")
                value.extend(page)
                raw = raw.lstrip()[end:]
        else:
            value = json.loads(raw)
        return objectify(value)

    def eligible(self, url, pr, policy):
        repository = re.fullmatch(PR_PATTERN, url).group(1)
        require(pr.state == OPEN and pr.merged_at is None, "PR is no longer open")
        require(pr.draft is False, "draft PR requires an explicit decision")
        require(pr.user.login.casefold() == policy.author.casefold(), "PR author not authorized")
        require(pr.head.repo.full_name.casefold() == repository.casefold()
                and pr.base.repo.full_name.casefold() == repository.casefold(),
                "fork PR follow-up is not supported")
        require(pr.head.ref != pr.base.ref, "refusing default/base branch as the PR head")
        require(re.fullmatch(HEAD_PATTERN, pr.head.sha), "forge did not return a full commit SHA")
        return pr

    def fresh(self, entry, policy):
        pr = self.eligible(entry.url, self.forge(entry.url), policy)
        require(pr.head.sha == entry.head and pr.head.ref == entry.branch and pr.base.ref == entry.base,
                "PR head or branch changed; wait for the next health observation")
        return pr

    def wake(self, entry):
        payload = f"pr-review-followup: {entry.url} {entry.phase} head={entry.head}; load pr-review-followup"
        environment = dict(os.environ, FM_HOME=str(self.home), FM_STATE_OVERRIDE=str(self.state),
                           STATE=str(self.state), FM_WAKE_QUEUE=str(self.state / ".wake-queue"),
                           FM_WAKE_QUEUE_LOCK=str(self.state / ".wake-queue.lock"))
        subprocess.run(["bash", "-c", WAKE_PROGRAM, "_", str(self.bin), payload],
                       env=environment, check=True, capture_output=True, timeout=READ_SECONDS)
        print(payload)

    def observe(self, url, rest_path, graphql_path):
        if url not in self.policies and self.project_policy(url) is None:
            return
        pr = objectify(read_json(Path(rest_path)))
        raw_graphql = read_json(Path(graphql_path))
        graphql = objectify(raw_graphql).data.repository.pullRequest
        require(graphql.headRefOid == pr.head.sha, "incoherent health observation")
        entry = self.entries.get(url)
        if pr.state != OPEN or pr.merged_at is not None:
            if entry is not None and entry.phase != CLOSED:
                entry.phase = CLOSED
                self.save()
            return
        policy = self.policy(url, intake=True)
        if url not in self.policies and pr.user.login.casefold() != policy.author.casefold():
            return
        self.eligible(url, pr, policy)
        initial_phase = QUEUED if url in self.policies else POLICY_REQUIRED
        fingerprint = hashlib.sha256(json.dumps(raw_graphql, sort_keys=True).encode()).hexdigest()
        if entry is None:
            entry = Entry(url=url, head=pr.head.sha, branch=pr.head.ref, base=pr.base.ref, phase=initial_phase)
            self.entries[url] = entry
        elif url not in self.policies and entry.phase not in (POLICY_REQUIRED, BLOCKED):
            entry.phase, entry.reason = BLOCKED, "exact policy withdrawn; reconcile before further action"
        elif entry.head != pr.head.sha:
            entry.head, entry.branch, entry.base = pr.head.sha, pr.head.ref, pr.base.ref
            if entry.phase not in (BLOCKED, DELIVERING, CLAIMED, LAUNCHING):
                entry.phase = initial_phase
        elif entry.phase == POLICY_REQUIRED and url in self.policies:
            entry.phase = QUEUED
        elif entry.phase == APPROVED and entry.fingerprint != fingerprint:
            entry.phase = QUEUED
        else:
            return
        entry.fingerprint = fingerprint
        self.wake(entry)
        self.save()

    def authorize(self, entry):
        require(entry.phase == POLICY_REQUIRED, "only a pending policy intake can be authorized")
        policy = self.policy(entry.url, intake=True)
        self.fresh(entry, policy)
        require(read_json(self.policy_path) == self.policy_document,
                "private policy changed during authorization; reread before retrying")
        document = objectify(self.policy_document)
        exact = vars(getattr(document, "prs", SimpleNamespace()))
        exact[entry.url] = objectify(dataclasses.asdict(policy))
        document.prs = SimpleNamespace(**exact)
        encoded = json.loads(json.dumps(document, default=vars))
        self.atomic_write(self.policy_path, encoded)
        self.policies[entry.url] = policy
        entry.phase = QUEUED
        self.wake(entry)
        self.save()

    def owner_candidates(self, entry, policy):
        owned = self.owned(entry.url)
        ids = set(owned.tasks)
        candidates = []
        for path in self.state.glob("*.meta"):
            meta = objectify(metadata(path))
            task = path.stem
            if getattr(meta, "pr", "") != entry.url and task not in ids:
                continue
            require(getattr(meta, "kind", SHIP) == SHIP and not getattr(meta, "remote_host", ""),
                    "owner belongs to another role or home; route through its supervisor")
            require(Path(meta.project).resolve() == Path(policy.project).resolve(), "owner project mismatch")
            require(getattr(meta, "pr", entry.url) == entry.url, "owner moved to another PR")
            candidates.append(task)
        require(len(candidates) <= 1, "multiple owners require reconciliation before dispatch")
        return candidates

    def route(self, entry, policy):
        self.fresh(entry, policy)
        if entry.phase != QUEUED:
            return
        if self.approved(entry, policy):
            try:
                self.command(PARK_SCRIPT, "gate-url", entry.url, "--expect-head", entry.head)
            except subprocess.CalledProcessError:
                pass
            else:
                self.fresh(entry, policy)
                entry.phase = APPROVED
                self.save()
                return
        candidates = self.owner_candidates(entry, policy)
        if not candidates:
            require(not entry.owner, "recorded owner disappeared; recover it instead of dispatching twice")
            task = entry.branch.rsplit("/", 1)[-1]
            require(re.fullmatch(TASK_PATTERN, task) and len(task) <= MAX_TASK_LENGTH,
                    "PR branch cannot be represented by a task id; explicit adoption required")
            data = Path(os.environ.get("FM_DATA_OVERRIDE", self.home / DATA_DIRECTORY))
            require(not (self.state / f"{task}.meta").exists() and not (data / task).exists(),
                    "PR branch task name is already used; reconcile ownership")
            probe = subprocess.run(["git", "-C", policy.project, "show-ref", "--verify", "--quiet",
                                    f"refs/heads/{entry.branch}"], capture_output=True, timeout=READ_SECONDS)
            require(probe.returncode == 1, "PR branch already exists locally or cannot be inspected; preserve it")
            entry.owner = task
            entry.phase = CLAIMED
            self.save()
            return
        entry.owner = candidates[0]
        entry.phase = DELIVERING
        self.save()
        message = (f"Follow up existing PR {entry.url} at observed head {entry.head}. "
                   f"Load {self.bin.parent}/.agents/skills/pr-review-followup/SKILL.md worker workflow. "
                   f"Run its helper as FM_HOME={shlex.quote(str(self.home))} "
                   f"python3 {shlex.quote(str(self.bin / FOLLOWUP_SCRIPT))}. "
                   f"Private routing instructions: {policy.instructions}. "
                   "Repair CI and actionable findings first, then obtain a current-head GitHub approval. "
                   "Use the existing PR only; do not create or merge a PR.")
        parked = self.state / f"{entry.owner}.review-park"
        if parked.exists():
            park = objectify(metadata(parked))
            require(getattr(park, "pending", "") != "1" and not getattr(park, "resume_error", ""),
                    "parking or failed resume needs reconciliation")
            self.command(PARK_SCRIPT, "resume", entry.owner, "--trigger", message)
        else:
            self.command(SEND_SCRIPT, entry.owner, message)
        entry.phase = WATCHING
        self.save()

    def dispatch(self, entry, policy, args):
        require(entry.phase == CLAIMED, "intake already launched or delivery unknown; reconcile, never respawn")
        require(re.fullmatch(TASK_PATTERN, entry.owner), "invalid claimed task identity")
        self.fresh(entry, policy)
        require(not self.owner_candidates(entry, policy), "an owner appeared; reconcile instead of spawning")
        require(not (self.state / f"{entry.owner}.meta").exists(), "claimed task already has launch metadata")
        data = Path(os.environ.get("FM_DATA_OVERRIDE", self.home / DATA_DIRECTORY))
        require((data / entry.owner / "brief.md").is_file(), "scaffold and fill the existing-PR brief first")
        prefix = entry.branch[:-len(entry.owner)]
        command = [str(self.bin / SPAWN_SCRIPT), entry.owner, policy.project,
                   "--branch-prefix", prefix, "--base-branch", entry.base,
                   "--mode", args.mode, "--yolo", args.yolo]
        for field in ("harness", "model", "effort", "dispatch_override", "backend", "account", "upstream_consent"):
            value = getattr(args, field)
            if value is not None:
                command += ["--" + field.replace("_", "-"), value]
        entry.phase = LAUNCHING
        self.save()
        try:
            output = run(command, SPAWN_SECONDS)
        except subprocess.CalledProcessError as error:
            if error.returncode == CAPACITY_EXIT:
                entry.phase, entry.reason = CLAIMED, "capacity deferred; retry through normal backlog supervision"
                self.save()
            raise
        print(output)


    def attached(self, entry, policy, task):
        require(task == entry.owner and re.fullmatch(TASK_PATTERN, task), "task does not own the claim")
        meta = objectify(metadata(self.state / f"{task}.meta"))
        require(meta.kind == SHIP and Path(meta.project).resolve() == Path(policy.project).resolve(),
                "attached task must be a ship in the authorized project")
        require(not getattr(meta, "remote_host", ""), "remote owner must use its own home")
        worktree = Path(meta.worktree).resolve()
        require(worktree != Path(policy.project).resolve(), "worker must use an isolated worktree")
        top = run(["git", "-C", str(worktree), "rev-parse", "--show-toplevel"])
        require(Path(top).resolve() == worktree, "worker path is not a worktree root")
        git_dir = run(["git", "-C", str(worktree), "rev-parse", "--absolute-git-dir"])
        common = run(["git", "-C", str(worktree), "rev-parse", "--path-format=absolute", "--git-common-dir"])
        require(Path(git_dir).resolve() != Path(common).resolve(), "primary checkout is not isolated")
        branch = run(["git", "-C", str(worktree), "symbolic-ref", "--quiet", "--short", HEAD_REF])
        require(branch == entry.branch, "worker checkout is not on the existing PR branch")
        require(run(["git", "-C", str(worktree), "rev-parse", HEAD_REF]) == entry.head,
                "worker checkout differs from the observed PR head")
        require(not run(["git", "-C", str(worktree), "status", "--porcelain"]),
                "worker has unpublished changes; finish repair before requesting review")
        require(getattr(meta, "pr", "") == entry.url, "arm the existing PR merge poll before attaching")
        require(meta.branch == entry.branch, "worker must retain the existing PR branch")
        run(["bash", "-c", POLL_TRUST_PROGRAM, "_", str(self.bin), str(self.state), task])
        return meta

    def approved(self, entry, policy):
        latest = None
        for review in self.forge(entry.url, "/reviews"):
            if review.user.login.casefold() != policy.reviewer.casefold():
                continue
            if review.state in (APPROVAL, CHANGES, DISMISSED):
                if latest is None or review.id > latest.id:
                    latest = review
        return latest is not None and latest.state == APPROVAL and latest.commit_id == entry.head

    def green(self, entry, policy, task, rerequest=False):
        self.attached(entry, policy, task)
        self.fresh(entry, policy)
        try:
            self.command(PARK_SCRIPT, "gate", task, "--expect-head", entry.head)
        except subprocess.CalledProcessError as error:
            require(rerequest and error.stdout.strip() == PARK_CHANGES_LINE,
                    f"review readiness refused: {error.stdout.strip()}")
            latest = {}
            for review in self.forge(entry.url, "/reviews"):
                if review.state in (APPROVAL, CHANGES, DISMISSED):
                    login = review.user.login.casefold()
                    if login not in latest or review.id > latest[login].id:
                        latest[login] = review
            changes = [review for review in latest.values() if review.state == CHANGES]
            require(changes and all(review.commit_id and review.commit_id != entry.head for review in changes),
                    "current-head changes requested still need repair")

    def request(self, entry, policy, task):
        require(entry.phase == WATCHING, "route and attach this owner before requesting review")
        self.green(entry, policy, task, rerequest=True)
        if self.approved(entry, policy):
            self.green(entry, policy, task)
            self.fresh(entry, policy)
            entry.phase = APPROVED
            self.save()
            return
        pr = self.fresh(entry, policy)
        require(not any(user.login.casefold() == policy.reviewer.casefold() for user in pr.requested_reviewers),
                "configured reviewer already requested; watch rather than ping again")
        require(entry.head not in entry.requests,
                "review request already reserved or sent; reconcile delivery instead of repeating")
        entry.requests[entry.head] = dict(state=RESERVED, evidence="")
        self.save()

    def execute(self, args):
        if not self.load_policy():
            require(args.command in (OBSERVE, LIST), "follow-up is disabled")
            if args.command == LIST:
                print("[]")
            return
        with self.locked():
            if args.command == OBSERVE:
                self.observe(args.url, args.rest, args.graphql)
                return
            if args.command == LIST:
                print(json.dumps([dataclasses.asdict(row) for url, row in self.entries.items()
                                  if url in self.policies or self.project_policy(url) is not None], sort_keys=True))
                return
            if args.command == AUTHORIZE:
                require(args.url in self.entries, "no health observation yet")
                self.authorize(self.entries[args.url])
                print(json.dumps(dataclasses.asdict(self.entries[args.url]), sort_keys=True))
                return
            policy = self.policy(args.url, intake=args.command == BLOCK)
            require(args.url in self.entries, "no health observation yet")
            entry = self.entries[args.url]
            if args.command == ROUTE:
                self.route(entry, policy)
            elif args.command == ATTACH:
                self.fresh(entry, policy)
                self.attached(entry, policy, args.task)
                require(entry.phase in (CLAIMED, LAUNCHING), "only a reserved intake can attach")
                entry.phase = WATCHING
                self.save()
            elif args.command == DISPATCH:
                self.dispatch(entry, policy, args)
            elif args.command == REQUEST:
                self.request(entry, policy, args.task)
            elif args.command == RECEIPT:
                self.attached(entry, policy, args.task)
                require(args.head in entry.requests, "no review reservation at that head")
                require(args.evidence.startswith("https://"), "delivery evidence must be a permalink")
                previous = objectify(entry.requests[args.head])
                require(previous.state == RESERVED or previous.evidence == args.evidence,
                        "existing delivery receipt differs; reconcile without overwriting evidence")
                entry.requests[args.head] = dict(state=SENT, evidence=args.evidence)
                self.save()
            elif args.command == COMPLETE:
                require(entry.phase in (WATCHING, APPROVED), "unresolved routing or blocker prevents completion")
                self.green(entry, policy, args.task)
                require(self.approved(entry, policy), "configured reviewer has not approved this head")
                self.fresh(entry, policy)
                entry.phase = APPROVED
                self.save()
            elif args.command == BLOCK:
                require(args.reason.strip(), "blocker must name the next action")
                entry.phase, entry.reason = BLOCKED, args.reason
                self.save()
            print(json.dumps(dataclasses.asdict(entry), sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description="Own review follow-up without duplicate dispatch or review delivery.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(LIST)
    observe = commands.add_parser(OBSERVE)
    observe.add_argument("url")
    observe.add_argument("rest")
    observe.add_argument("graphql")
    for command in (ROUTE, AUTHORIZE, DISPATCH, ATTACH, REQUEST, RECEIPT, COMPLETE, BLOCK):
        action = commands.add_parser(command)
        action.add_argument("url")
        if command in (ATTACH, REQUEST, RECEIPT, COMPLETE):
            action.add_argument("task")
        if command == RECEIPT:
            action.add_argument("head")
            action.add_argument("evidence")
        if command == BLOCK:
            action.add_argument("reason")
        if command == DISPATCH:
            action.add_argument("--mode", required=True, choices=(NO_MISTAKES, DIRECT_PR))
            action.add_argument("--yolo", required=True, choices=(YOLO_ON, YOLO_OFF))
            for option in ("--harness", "--model", "--effort", "--dispatch-override", "--backend",
                           "--account", "--upstream-consent"):
                action.add_argument(option)
    try:
        Followup().execute(parser.parse_args())
    except BlockingIOError as error:
        print(f"pr-review-followup busy: {error}", file=sys.stderr)
        return LOCK_BUSY_EXIT
    except (ValueError, OSError, AttributeError, TypeError, subprocess.SubprocessError) as error:
        print(f"pr-review-followup refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
