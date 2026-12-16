import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import hosts
import tasks

ENV_PREFIX = "FM_"
HOME = "FM_HOME"
BIN = "bin"
STATE = "state"
CONFIG = "config"
PARK = "park"
HEALTH = "health"
PARK_FLAG = "park-on-review"
LAND_FLAG = "auto-land"
HEALTH_FLAG = "pr-health-monitor"
HEALTH_FILE = "state/pr-health.json"
HEALTH_SCHEMA = "fm-pr-health.v1"
LAST_CHECK = "state/.last-check"
PARK_RECORD = ".review-park"
LAND_RECORD = ".review-park-land"
CLOSED = ".review-park-closed-"
POLL = ".check.sh"
INBOX = ("fm-inbox.sh", "ready")
OWNED = ("fm-contributions.sh", "owned")
LIST = ("fm-park.sh", "list")
BASH = ("/bin/bash", "-c")
REGISTERED = '. bin/fm-pr-lib.sh && . bin/fm-check-lib.sh && fm_custom_check_registered "$FM_HOME/state" pr-health'
WAIT = 14
READ_LIMIT = 4 * 1024 * 1024
READERS = 2
FLAG_BYTES = 128
MISSING_FLAG = b"file is not a non-symlink regular file:"
PR_LINK = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([1-9]\d*)")
MR_LINK = re.compile(
    r"https://gitlab\.com/([\w.-]+(?:/[\w.-]+)+)/-/merge_requests/([1-9]\d*)"
)
SHA = re.compile(r"[0-9a-f]{7,64}")
SHORT = 10
EPOCH_DIGITS = 11
ISO_LENGTH = 24
TAB = "\t"
PR_PREFIX = "PR "
HEAD_PREFIX = "head "
TIME_PREFIX = "parked "
PENDING_PREFIX = "parking;"
ERROR_PREFIX = "relaunch failed;"
PENDING = "pending"
FAILED = "resume_error"
PARKED_AT = "parked_at"
HEAD = "head"
PR = "pr"
FINAL = "final"
PRS = "prs"
SCHEMA = "schema"
NOTIFICATIONS = "notifications"
SWEPT = "swept_at"
OWNER_ERROR = "ownership_error"
URL = "url"
TASKS = "tasks"
CONSUMER = "wake_consumer"
BEAT = "beacon_age_seconds"
UNKNOWN = "unknown"
WATCH = "watch"
HISTORY = "history"
CHECK = "check"
BAD = "bad"
ALL_FAILURES = "pr-health-any-failure"
FLAGS = {
    ALL_FAILURES: "Mọi lỗi CI",
    "pr-health-approved-green": "Duyệt + CI xanh",
    "pr-health-final": "Đóng / merge",
    "pr-health-stale-review": "Review cũ",
}
LABEL_GATE = "pr-health-label-gated"
SIGNALS = {
    "author_action": "Cần tác giả",
    "conflicts": "Xung đột",
    "checks": "CI lỗi",
    "suspect": "Chờ xác nhận lỗi",
    "maintainer_gated": "CI chờ quyền",
    "needs_approval": "Chờ duyệt",
    "stale_review": "Review cũ",
    "approved_green": "Đã duyệt + CI xanh",
}
NAME = "name"
GROUP = "group"
COMMA = ", "
PER_SIGNAL = 3
JOIN = "  ·  "
EMPTY = "—"
MISSING = "Không đọc được dữ liệu. Kiểm tra kết nối và thư mục Firstmate."
NO_CACHE = (
    "Chưa có dữ liệu PR Health hợp lệ. Danh sách có thể thiếu trạng thái kết thúc."
)
NO_OWNER = "Chưa đối chiếu được danh sách PR sở hữu. Chỉ hiện bản ghi lưu trước đó."


def command(home, machine, *args):
    remote = machine != hosts.PRIMARY
    argv = (
        [home / BIN / hosts.REMOTE, machine, *args]
        if remote
        else [home / BIN / args[0], *args[1:]]
    )
    try:
        return subprocess.run(
            argv,
            cwd=home,
            env={
                **{
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith(ENV_PREFIX)
                },
                HOME: str(home),
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=WAIT,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def decode(data):
    try:
        if data and len(data) <= READ_LIMIT:
            return json.loads(data)
    except (ValueError, RecursionError):
        return None
    return None


def output(process):
    if process is not None and process.returncode == 0:
        return process.stdout
    return None


def flag(home, machine, name):
    path = Path(CONFIG) / name
    if machine == hosts.PRIMARY:
        return (home / path).exists()
    result = command(home, machine, tasks.READ, tasks.GET, str(path), str(FLAG_BYTES))
    if result is not None:
        if result.returncode == 0:
            return True
        if MISSING_FLAG in result.stderr and str(path).encode() in result.stderr:
            return False
    return None


def read_health(home, machine):
    if machine != hosts.PRIMARY:
        return decode(
            output(
                command(
                    home, machine, tasks.READ, tasks.GET, HEALTH_FILE, str(READ_LIMIT)
                )
            )
        )
    path = home / HEALTH_FILE
    if path.is_file() and path.resolve() == path:
        with path.open("rb") as data:
            return decode(data.read(READ_LIMIT + 1))
    return None


def stamp(path):
    return int(path.stat().st_mtime) if path.is_file() else None


def fields(path):
    return dict(
        line.split(tasks.ASSIGN, 1)
        for line in tasks.local_read(path.parent, path.name).splitlines()
        if tasks.ASSIGN in line
    )


def entry(task, url, label, group, note="", details=()):
    match = PR_LINK.fullmatch(url) or MR_LINK.fullmatch(url)
    name = f"{match[1]} #{match[2]}" if match else "Thiếu liên kết hợp lệ"
    return dict(
        task=task,
        url=url if match else "",
        name=name,
        label=label,
        group=group,
        note=note,
        details=details,
    )


def local_parks(home, enabled, land):
    state = home / STATE
    if not state.is_dir() or state.is_symlink():
        raise ValueError(MISSING)
    rows = []
    for meta in sorted(state.glob("*" + tasks.META)):
        task = meta.stem
        if not tasks.HANDLE.fullmatch(task):
            continue
        info = fields(meta)
        record = state / (task + PARK_RECORD)
        url = info.get(PR, "")
        if (state / (task + LAND_RECORD)).is_file():
            rows.append(entry(task, url, "Chờ dọn sau merge", CHECK))
        elif record.is_file():
            saved = fields(record)
            label, group = "Đã park", WATCH
            if (state / (CLOSED + task)).exists():
                label, group = "Đã đóng", HISTORY
            elif saved.get(FAILED):
                label, group = "Mở lại lỗi", BAD
            elif saved.get(PENDING):
                label, group = "Đang dừng", CHECK
            head = saved.get(HEAD, "")
            when = saved.get(PARKED_AT, "")
            if not SHA.fullmatch(head) or not when.isdecimal() or not saved.get(PR):
                label, group = "Bản ghi lỗi", BAD
            at = (
                tasks.timestamp(int(when))
                if when.isdecimal() and len(when) <= EPOCH_DIGITS
                else ""
            )
            note = JOIN.join(
                filter(None, [head[:SHORT] if SHA.fullmatch(head) else "", at])
            )
            rows.append(entry(task, saved.get(PR, url), label, group, note))
        elif (
            info.get(tasks.KIND) != tasks.MATE
            and url
            and (state / (task + POLL)).is_file()
        ):
            label = "Chờ xét park" if enabled else "Chỉ theo dõi merge"
            if (state / (CLOSED + task)).exists():
                rows.append(entry(task, url, "Đã đóng", HISTORY))
            else:
                rows.append(
                    entry(task, url, label, CHECK, "Tự dọn sau merge" if land else "")
                )
    return rows


def remote_parks(raw):
    if raw is None:
        raise ValueError(MISSING)
    rows = []
    for line in raw.decode().splitlines():
        task, url, head, when, *extra = line.split(TAB)
        if not tasks.HANDLE.fullmatch(task):
            continue
        label, group = "Đã park", WATCH
        if any(item.startswith(ERROR_PREFIX) for item in extra):
            label, group = "Mở lại lỗi", BAD
        elif any(item.startswith(PENDING_PREFIX) for item in extra):
            label, group = "Đang dừng", CHECK
        sha = head.removeprefix(HEAD_PREFIX)
        date = when.removeprefix(TIME_PREFIX)
        detail = JOIN.join(
            filter(
                None,
                [
                    sha if SHA.fullmatch(sha) else "",
                    date
                    if tasks.ISO_DATE.match(date) and len(date) <= ISO_LENGTH
                    else "",
                ],
            )
        )
        rows.append(entry(task, url.removeprefix(PR_PREFIX), label, group, detail))
    return rows


def history(saved):
    for key, label in SIGNALS.items():
        items = saved.get(key, [])
        if not isinstance(items, list):
            continue
        for value in reversed(items[-PER_SIGNAL:]):
            item = value if isinstance(value, dict) else {HEAD: value}
            sha = item.get(HEAD)
            if isinstance(sha, str) and SHA.fullmatch(sha):
                yield JOIN.join(
                    filter(None, [label, sha[:SHORT], tasks.label(item.get(NAME))])
                )


def health_rows(cache, owned, warnings):
    valid = (
        isinstance(cache, dict)
        and cache.get(SCHEMA) == HEALTH_SCHEMA
        and isinstance(cache.get(PRS), dict)
    )
    if not valid:
        cache = {}
        warnings.append(NO_CACHE)
    records = cache.get(PRS, {})
    cursor = cache.get(NOTIFICATIONS) or {}
    pending = cursor.get(PENDING, [])
    if cache.get(OWNER_ERROR):
        warnings.append("Lượt quét trước không xác minh được quyền sở hữu PR.")
    verified = isinstance(owned, list)
    if not verified:
        warnings.append(NO_OWNER)
        owned = [{URL: url, TASKS: []} for url in records]
    rows = []
    for item in owned:
        url = item[URL]
        if not isinstance(url, str) or not PR_LINK.fullmatch(url):
            continue
        saved = records.get(url, {})
        task = COMMA.join(t for t in item[TASKS] if tasks.HANDLE.fullmatch(t)) or EMPTY
        if saved.get(FINAL) or item.get(FINAL):
            label, group = "Đã kết thúc", HISTORY
        elif not verified:
            label, group = "Chưa xác minh", BAD
        elif not valid:
            label, group = "Chưa có dữ liệu", CHECK
        elif url in pending:
            label, group = "Chờ kiểm tra lại", CHECK
        elif url not in records:
            label, group = "Chờ đọc lần đầu", CHECK
        else:
            label, group = "Trong danh sách", WATCH
        signals = [label for key, label in SIGNALS.items() if saved.get(key)]
        rows.append(
            entry(task, url, label, group, JOIN.join(signals), list(history(saved)))
        )
    return rows, cursor.get(SWEPT)


def collect(home, machine, mode):
    if machine != hosts.PRIMARY and machine not in hosts.discover(home):
        raise ValueError(MISSING)
    local = machine == hosts.PRIMARY
    warnings = []
    flags = []
    registered = sweep = updated = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=READERS) as pool:
        watcher = pool.submit(command, home, machine, *INBOX)
        if mode == PARK:
            enabled = flag(home, machine, PARK_FLAG)
            if local:
                land = flag(home, machine, LAND_FLAG)
                flags.append("Dọn sau merge " + ("bật" if land else "tắt"))
                rows = local_parks(home, enabled, land)
                updated = stamp(home / LAST_CHECK)
            else:
                rows = remote_parks(output(command(home, machine, *LIST)))
                flags.append("VM chỉ trả danh sách đã park và đang dừng")
        elif mode == HEALTH:
            enabled = flag(home, machine, HEALTH_FLAG)
            owned = pool.submit(command, home, machine, *OWNED)
            cache = read_health(home, machine)
            rows, sweep = health_rows(cache, decode(output(owned.result())), warnings)
            if local:
                updated = stamp(home / HEALTH_FILE)
                registered = (
                    output(command(home, machine, *BASH, REGISTERED)) is not None
                )
                flags = [
                    name for key, name in FLAGS.items() if flag(home, machine, key)
                ]
                if flag(home, machine, ALL_FAILURES) and flag(
                    home, machine, LABEL_GATE
                ):
                    flags.append("Lọc theo nhãn")
            else:
                flags.append("Tùy chọn chi tiết xem tại máy đích")
        else:
            raise ValueError(MISSING)
        info = decode(output(watcher.result())) or {}
    consumer = info.get(CONSUMER, {})
    rows.sort(key=lambda r: (r[GROUP] == HISTORY, r[GROUP] == WATCH, r[NAME]))
    return dict(
        enabled=enabled,
        registered=registered,
        watcher=consumer.get(STATE, UNKNOWN),
        beat=consumer.get(BEAT),
        updated=updated,
        sweep=sweep,
        flags=flags,
        warnings=warnings,
        rows=rows,
    )


if __name__ == "__main__":
    try:
        _, machine, mode = sys.argv
        print(json.dumps(collect(Path(os.environ[HOME]).resolve(), machine, mode)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("null")
