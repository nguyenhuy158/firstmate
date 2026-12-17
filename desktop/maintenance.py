from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import hosts
import tasks

HOME = "FM_HOME"
PREFIX = "desktop-maintenance-"
LOCK = ".lock"
PAUSED = ".paused"
PAUSE = "pause"
RESUME = "resume"
LABEL = "label"
MODE = 0o600
DATABASE = "desktop-work.sqlite3"
READ_ONLY = "?mode=ro"
WAIT = 1
TRANSIT = """SELECT id FROM jobs WHERE machine=?
AND state IN ('sending','uncertain','sent','received','working') ORDER BY id"""
FAILED = (
    "Không kiểm tra được trạng thái bảo trì. Kiểm tra quyền truy cập thư mục state."
)
CHECK = "Healthcheck chưa đạt. Giữ chế độ bảo trì cho tới khi máy sẵn sàng."
CONFIRMED = "Đã bật bảo trì. Việc đang chạy sẽ tiếp tục."
RESTORED = "Healthcheck đạt. Máy có thể nhận việc mới khi còn slot."


def location(home, machine, suffix):
    state = home / tasks.STATE_DIR
    if (
        not home.is_absolute()
        or not hosts.IDENTIFIER.fullmatch(machine)
        or state.is_symlink()
    ):
        raise ValueError(FAILED)
    return state / (PREFIX + machine + suffix)


@contextmanager
def locked(home, machine):
    path = location(home, machine, LOCK)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, MODE)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def since(home, machine):
    if machine == hosts.PRIMARY:
        return None
    path = location(home, machine, PAUSED)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if path.is_symlink() or not path.is_file():
        raise ValueError(FAILED)
    return int(info.st_mtime)


@contextmanager
def admission(home, machine):
    if machine == hosts.PRIMARY:
        yield True
        return
    with locked(home, machine):
        yield since(home, machine) is None


def healthy(home, machine):
    import healthcheck

    return healthcheck.check(home, machine)[LABEL] == healthcheck.READY


def change(home, machine, action):
    if machine not in hosts.discover(home) or action not in (PAUSE, RESUME):
        return dict(ok=False, message=FAILED)
    with locked(home, machine):
        path = location(home, machine, PAUSED)
        enabled = since(home, machine) is not None
        if action == PAUSE:
            if not enabled:
                os.close(
                    os.open(
                        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, MODE
                    )
                )
            return dict(ok=True, message=CONFIRMED)
        if not enabled or not healthy(home, machine):
            return dict(ok=False, message=CHECK)
        path.unlink()
        return dict(ok=True, message=RESTORED)


def worker_jobs(home, machine):
    from dispatch import ID

    path = home / tasks.STATE_DIR / DATABASE
    if path.is_symlink():
        raise ValueError(FAILED)
    if not path.exists():
        return []
    with closing(
        sqlite3.connect(path.as_uri() + READ_ONLY, uri=True, timeout=WAIT)
    ) as db:
        return [
            name if isinstance(name, str) and ID.fullmatch(name) else tasks.UNKNOWN
            for (name,) in db.execute(TRANSIT, (machine,))
        ]


def in_flight(home, machine):
    import dispatch

    jobs = worker_jobs(home, machine)
    history = dispatch.receipts(home)
    if history["error"]:
        raise ValueError(FAILED)
    for item in history["receipts"]:
        if item["machine"] in (machine, "") and item[dispatch.STATE] == dispatch.UNCERTAIN:
            jobs.append(item["id"] if dispatch.ID.fullmatch(item["id"]) else tasks.UNKNOWN)
    return jobs


def collect(home, machine):
    try:
        started = since(home, machine)
        if started is None:
            return dict(maintenance=False)
        jobs = in_flight(home, machine)
        return dict(maintenance=True, since=started, in_flight=jobs)
    except (ValueError, OSError, sqlite3.Error):
        return dict(maintenance=True, maintenance_error=True)


if __name__ == "__main__":
    try:
        result = change(Path(os.environ[HOME]).resolve(), *sys.argv[1:])
    except Exception:
        result = dict(ok=False, message=FAILED)
    print(json.dumps(result))
