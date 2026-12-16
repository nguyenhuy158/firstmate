import json
import os
import re
import sqlite3
import subprocess
import sys
import stat
import tempfile
from contextlib import closing
from hashlib import sha256
from pathlib import Path

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import hosts
import maintenance
import storage
import tasks

ENV_PREFIX = "FM_"
HOME = "FM_HOME"
EXPECTED_HOST = "FM_SEND_EXPECTED_REMOTE_HOST"
EXPECTED_GENERATION = "FM_SEND_EXPECTED_SPAWN_GEN"
SINGLE_ATTEMPT = "FM_SEND_SINGLE_ATTEMPT"
SINGLE_ATTEMPT_PROBE = "--supports-single-attempt"
SINGLE_ATTEMPT_CAPABILITY = b"fire-and-forget-single-attempt-v1\n"
UNSUPPORTED = "Không xác nhận được chế độ gửi một lần. Kiểm tra phiên bản fm-send.sh."
ENABLED = "1"
HOST = "remote_host"
ROOT = "remote_root"
ENDPOINT = "endpoint_task_id"
GENERATION = "spawn_gen"
BIN = "bin"
SEND = "fm-send.sh"
DELIVERY = "--fire-and-forget"
ID = re.compile(r"[a-f0-9]{16}")
ADDRESS = re.compile(
    r"\(host:\s*([A-Za-z0-9._-]+);\s*root:\s*([^;]+);\s*home:\s*([^;]+);"
)
MAX_BYTES = 16 * 1024
PROBE_TIMEOUT = 16
SEND_TIMEOUT = 75
NUL = "\x00"
PREFIX = "New task from Firstmate Desktop. Follow your normal task workflow and record progress in your status file.\n"
BLOCKED, UNCERTAIN, SENT = "blocked", "uncertain", "sent"
QUEUED = "Đã ghi vào hộp thư của worker. Chưa xác nhận bắt đầu chạy."
UNKNOWN = "Chưa xác nhận được việc gửi. Kiểm tra biên nhận trước khi thử lại."
INVALID = "Kiểm tra thư mục Firstmate, mã gửi và nội dung công việc."
NO_ROUTE = "Không xác nhận được đường dẫn đến worker đã đăng ký."
DB = "desktop-dispatch.sqlite3"
HELD = "held"
RESUME = "--resume"
WAITING = "Đã giữ trong hàng chờ. Gửi lại từ biên nhận sau khi bảo trì."
SECURE_DELETE = "PRAGMA secure_delete=ON"
STATE = "state"
CREATE_QUEUE = """CREATE TABLE IF NOT EXISTS held_jobs
(id TEXT PRIMARY KEY, machine TEXT NOT NULL, address TEXT NOT NULL, body TEXT NOT NULL)"""
SAVE_QUEUE = "INSERT INTO held_jobs VALUES (?,?,?,?)"
GET_QUEUE = "SELECT machine,address,body FROM held_jobs WHERE id=?"
LIST_QUEUE = "SELECT id,machine FROM held_jobs ORDER BY rowid"
REMOVE_QUEUE = "DELETE FROM held_jobs WHERE id=?"
USED = "SELECT 1 FROM receipts WHERE id=?"
TABLES = "SELECT name FROM sqlite_schema"
QUEUE_TABLE = "held_jobs"
RECEIPTS = "--receipts"
CHECK_RECEIPT = "--check-receipt"
EXPECT_ROUTE = "--expect-route"
REMOTE_RECEIPT = "fm-remote-secondmate-receipt.sh"
MAILBOX, ACKNOWLEDGED, NOT_FOUND, UNAVAILABLE = (
    "mailbox", "acknowledged", "unknown", "unavailable"
)
REMOTE_STATES = {MAILBOX, ACKNOWLEDGED, NOT_FOUND}
FIND_RECEIPT_ROUTE = """SELECT dispatch_history.machine, receipts.route, dispatch_history.generation
FROM receipts JOIN dispatch_history ON dispatch_history.delivery=receipts.delivery
WHERE receipts.id=? AND receipts.id=receipts.delivery"""
READ_ONLY = "?mode=ro"
HISTORY_LIMIT = 25
CREATE_HISTORY = """CREATE TABLE IF NOT EXISTS dispatch_history
(delivery TEXT PRIMARY KEY, machine TEXT NOT NULL, content TEXT NOT NULL, generation TEXT NOT NULL)"""
SAVE_HISTORY = "INSERT OR IGNORE INTO dispatch_history VALUES (?,?,?,?)"
CREATE = "CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, delivery TEXT, digest TEXT, route TEXT, state TEXT)"
BEGIN = "BEGIN IMMEDIATE"
LOOKUP = """SELECT delivery,digest,route,state FROM receipts
WHERE id=? OR (digest=? AND state=?) ORDER BY id=? DESC LIMIT 1"""
RESERVE = "INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)"
CONFIRM = "UPDATE receipts SET state=? WHERE delivery=?"
PENDING_DESTINATION = """SELECT receipts.delivery FROM receipts
LEFT JOIN dispatch_history ON dispatch_history.delivery=receipts.delivery
WHERE receipts.id=receipts.delivery AND receipts.state=?
AND (dispatch_history.delivery IS NULL OR (dispatch_history.content=? AND (
    receipts.route<>? OR dispatch_history.machine<>?
    OR dispatch_history.generation='' OR dispatch_history.generation<>?
))) LIMIT 1"""
HISTORY_SELECTION = """
WHERE receipts.id=receipts.delivery
AND (receipts.state=:pending OR receipts.id IN (
    SELECT id FROM receipts WHERE id=delivery AND state<>:pending ORDER BY rowid DESC LIMIT :limit
)) ORDER BY receipts.rowid DESC"""
LIST_HISTORY = """SELECT receipts.id, COALESCE(dispatch_history.machine,''), receipts.state
FROM receipts LEFT JOIN dispatch_history ON dispatch_history.delivery=receipts.id""" + HISTORY_SELECTION
LEGACY_HISTORY = "SELECT id, '', state FROM receipts" + HISTORY_SELECTION


def result(state, message):
    return {"state": state, "message": message}


def route(home, machine):
    if machine not in hosts.discover(home):
        return None
    entries = [
        ADDRESS.search(line)
        for line in (home / hosts.REGISTRY)
        .read_text(encoding=hosts.ENCODING)
        .splitlines()
        if line.startswith(f"- {machine} - ")
    ]
    if len(entries) != 1 or not entries[0]:
        return None
    host, root, remote_home = entries[0].groups()
    meta = tasks.meta_for(home, machine)
    expected = {
        tasks.KIND: tasks.MATE,
        HOST: host,
        ROOT: root,
        tasks.HOME: remote_home,
        ENDPOINT: machine,
    }
    if any(meta.get(key) != value for key, value in expected.items()):
        return None
    return host, root, remote_home, meta.get(GENERATION, "")


def fingerprint(*parts):
    return sha256(NUL.join(parts).encode()).hexdigest()


def deliver(db, home, machine, request_id, body, address, env):
    digest = fingerprint(machine, body)
    content = fingerprint(body)
    destination = fingerprint(*address[:3])
    with db:
        db.execute(CREATE)
        db.execute(CREATE_HISTORY)
        db.execute(BEGIN)
        row = db.execute(LOOKUP, (request_id, digest, UNCERTAIN, request_id)).fetchone()
        delivery = request_id
        if row:
            delivery, saved, previous, state = row
            if saved != digest or previous != destination or not ID.fullmatch(delivery):
                return result(
                    BLOCKED, "Mã gửi đã dùng cho công việc hoặc địa chỉ khác."
                )
            if state == SENT:
                return result(SENT, QUEUED)
        pending = db.execute(
            PENDING_DESTINATION, (UNCERTAIN, content, destination, machine, address[-1])
        ).fetchone()
        if pending:
            return result(
                BLOCKED,
                f"Không xác nhận được đích gửi ban đầu. Kiểm tra biên nhận {pending[0]} trước khi gửi.",
            )
        transport = home / BIN / SEND
        try:
            capability = subprocess.run(
                [transport, SINGLE_ATTEMPT_PROBE],
                cwd=home,
                env=env,
                timeout=PROBE_TIMEOUT,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return result(BLOCKED, UNSUPPORTED)
        if capability != SINGLE_ATTEMPT_CAPABILITY:
            return result(BLOCKED, UNSUPPORTED)
        db.execute(RESERVE, (request_id, delivery, digest, destination, UNCERTAIN))
        db.execute(SAVE_HISTORY, (delivery, machine, content, address[-1]))
    try:
        subprocess.run(
            [transport, machine, DELIVERY, delivery, PREFIX + body],
            cwd=home,
            env=env,
            timeout=SEND_TIMEOUT,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with db:
            db.execute(CONFIRM, (SENT, delivery))
    except (OSError, subprocess.SubprocessError, sqlite3.Error):
        return result(UNCERTAIN, UNKNOWN)
    return result(SENT, QUEUED)


def receipt_database(home, create=False):
    folder = storage.directory(storage.RECEIPTS / fingerprint(str(home)))
    target = folder / DB
    try:
        info = target.lstat()
    except FileNotFoundError:
        legacy = home / tasks.STATE_DIR / DB
        try:
            original = legacy.lstat()
        except FileNotFoundError:
            original = None
        if original is None and not create:
            return target
        with tempfile.NamedTemporaryFile(dir=folder) as pending:
            if original is not None:
                if not stat.S_ISREG(original.st_mode) or legacy.resolve() != legacy:
                    raise PermissionError(INVALID)
                with closing(sqlite3.connect(legacy.as_uri() + READ_ONLY, uri=True)) as source:
                    with closing(sqlite3.connect(pending.name)) as destination:
                        source.backup(destination)
            try:
                os.link(pending.name, target)
            except FileExistsError:
                pass
        info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or not storage.private(info):
        raise PermissionError(INVALID)
    return target


def home_environment(home):
    return {
        **{key: value for key, value in os.environ.items() if not key.startswith(ENV_PREFIX)},
        HOME: str(home),
    }


def dispatch(machine, request_id, raw, resume=False):
    home = Path(os.environ.get(HOME, ""))
    if not home.is_absolute() or not ID.fullmatch(request_id) or len(raw) > MAX_BYTES:
        return result(BLOCKED, INVALID)
    body = raw.decode(hosts.ENCODING).strip()
    if (not body and not resume) or NUL in body:
        return result(BLOCKED, INVALID)
    home = home.resolve()
    address = route(home, machine)
    if not address:
        return result(BLOCKED, NO_ROUTE)
    with maintenance.admission(home, machine) as allowed:
        with closing(sqlite3.connect(receipt_database(home, create=True))) as db:
            db.execute(SECURE_DELETE)
            db.execute(CREATE_QUEUE)
            saved = db.execute(GET_QUEUE, (request_id,)).fetchone()
            destination = fingerprint(*address)
            if resume:
                if not saved or saved[:2] != (machine, destination):
                    return result(BLOCKED, NO_ROUTE)
                body = saved[-1]
            elif saved:
                return result(BLOCKED, INVALID)
            if not allowed:
                if not saved:
                    with db:
                        db.execute(CREATE)
                        if db.execute(USED, (request_id,)).fetchone():
                            return result(BLOCKED, INVALID)
                        db.execute(SAVE_QUEUE, (request_id, machine, destination, body))
                return result(HELD, WAITING)
            outcome = send_ready(db, home, machine, request_id, body, address)
            if saved and outcome[STATE] == SENT:
                with db:
                    db.execute(REMOVE_QUEUE, (request_id,))
            return outcome


def send_ready(db, home, machine, request_id, body, address):
    env = home_environment(home)

    def probe(*args):
        return subprocess.run(
            args,
            cwd=home,
            env=env,
            timeout=PROBE_TIMEOUT,
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        ).stdout.strip()

    live = hosts.inspect_host(machine, probe, home / BIN)
    if not live[hosts.ONLINE]:
        return result(BLOCKED, live[hosts.ERROR])
    if not live[hosts.VERDICT][hosts.ADMIT]:
        return result(BLOCKED, "Worker chưa đủ tài nguyên để nhận thêm việc.")
    if route(home, machine) != address:
        return result(BLOCKED, NO_ROUTE)
    env[EXPECTED_HOST], env[EXPECTED_GENERATION] = address[0], address[-1]
    env[SINGLE_ATTEMPT] = ENABLED
    return deliver(db, home, machine, request_id, body, address, env)


def receipts(home=None):
    home = home or Path(os.environ.get(HOME, ""))
    if not home.is_absolute():
        return {"receipts": [], "error": INVALID}
    try:
        db_path = receipt_database(home.resolve())
    except (OSError, sqlite3.Error):
        return {"receipts": [], "error": INVALID}
    if not db_path.is_file():
        return {"receipts": [], "error": ""}
    try:
        with closing(sqlite3.connect(db_path.as_uri() + READ_ONLY, uri=True)) as db:
            tables = {name for (name,) in db.execute(TABLES)}
            records = []
            if QUEUE_TABLE in tables:
                records.extend((key, machine, HELD) for key, machine in db.execute(LIST_QUEUE))
            if "receipts" in tables:
                query = LIST_HISTORY if "dispatch_history" in tables else LEGACY_HISTORY
                records.extend(db.execute(query, {"pending": UNCERTAIN, "limit": HISTORY_LIMIT}))
    except (OSError, sqlite3.Error):
        return {"receipts": [], "error": "Không đọc được biên nhận gửi."}
    return {
        "receipts": [
            {"id": key, "machine": machine, "state": state}
            for key, machine, state in records
        ],
        "error": "",
    }


def check_receipt(delivery):
    home = Path(os.environ.get(HOME, ""))
    if not home.is_absolute() or not ID.fullmatch(delivery):
        return UNAVAILABLE
    home = home.resolve()
    database = home / tasks.STATE_DIR / DB
    if database.resolve() != database or not database.is_file():
        return UNAVAILABLE
    try:
        with closing(sqlite3.connect(database.as_uri() + READ_ONLY, uri=True)) as db:
            saved = db.execute(FIND_RECEIPT_ROUTE, (delivery,)).fetchone()
        if not saved:
            return UNAVAILABLE
        machine, destination, generation = saved
        address = route(home, machine)
        if not address or fingerprint(*address[:3]) != destination or address[-1] != generation:
            return UNAVAILABLE
        response = subprocess.run(
            [
                home / BIN / hosts.REMOTE, EXPECT_ROUTE, *address[:3],
                machine, REMOTE_RECEIPT, machine, delivery,
            ],
            cwd=home,
            env=home_environment(home),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=PROBE_TIMEOUT,
            text=True,
        ).stdout.strip()
        if response in REMOTE_STATES and route(home, machine) == address:
            return response
    except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error):
        pass
    return UNAVAILABLE


def main(args, stream):
    try:
        if args == [RECEIPTS]:
            return receipts()
        if len(args) == 3 and args[0] == RESUME:
            return dispatch(args[1], args[2], b"", resume=True)
        if len(args) == 2 and args[0] == CHECK_RECEIPT:
            return {"state": check_receipt(args[1])}
        machine, request_id = args
        return dispatch(machine, request_id, stream.read(MAX_BYTES + 1))
    except (OSError, ValueError, sqlite3.Error):
        return result(BLOCKED, INVALID)


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:], sys.stdin.buffer)))
