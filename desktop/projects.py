import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import date
from tempfile import NamedTemporaryFile, TemporaryDirectory

HOME = "FM_HOME"
DATA = "data"
REGISTRY = "projects.md"
ROUTES = "secondmates.md"
PROJECTS = "projects"
OVERRIDE = "FM_DATA_OVERRIDE"
MODE_TOOL = "bin/fm-project-mode.sh"
DETECT = "bin/fm-forge-detect.sh"
LOCAL = "local-only"
DIRECT = "direct-PR"
GATED = "no-mistakes"
CONDITIONAL = "no-mistakes-prod-only"
MODES = (LOCAL, DIRECT, GATED, CONDITIONAL)
GATES = (GATED, CONDITIONAL)
INIT = ("no-mistakes", "init")
DOCTOR = ("no-mistakes", "doctor")
RAW = "--raw"
GERRIT = "forge=gerrit"
GIT = "git"
ORIGIN = ("git", "config", "--get", "remote.origin.url")
TOP = ("git", "rev-parse", "--show-toplevel")
BRANCH = ("git", "branch", "--show-current")
NEW = ("git", "init", "-q", "-b", "main")
CLONE = ("gh", "repo", "clone")
GITHUB = re.compile(
    r"(?:(?:https://github\.com/|git@github\.com:))?([a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)"
)
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*")
LINE = re.compile(r"^- (\S+)(?: \[([^\]]*)\])? - (.*?) \(added (\d{4}-\d{2}-\d{2})\)$")
OPTION = re.compile(r"\+yolo$|(?:branch|forge|pr)=")
POLICY = re.compile(
    r"^- (\S+) - .*?scope:\s*([^;]*);\s*projects:\s*([^;]*);", re.MULTILINE
)
LIMIT = 1024 * 1024
TIMEOUT = 15
NETWORK = 180
NEWLINE = "\n"
LIST = "list"
CREATE = "create"
UPDATE = "update"
LOCAL_REPO = "local"
IMPORT = "existing"
REMOTE = "github"
STALE = "Dữ liệu đã thay đổi. Bấm Hủy rồi mở lại trước khi thử tiếp."
DUPLICATE = "Tên dự án hoặc thư mục đã tồn tại. Bấm Hủy rồi mở lại để xem danh sách mới."
INVALID = "Tên chỉ gồm chữ Latin, số, dấu chấm, gạch ngang hoặc gạch dưới."
MISSING = "Không có checkout Git hợp lệ tại thư mục dự án."
BROKEN = "Không thể đọc an toàn danh sách dự án. Kiểm tra đường dẫn và quyền."
BAD_MODE = "Chế độ không tương thích với tùy chọn đã đăng ký."
NO_ORIGIN = "Chế độ này cần repo có origin."
FAILED = "Không thể lưu. Kiểm tra Git, quyền truy cập và đọc lại danh sách."
SETUP = "Chưa hoàn tất no-mistakes init và doctor. Kiểm tra công cụ trước khi thử lại."
CLONE_ERROR = "Clone thất bại. Kiểm tra repo GitHub, mạng và quyền của gh."
NO_OWNER = (
    "Dự án đã được giao cho máy khác. Kiểm tra phạm vi quản lý trước khi đăng ký."
)
SPECIAL = "Repo có dấu hiệu dùng Gerrit. Cần xác nhận forge trong Firstmate trước khi đăng ký."
RETRY = "Đã tạo thư mục nhưng chưa xác minh được đăng ký. Bấm Hủy rồi mở lại trước khi thử tiếp."


class Problem(Exception):
    pass


def read(path):
    if path.is_symlink():
        raise Problem(BROKEN)
    if not path.exists():
        return b""
    if not path.is_file() or path.stat().st_size > LIMIT:
        raise Problem(BROKEN)
    return path.read_bytes()


def command(cwd, args, timeout=TIMEOUT, extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FM_", "GIT_"))}
    env.update(extra or {})
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            timeout=timeout,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if not result.returncode:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return None


def repo_path(home, name):
    if not NAME.fullmatch(name):
        raise Problem(INVALID)
    folder = home / PROJECTS
    path = folder / name
    if folder.is_symlink() or path.is_symlink():
        raise Problem(BROKEN)
    return path


def origin_label(origin):
    if not origin:
        return ""
    match = GITHUB.fullmatch(origin.rstrip("/"))
    return match[1].removesuffix(".git") if match else "Đã cấu hình origin"


def checkout(path):
    return path.is_dir() and not path.is_symlink() and command(path, TOP) == str(path)


def records(raw):
    for n, line in enumerate(raw.decode().splitlines()):
        match = LINE.fullmatch(line)
        if match:
            name, options, desc, added = match.groups()
            tokens = options.split() if options and options.strip() else [GATED]
            position = next(
                (i for i, token in enumerate(tokens) if not OPTION.match(token)), None
            )
            if position is None:
                mode, flags = GATED, tokens
            else:
                mode = tokens[position]
                flags = tokens[:position] + tokens[position + 1 :]
            yield (
                n,
                dict(
                    name=name, mode=mode, flags=" ".join(flags), desc=desc, added=added
                ),
            )


def load(home):
    data = home / DATA
    if (
        not home.is_absolute()
        or home.resolve() != home
        or data.is_symlink()
        or (home / PROJECTS).is_symlink()
    ):
        raise Problem(BROKEN)
    raw = read(data / REGISTRY)
    routes = read(data / ROUTES)
    rev = sha256(raw + b"\0" + routes).hexdigest()
    return raw, routes.decode(), rev


def catalog(home):
    raw, routes, revision = load(home)
    rows = []
    used = set()
    for _, item in records(raw):
        name = item["name"]
        used.add(name.casefold())
        try:
            path = repo_path(home, name)
            valid = checkout(path)
        except Problem:
            valid = False
        item.update(
            valid=valid,
            branch=(command(path, BRANCH) or "") if valid else "",
            repo=origin_label(command(path, ORIGIN)) if valid else "",
        )
        rows.append(item)
    folder = home / PROJECTS
    available = (
        sorted(
            p.name
            for p in folder.iterdir()
            if NAME.fullmatch(p.name) and p.name.casefold() not in used and checkout(p)
        )
        if folder.is_dir()
        else []
    )
    scopes = [f"{machine} · {scope}" for machine, scope, _ in POLICY.findall(routes)]
    skipped = sum(
        line.startswith("- ") and not LINE.fullmatch(line)
        for line in raw.decode().splitlines()
    )
    return dict(
        rows=rows,
        available=available,
        revision=revision,
        scopes=scopes,
        skipped=skipped,
    )


def verify(home, raw, name, mode):
    with TemporaryDirectory() as folder:
        (Path(folder) / REGISTRY).write_bytes(raw)
        parsed = command(
            home,
            [home / MODE_TOOL, RAW, name],
            extra={HOME: str(home), OVERRIDE: folder},
        )
        if not parsed or parsed.split()[0] != mode:
            raise Problem(BAD_MODE)


def prepare(home, repo, mode, initialize, adding):
    if not checkout(repo):
        raise Problem(MISSING)
    if mode != LOCAL and not command(repo, ORIGIN):
        raise Problem(NO_ORIGIN)
    if adding and mode != LOCAL:
        binding = command(home, [home / DETECT, repo])
        if not binding or binding.startswith(GERRIT):
            raise Problem(SPECIAL)
    if initialize and mode in GATES:
        for step in (INIT, DOCTOR):
            if command(repo, step, NETWORK) is None:
                raise Problem(SETUP)


def save(home, action, revision, name, desc, mode, source, remote):
    name = name.strip()
    path = repo_path(home, name)
    desc = desc.strip()
    if not desc or desc.splitlines() != [desc] or not desc.isprintable():
        raise Problem("Nhập mô tả dự án trên một dòng.")
    if mode not in MODES or action not in (CREATE, UPDATE):
        raise Problem(BAD_MODE)
    data = home / DATA
    registry = data / REGISTRY
    raw, routes, current = load(home)
    if current != revision:
        raise Problem(STALE)
    data.mkdir(exist_ok=True)
    folder_fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(folder_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if load(home)[2] != revision:
            raise Problem(STALE)
        lines = raw.decode().splitlines(keepends=True)
        matches = [
            (n, row)
            for n, row in records(raw)
            if row["name"].casefold() == name.casefold()
        ]
        candidates = [
            n
            for n, line in enumerate(lines)
            if line.casefold().startswith(f"- {name.casefold()} ")
        ]
        creating = action == CREATE
        if creating:
            if (
                candidates
                or source not in (LOCAL_REPO, REMOTE, IMPORT)
                or (source != IMPORT and path.exists())
            ):
                raise Problem(DUPLICATE)
            for _, _, projects in POLICY.findall(routes):
                if name.casefold() in re.split(r"[,\s]+", projects.casefold()):
                    raise Problem(NO_OWNER)
            if source == LOCAL_REPO and mode != LOCAL:
                raise Problem(BAD_MODE)
            previous = ""
            added = date.today().isoformat()
            flags = ""
        else:
            if (
                len(matches) != 1
                or len(candidates) != 1
                or matches[0][1]["name"] != name
            ):
                raise Problem(STALE)
            index, old = matches[0]
            previous = old["mode"]
            flags = old["flags"]
            added = old["added"]
            if previous not in MODES:
                raise Problem(BAD_MODE)
        tokens = f"{mode} {flags}".strip()
        line = f"- {name} [{tokens}] - {desc} (added {added})"
        if creating:
            prefix = NEWLINE if raw and not raw.endswith(b"\n") else ""
            lines.append(prefix + line + NEWLINE)
        else:
            original = lines[index]
            lines[index] = line + original[len(original.rstrip("\r\n")) :]
        updated = "".join(lines).encode()
        if len(updated) > LIMIT:
            raise Problem(BROKEN)
        verify(home, updated, name, mode)
        path.parent.mkdir(exist_ok=True)
        staged = creating and source != IMPORT
        with TemporaryDirectory(dir=path.parent) as tmp:
            repo = Path(tmp) / name if staged else path
            if staged:
                if source == REMOTE:
                    match = GITHUB.fullmatch(remote.strip().rstrip("/"))
                    if (
                        not match
                        or command(
                            home, [*CLONE, match[1].removesuffix(".git"), repo], NETWORK
                        )
                        is None
                    ):
                        raise Problem(CLONE_ERROR)
                elif command(home, [*NEW, repo]) is None:
                    raise Problem(FAILED)
            prepare(home, repo, mode, previous not in GATES, creating)
            with NamedTemporaryFile(dir=data, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                if load(home)[2] != revision or repo_path(home, name) != path:
                    raise Problem(STALE)
                if staged:
                    if path.exists():
                        raise Problem(DUPLICATE)
                    os.rename(repo, path)
                try:
                    os.replace(pending, registry)
                except OSError as error:
                    if staged:
                        raise Problem(RETRY) from error
                    raise
            finally:
                pending.unlink(missing_ok=True)
        if read(registry) != updated:
            raise Problem(STALE)
    finally:
        os.close(folder_fd)
    return catalog(home)


if __name__ == "__main__":
    try:
        root = Path(os.environ[HOME]).resolve(strict=True)
        args = json.load(sys.stdin)
        result = catalog(root) if args == [LIST] else save(root, *args)
    except Problem as error:
        result = dict(error=str(error))
    except (ValueError, OSError, TypeError, KeyError):
        result = dict(error=FAILED)
    print(json.dumps(result))
