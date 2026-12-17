from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import time

import hosts
import storage
import tasks as t

JOURNALS = storage.ROOT / "history"
DB = "desktop-task-history.sqlite3"
CONFIG = Path("config/desktop-stall-seconds")
DEFAULT_THRESHOLD = 900
POLL_GAP = 180
MAX_THRESHOLD = 86400
HISTORY_LIMIT = 500
PRIVATE = 0o600
MACHINE = "machine"
WORKER = t.WORKER
EPOCH = "epoch"
TIMELINE = "timeline"
SKEWED = "skewed"
OBSERVED = "observed"
UPDATED = "updated"
EVENT = "event"
STALE = "stale"
UNVERIFIED = "unverified"
STAMP = "stamp"
MEASURED = "measured"
DURATION = "duration"
RETAIN = (
    t.ID,
    MACHINE,
    WORKER,
    t.STATE,
    t.PROJECT,
    t.PR,
    EPOCH,
    OBSERVED,
    UPDATED,
    EVENT,
    STALE,
    UNVERIFIED,
)
OFFLINE = "VM mất kết nối"
OLD = "Dữ liệu cũ"
NO_PROGRESS = "Chưa có tiến độ mới"
NOT_ACCEPTED = "Chưa nhận việc"
CHECK = "Chờ quyết định"
BLOCK = "Bị chặn"
RUNNING = {t.WORKING, t.PROGRESS}
WAITING = {
    t.CREATED,
    t.QUEUED,
    t.ASSIGNED,
    t.RECEIVED,
    t.DECISION,
    t.BLOCKED,
    t.RETRY,
    t.PAUSED,
    t.PARKED,
}
COMPLETE = {t.DONE, t.FAILED}
CREATE_CACHE = (
    "CREATE TABLE IF NOT EXISTS current (task TEXT PRIMARY KEY, snapshot TEXT NOT NULL)"
)
CREATE_LOG = """CREATE TABLE IF NOT EXISTS events (
task TEXT, machine TEXT, worker TEXT, project TEXT, pr TEXT,
verb TEXT, stamp INTEGER, measured INTEGER,
PRIMARY KEY(task,machine,worker,verb,stamp))"""
LOAD = "SELECT task,snapshot FROM current"
REMOVE = "DELETE FROM current WHERE task=?"
SAVE = "INSERT OR REPLACE INTO current VALUES (?,?)"
ADD = "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?)"
RECENT = "SELECT rowid FROM events ORDER BY rowid DESC LIMIT ?"
READ = """SELECT rowid, * FROM events
WHERE task IN (SELECT task FROM events WHERE rowid IN (SELECT rowid FROM events ORDER BY rowid DESC LIMIT ?))
ORDER BY task,stamp,rowid"""


@dataclass
class Seen:
    card: dict
    poll: int
    contact: int
    progress: int
    since: int
    alert: str = ""
    awaiting: bool = False


def threshold(home):
    raw = t.local_read(home, CONFIG).strip()
    return (
        int(raw)
        if raw.isdecimal()
        and len(raw) <= len(str(MAX_THRESHOLD))
        and 0 < int(raw) <= MAX_THRESHOLD
        else DEFAULT_THRESHOLD
    )


def append(db, card, verb, stamp, measured):
    db.execute(
        ADD,
        (
            card[t.ID],
            card[MACHINE],
            card[WORKER],
            card[t.PROJECT],
            card[t.PR],
            verb,
            stamp,
            measured,
        ),
    )


def observe(db, old, card, now):
    events = card.get(TIMELINE, [])
    new_attempt = not old or (old.card[MACHINE], old.card[WORKER]) != (
        card[MACHINE],
        card[WORKER],
    )
    awaiting = False if new_attempt else old.awaiting
    consistent = not card.get(SKEWED) and all(0 < stamp <= now for _, stamp in events)
    progress = 0 if new_attempt else old.progress
    for verb, stamp in sorted(events, key=lambda event: event[1]):
        if not stamp:
            continue
        measured = consistent
        if measured and verb in (t.ASSIGNED, t.RECEIVED, t.WORKING, t.RETRY):
            awaiting = verb in (t.ASSIGNED, t.RETRY)
        if measured and verb in RUNNING:
            progress = max(progress, stamp)
        append(db, card, verb, stamp, measured)
    changed = new_attempt or old.card[t.STATE] != card[t.STATE]
    if (
        changed
        and card[t.STATE] in t.STATES
        and not any(verb == card[t.STATE] and stamp for verb, stamp in events)
    ):
        append(db, card, card[t.STATE], card[EPOCH] or now, False)
    return Seen(
        {key: card[key] for key in RETAIN},
        now,
        now,
        progress,
        now if changed else old.since,
        awaiting=awaiting,
    )


def assess(current, old, probe, missing, now, limit):
    state = current.card[t.STATE]
    online = bool(probe and probe.get(hosts.ONLINE))
    if online:
        current.contact = probe.get(hosts.CHECKED) or now
    current.poll = now
    current.alert = ""
    if state == t.DECISION:
        current.alert = CHECK
    elif state == t.BLOCKED:
        current.alert = BLOCK
    elif state in (t.WORKING, t.QUEUED):
        if not online:
            current.alert = OFFLINE
        elif missing or current.card[STALE]:
            current.alert = OLD
        elif now - max(current.progress, current.since) >= limit:
            if state == t.WORKING:
                current.alert = NO_PROGRESS
            elif current.awaiting:
                current.alert = NOT_ACCEPTED
    if (
        old
        and now - old.poll > POLL_GAP
        and not old.alert
        and current.alert in (NO_PROGRESS, NOT_ACCEPTED)
    ):
        current.since = now
        current.alert = ""


def collect(db, probes, reports, now, limit):
    db.execute(CREATE_CACHE)
    db.execute(CREATE_LOG)
    cached = {key: Seen(**json.loads(value)) for key, value in db.execute(LOAD)}
    incoming = {}
    for machine, rows in sorted(reports.items()):
        for row in rows or []:
            if row[MACHINE] != machine:
                continue
            task = row[t.ID]
            best = incoming.get(task)
            if (
                not best
                or row[EPOCH] > best[EPOCH]
                or (row[EPOCH] == best[EPOCH] and row[t.STATE] in COMPLETE)
            ):
                incoming[task] = row
    cards = []
    for task in sorted(set(incoming) | set(cached)):
        row = incoming.get(task)
        old = cached.get(task)
        delayed = (
            old
            and row
            and (
                old.card[EPOCH] > row[EPOCH]
                or (
                    old.card[EPOCH] == row[EPOCH]
                    and old.card[t.STATE] != row[t.STATE]
                    and row[t.STATE] not in COMPLETE
                )
            )
        )
        stale = (
            old and row and row[STALE] and old.card[t.STATE] in (t.WORKING, t.QUEUED)
        )
        missing = not row or delayed or stale
        if missing:
            machine = old.card[MACHINE]
            if machine not in probes or (not row and reports.get(machine) is not None):
                db.execute(REMOVE, (task,))
                continue
            current = Seen(**asdict(old))
            card = dict(current.card, title="", branch="")
        else:
            if old and not row[t.PROJECT]:
                row = dict(row, project=old.card[t.PROJECT])
            current = observe(db, old, row, now)
            card = row.copy()
        machine = card[MACHINE]
        probe = probes.get(machine)
        delay_only = (
            delayed
            and probe
            and probe.get(hosts.ONLINE)
            and now - current.card[EPOCH] <= t.MAX_AGE
            and not stale
        )
        missing = missing and not delay_only
        assess(current, old, probe, missing, now, limit)
        db.execute(SAVE, (task, json.dumps(asdict(current))))
        card.update(
            contact=t.timestamp(current.contact),
            progress=t.timestamp(current.progress),
            alert=current.alert,
        )
        if missing and card[t.STATE] not in COMPLETE:
            card[t.STATE] = t.UNKNOWN
            card[UNVERIFIED] = True
        cards.append(card)
    return dict(cards=cards, events=history(db), threshold=limit)


def history(db):
    events = []
    last = None
    attempt = 0
    shown = {row[0] for row in db.execute(RECENT, (HISTORY_LIMIT,))}
    for row_id, task, machine, worker, project, pr, verb, stamp, measured in db.execute(
        READ, (HISTORY_LIMIT,)
    ):
        if not last or task != last[t.ID]:
            attempt = 1
        elif machine != last[MACHINE] or worker != last[WORKER] or verb == t.RETRY:
            attempt += 1
        elif measured and last[MEASURED] and stamp > last[STAMP]:
            if last[t.STATE] in RUNNING | WAITING:
                last[DURATION] = stamp - last[STAMP]
        last = dict(
            id=task,
            machine=machine,
            worker=worker,
            project=project,
            pr=pr,
            state=verb,
            at=t.timestamp(stamp),
            stamp=stamp,
            attempt=attempt,
            measured=bool(measured),
            waiting=verb in WAITING,
            duration=None,
        )
        if row_id in shown:
            events.append(last)
    return sorted(events, key=lambda item: item[STAMP], reverse=True)


def capture(home, probes, reports):
    try:
        key = sha256(os.fsencode(home.resolve())).hexdigest()
        path = storage.directory(JOURNALS / key) / DB
        if path.is_symlink() or (
            path.exists() and (not path.is_file() or not storage.private(path.stat()))
        ):
            return None
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, PRIVATE)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db, db:
            return collect(db, probes, reports, int(time.time()), threshold(home))
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
        return None
