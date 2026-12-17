import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from pr_badges import URL, TIMEOUT

HOME = "FM_HOME"
HOST = "github.com"
GH = "gh"
API = ("api", "--hostname", HOST)
IDENTITY = ("user", "--jq", ".login")
ENDPOINT = "repos/{}/{}/pulls/{}"
FILES = "/files?per_page={}&page={}"
PATH_PARTS = {".", ".."}
USER = re.compile(r"[A-Za-z0-9_-]+(?:\[bot\])?")
REVISION = re.compile(r"[0-9a-f]{40}")
FORCE = "refresh"
READ = "read"
TITLE = "title"
BODY = "body"
HEAD = "head"
BASE = "base"
SHA = "sha"
COUNT = "changed_files"
ADDED = "additions"
REMOVED = "deletions"
NAME = "filename"
PATCH = "patch"
CLIPPED = "clipped"
INSERT = "+"
DELETE = "-"
SEPARATOR_SIZE = len(b", ")
CHANGES = "changes"
FETCHED = "fetched"
CACHE_DIR = Path("Library/Caches/Firstmate/pr-reader")
EXTENSION = ".json"
ENCODING = "utf-8"
FILE_MODE = 0o600
DIRECTORY_MODE = 0o700
PUBLIC_BITS = 0o077
MINUTE = 60
DAY = 24 * 60 * MINUTE
FRESH = 5 * MINUTE
RETENTION = 7 * DAY
MAX_ENTRIES = 24
MAX_BYTES = 1024 * 1024
PAGE = 30
MAX_PAGES = 5
PATCH_LIMIT = 128 * 1024
TOTAL_LIMIT = 45
NO_ACCESS = (b"HTTP 401", b"HTTP 403", b"HTTP 404", b"HTTP 410", b"HTTP 451")
INVALID = "Địa chỉ PR không hợp lệ."
LOGIN = "Chưa xác minh được tài khoản GitHub. Kiểm tra kết nối và gh auth status."
UNAVAILABLE = "Không tải được PR. Kiểm tra kết nối và quyền đọc rồi thử lại."
CHANGED = "PR vừa thay đổi. Đọc lại để xem đúng phiên bản."
NOT_SAVED = "Không lưu được cache trên máy này."
STALE = "Chưa tải được dữ liệu mới. Đang hiển thị bản lưu cũ."


def gh(*args):
    return subprocess.run(
        [GH, *API, *args], capture_output=True, check=True, timeout=TIMEOUT
    ).stdout


def account():
    login = gh(*IDENTITY).decode(ENCODING).strip()
    if not USER.fullmatch(login):
        raise ValueError(LOGIN)
    return login


def endpoint(url):
    match = URL.fullmatch(url)
    if not match or any(part in PATH_PARTS for part in match.groups()):
        raise ValueError(INVALID)
    return ENDPOINT.format(*match.groups())


def cache_key(home, login, path):
    inputs = json.dumps([str(home.resolve()), login.casefold(), path.casefold()])
    return hashlib.sha256(inputs.encode(ENCODING)).hexdigest() + EXTENSION


def private(info):
    return info.st_uid == os.getuid() and not info.st_mode & PUBLIC_BITS


def cache_file(directory, key):
    try:
        directory.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
        info = directory.lstat()
        if (
            directory.resolve() != directory
            or not stat.S_ISDIR(info.st_mode)
            or not private(info)
        ):
            return None
        return directory / key
    except OSError:
        return None


def load(file, now):
    if file is None:
        return None
    try:
        with os.fdopen(
            os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as source:
            info = os.fstat(source.fileno())
            if (
                not private(info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_size > MAX_BYTES
            ):
                return None
            data = json.loads(source.read(MAX_BYTES))
            if (
                isinstance(data, dict)
                and isinstance(data.get(FETCHED), int)
                and 0 <= now - data[FETCHED] < RETENTION
                and isinstance(data.get(HEAD), str)
                and REVISION.fullmatch(data[HEAD])
                and isinstance(data.get(CHANGES), list)
                and all(
                    isinstance(data.get(key), int) and data[key] >= 0
                    for key in (COUNT, ADDED, REMOVED)
                )
                and all(
                    isinstance(entry, dict)
                    and isinstance(entry.get(NAME), str)
                    and isinstance(entry.get(PATCH), str)
                    and isinstance(entry.get(CLIPPED), bool)
                    and all(
                        isinstance(entry.get(key), int) and entry[key] >= 0
                        for key in (ADDED, REMOVED)
                    )
                    for entry in data[CHANGES]
                )
                and isinstance(data.get(TITLE), str)
                and isinstance(data.get(BODY), str)
            ):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return None


def encode(data):
    return json.dumps(data, ensure_ascii=False).encode(ENCODING)


def store(file, data):
    if file is None:
        return False
    try:
        raw = encode(data)
        if len(raw) > MAX_BYTES:
            return False
        with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as target:
            pending = Path(target.name)
            try:
                os.fchmod(target.fileno(), FILE_MODE)
                target.write(raw)
                target.flush()
                os.replace(pending, file)
            finally:
                pending.unlink(missing_ok=True)
        entries = sorted(
            file.parent.glob("*" + EXTENSION),
            key=lambda p: p.lstat().st_mtime_ns,
            reverse=True,
        )
        for index, entry in enumerate(entries):
            if (
                index >= MAX_ENTRIES
                or entry.lstat().st_mtime < data[FETCHED] - RETENTION
            ):
                entry.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def metadata(path):
    raw = json.loads(gh(path))
    head, base = raw[HEAD][SHA], raw[BASE][SHA]
    if not REVISION.fullmatch(head) or not REVISION.fullmatch(base):
        raise ValueError(CHANGED)
    return dict(
        title=raw[TITLE],
        body=raw[BODY] or "",
        head=head,
        base=base,
        changed_files=raw[COUNT],
        additions=raw[ADDED],
        deletions=raw[REMOVED],
    )


def changes(path, count, budget, deadline):
    rows = []
    for page in range(1, MAX_PAGES + 1):
        if len(rows) >= count or time.monotonic() >= deadline:
            break
        batch = json.loads(gh(path + FILES.format(PAGE, page)))
        for item in batch:
            patch = item.get(PATCH) or ""
            row = dict(
                filename=item[NAME],
                additions=item[ADDED],
                deletions=item[REMOVED],
                patch=patch[:PATCH_LIMIT],
                clipped=bool(patch)
                and (
                    len(patch) > PATCH_LIMIT
                    or sum(line.startswith(INSERT) for line in patch.splitlines())
                    != item[ADDED]
                    or sum(line.startswith(DELETE) for line in patch.splitlines())
                    != item[REMOVED]
                ),
            )
            cost = len(encode(row)) + SEPARATOR_SIZE
            if cost > budget:
                return rows
            budget -= cost
            rows.append(row)
        if len(batch) < PAGE:
            break
    return rows


def fetch(path, login):
    deadline = time.monotonic() + TOTAL_LIMIT
    data = metadata(path)
    data.update(fetched=int(time.time()), changes=[])
    data[CHANGES] = changes(path, data[COUNT], MAX_BYTES - len(encode(data)), deadline)
    if data[CHANGES]:
        current = metadata(path)
        if any(current[key] != data[key] for key in (HEAD, BASE, COUNT)):
            raise ValueError(CHANGED)
        data.update(current)
    try:
        if account() != login:
            raise PermissionError
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise PermissionError from exc
    return data


def read(home, directory, url, action, expected):
    path = endpoint(url)
    if not home.is_absolute() or action not in (READ, FORCE):
        raise ValueError(INVALID)
    try:
        login = account()
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(error=LOGIN)
    file = cache_file(directory, cache_key(home, login, path))
    now = int(time.time())
    saved = load(file, now)
    if (
        saved
        and action == READ
        and now - saved[FETCHED] < FRESH
        and saved[HEAD].startswith(expected)
    ):
        return dict(data=saved, cached=True)
    try:
        data = fetch(path, login)
    except PermissionError:
        return dict(error=LOGIN)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        if isinstance(exc, subprocess.CalledProcessError) and any(
            code in (exc.stderr or b"") for code in NO_ACCESS
        ):
            if file:
                file.unlink(missing_ok=True)
            return dict(error=UNAVAILABLE)
        if saved:
            return dict(data=saved, cached=True, warning=STALE)
        return dict(error=CHANGED if str(exc) == CHANGED else UNAVAILABLE)
    return dict(data=data, warning="" if store(file, data) else NOT_SAVED)


if __name__ == "__main__":
    try:
        result = read(Path(os.environ[HOME]), Path.home() / CACHE_DIR, *sys.argv[1:])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result = dict(error=INVALID if str(exc) == INVALID else UNAVAILABLE)
    print(json.dumps(result))
