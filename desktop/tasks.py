import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

LOCAL = "main"
REMOTE = "fm-on.sh"
READ = "fm-remote-file.sh"
GET = "get"
STATE_DIR = "state"
SUMMARY = "state/home-summary.json"
SCHEMA = "fm-secondmate-home-summary.v1"
CLASSIFIER = "fm-captain-hold-buckets.v1"
MAX_BYTES = 262144
MAX_AGE = 600
MAX_LABEL = 120
SPACE = " "
META = ".meta"
STATUS = ".status"
ASSIGN = "="
ID = "id"
HOME = "home"
KIND = "kind"
MATE = "secondmate"
PROJECT = "project"
REPO = "repo"
BRANCH = "branch"
PR = "pr"
PR_URL = "pr_url"
TITLE = "title"
NAME = "name"
GENERATED = "generated_epoch"
VALID = "valid"
FORMAT = "schema"
HOLD_VERSION = "hold_classifier_schema"
STATE = "state"
COMPLETION = "completion"
DATE = "date"
UNKNOWN = "unknown"
DONE = "done"
DECISION = "needs-decision"
WORKING = "working"
BLOCKED = "blocked"
QUEUED = "queued"
LANDED = "landed"
ENDPOINTS = "endpoints"
ACTIVE = "active_children"
DECISIONS = "decisions_open"
VERB = "verb"
CAPTAIN = "captain-hold"
HTTPS = "https://"
RESOLVED = "resolved"
CREATED = "created"
ASSIGNED = "assigned"
RECEIVED = "received"
RETRY = "retry"
FAILED = "failed"
PAUSED = "paused"
PARKED = "parked"
WORKER = "worker"
ENDPOINT = "endpoint_task_id"
PROGRESS = "progress"
HISTORY_LIMIT = 200
MILESTONES = {
    "created_epoch": CREATED,
    "assigned_epoch": ASSIGNED,
    "received_epoch": RECEIVED,
    "started_epoch": WORKING,
    "decision_epoch": DECISION,
    "retry_epoch": RETRY,
    "completed_epoch": DONE,
}
HANDOFF = (CREATED, ASSIGNED, RECEIVED)
GROUPS = (
    (LANDED, DONE),
    (QUEUED, QUEUED),
    ("holds", BLOCKED),
    (ACTIVE, UNKNOWN),
    (ENDPOINTS, UNKNOWN),
    (DECISIONS, DECISION),
)
STATES = {DONE, DECISION, WORKING, BLOCKED, QUEUED, PAUSED, PARKED, FAILED}
EVENTS = STATES | set(MILESTONES.values()) | {RESOLVED, PROGRESS}
HANDLE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,119}")
GIT_REF = re.compile(r"[\w.-]+(?:/[\w.-]+)*")
GITHUB_PR = re.compile(r"https://github\.com/[\w.-]+/([\w.-]+)/pull/[1-9]\d*")
SENSITIVE = re.compile(
    r"(?i)(?:token|secret|api[_ -]?key|password|passwd|authorization|bearer|cookie|private[_ -]?key|gh[pousr]_|github_pat_|\bsk-|xox.-|[a-z0-9_]{28}|@|https?://|\d{9})"
)
EVENT = re.compile(r"^([a-z-]+)(?: \[[^\]]+\])*:")
STAMP = re.compile(r"\[at=(\d{9,11})\]")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME_FORMAT = "%Y-%m-%d %H:%M UTC"


def local_read(home, relative):
    path = home / relative
    if (
        path.is_symlink()
        or not path.resolve().is_relative_to(home.resolve())
        or not path.is_file()
    ):
        return ""
    with path.open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    return data.decode() if len(data) <= MAX_BYTES else ""


def meta_for(home, task):
    body = local_read(home, Path(STATE_DIR) / (task + META))
    return dict(line.split(ASSIGN, 1) for line in body.splitlines() if ASSIGN in line)


def label(value):
    if not isinstance(value, str) or SENSITIVE.search(value):
        return ""
    return SPACE.join(value.split())[:MAX_LABEL]


def reference(value):
    return (
        value
        if isinstance(value, str) and GIT_REF.fullmatch(value) and label(value) == value
        else ""
    )


def timestamp(epoch):
    if type(epoch) is int and 0 < epoch <= time.time():
        return datetime.fromtimestamp(epoch, timezone.utc).strftime(TIME_FORMAT)
    return ""


def in_order(events):
    stamps = [stamp for _, stamp in events]
    return stamps == sorted(stamps)


def timeline(home, task, row, local):
    events = []
    for key, verb in MILESTONES.items():
        epoch = row.get(key)
        if key in row:
            events.append((verb, epoch if timestamp(epoch) else 0))
    handoff = [event for event in events if event[0] in HANDOFF]
    milestones = len(events)
    if local:
        lines = local_read(home, Path(STATE_DIR) / (task + STATUS)).splitlines()
        for line in lines:
            event = EVENT.match(line)
            if not event or event[1] not in EVENTS:
                continue
            stamp = STAMP.search(event[0])
            epoch = int(stamp[1]) if stamp else 0
            events.append((event[1], epoch if timestamp(epoch) else 0))
    statuses = events[milestones:]
    skewed = not (in_order(handoff) and in_order(statuses))
    return list(dict.fromkeys(events))[-HISTORY_LIMIT:], skewed


def latest(events):
    if not events:
        return "", 0
    _, newest = max(enumerate(events), key=lambda item: (item[1][1], item[0]))
    return newest


def collect(home: Path, machine: str, run, bin_dir: Path, after=None) -> list[dict]:
    if not HANDLE.fullmatch(machine):
        raise ValueError("Invalid machine")
    local = machine == LOCAL
    if local:
        raw = local_read(home, SUMMARY)
        expected = str(home.resolve())
    else:
        raw = run(bin_dir / REMOTE, machine, READ, GET, SUMMARY, str(MAX_BYTES))
        expected = meta_for(home, machine).get(HOME)
    summary = json.loads(raw)
    if (
        not isinstance(summary, dict)
        or not expected
        or summary.get(HOME) != expected
        or summary.get(FORMAT) != SCHEMA
        or summary.get(HOLD_VERSION) != CLASSIFIER
    ):
        raise ValueError("Unverified home summary")
    generated = summary.get(GENERATED)
    observed = timestamp(generated)
    stale = not observed or time.time() - generated > MAX_AGE
    verified = summary.get(VALID) is True
    if after is not None and (stale or not verified or generated <= after):
        raise ValueError("No verified summary after maintenance started")
    rows = {}
    for group, default in GROUPS:
        items = summary.get(group, [])
        if not isinstance(items, list):
            raise ValueError("Invalid task group")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid task row")
            task = item.get(ID)
            if (
                not isinstance(task, str)
                or not HANDLE.fullmatch(task)
                or not label(task)
            ):
                continue
            state = default
            if group in (ENDPOINTS, ACTIVE):
                state = item.get(STATE, UNKNOWN)
            elif group == DECISIONS:
                verb = item.get(VERB)
                if verb == BLOCKED:
                    if rows.get(task, {}).get(STATE) == DECISION:
                        continue
                    state = BLOCKED
                elif verb not in (DECISION, CAPTAIN):
                    continue
            if (
                not isinstance(state, str)
                or state not in STATES
                or ((stale or not verified) and group != LANDED)
            ):
                state = UNKNOWN
            row = rows.setdefault(task, {})
            row.update(item)
            row[STATE] = state

    tasks = []
    for task, row in rows.items():
        meta = meta_for(home, task) if local else {}
        if meta.get(KIND) == MATE or row.get(KIND) == MATE:
            continue
        project = reference(row.get(REPO)) or reference(
            Path(meta.get(PROJECT, "")).name
        )
        url = row.get(PR_URL) or meta.get(PR, "")
        match = GITHUB_PR.fullmatch(url) if isinstance(url, str) else None
        if match and not SENSITIVE.search(url.removeprefix(HTTPS)):
            project = project or match[1]
        else:
            url = ""
        events, skewed = timeline(home, task, row, local)
        event, last = latest(events)
        updated = timestamp(last)
        worker = row.get(WORKER) or meta.get(ENDPOINT) or task
        if (
            not isinstance(worker, str)
            or not HANDLE.fullmatch(worker)
            or not label(worker)
        ):
            worker = task
        completion = row.get(COMPLETION)
        date = completion.get(DATE) if isinstance(completion, dict) else None
        if row[STATE] == DONE and isinstance(date, str) and ISO_DATE.fullmatch(date):
            updated = date
        tasks.append(
            dict(
                id=task,
                machine=machine,
                project=project,
                state=row[STATE],
                title=label(row.get(TITLE) or row.get(NAME)),
                branch=reference(meta.get(BRANCH)),
                pr=url,
                updated=updated,
                observed=observed,
                epoch=generated if observed else 0,
                worker=worker,
                timeline=events,
                skewed=skewed,
                event=event,
                stale=stale and row[STATE] == UNKNOWN,
                unverified=not verified and row[STATE] == UNKNOWN,
            )
        )
    return tasks
