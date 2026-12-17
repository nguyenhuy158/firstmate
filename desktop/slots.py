import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import dispatch
import hosts

WORKER = "--worker"
HELPER = "fm-remote-slots.sh"
ROOT = "FM_ROOT_OVERRIDE"
DATA = "FM_DATA_OVERRIDE"
CONFIG = "config"
FILE = "lane-capacity"
MARKER = ".fm-secondmate-home"
MAX_BYTES = 65536
NONCE_BYTES = 12
HEADER_VALUE = 2
MODE = 0o600
TIMEOUT = 60
LIMIT = re.compile(r"[0-9]{1,9}")
HASH = re.compile(r"[a-f0-9]{64}")
AUTO = "auto"
CEILING = "max-lanes"
GPU = "min-gpu-free-gb"
HEADER = re.compile(r"^([ \t]*)([^#\s]+)", re.MULTILINE)
CAP = hosts.CAP
TARGET = "target"
STATUS = hosts.STATUS
KIND = "mode"
OK = "ok"
MISSING = "none"
ERROR = "error"
MACHINE = "machine"
TOKEN = "token"
NO_ACCESS = "Không đủ quyền đọc hoặc ghi cấu hình slot trên VM."
CONFLICT = "Máy đích hoặc cấu hình đã thay đổi. Đọc lại trước khi lưu."
UNCERTAIN = "Chưa xác minh được kết quả. Đọc lại số slot trước khi thử tiếp."
UNAVAILABLE = (
    "Không đọc được slot. Kiểm tra kết nối và phiên bản Firstmate trên cả hai máy."
)
BROKEN = "Cấu hình slot không hợp lệ. Kiểm tra config/lane-capacity trên VM."
AUTO_ONLY = (
    "Cấu hình có quy tắc riêng của chế độ tự động. Giữ nguyên để tránh mất quy tắc."
)
UNSAFE = "Không xác nhận được thư mục cấu hình của worker."
NEWLINE = "\n"


def rewrite(original, target):
    if target != AUTO and not LIMIT.fullmatch(target):
        raise ValueError(BROKEN)
    if original is None:
        return (target + NEWLINE).encode()
    text = original.decode(hosts.ENCODING)
    headers = list(HEADER.finditer(text))
    if not headers or (
        headers[0][HEADER_VALUE] != AUTO
        and not LIMIT.fullmatch(headers[0][HEADER_VALUE])
    ):
        raise ValueError(BROKEN)
    if target != AUTO and any(h[HEADER_VALUE] in (CEILING, GPU) for h in headers[1:]):
        raise ValueError(AUTO_ONLY)
    start, end = headers[0].span(HEADER_VALUE)
    return (text[:start] + target + text[end:]).encode()


def snapshot(directory):
    try:
        fd = os.open(
            FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError(UNSAFE)
        return stream.read(MAX_BYTES + 1)


def revision(data):
    return hosts.MISSING if data is None else sha256(data).hexdigest()


def replace(directory, original, updated):
    name = f".{FILE}.{token_hex(NONCE_BYTES)}"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, MODE, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        if snapshot(directory) != original:
            raise ValueError(CONFLICT)
        if original is None:
            os.link(name, FILE, src_dir_fd=directory, dst_dir_fd=directory)
        else:
            os.replace(name, FILE, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def inspect(root, machine):
    def run(*args):
        return subprocess.run(
            args,
            check=True,
            capture_output=True,
            text=True,
            timeout=dispatch.PROBE_TIMEOUT,
        ).stdout.strip()

    live = hosts.capacity(
        machine, run, root / dispatch.BIN / hosts.CAPACITY, hosts.JSON_FLAG
    )
    if not live[hosts.ONLINE] or not isinstance(live.get(CAP), dict):
        raise ValueError(UNAVAILABLE)
    if live[CAP].get(STATUS) not in (OK, MISSING):
        raise ValueError(BROKEN)
    return live


def matches(cap, value):
    if value == AUTO:
        return cap.get(KIND) == AUTO
    return cap.get(KIND) != AUTO and cap[STATUS] == OK and cap.get(TARGET) == int(value)


def worker(machine, root_path, home_path, *change):
    root, home = Path(root_path), Path(home_path)
    marker = home / MARKER
    folder = home / CONFIG
    if (
        machine == hosts.PRIMARY
        or not hosts.IDENTIFIER.fullmatch(machine)
        or root_path != os.environ.get(ROOT)
        or home_path != os.environ.get(dispatch.HOME)
        or not home.is_absolute()
        or home.resolve() != home
        or marker.is_symlink()
        or marker.read_text().strip() != machine
        or folder.is_symlink()
    ):
        raise ValueError(UNSAFE)
    if change:
        expected, target = change
        if target != AUTO and not LIMIT.fullmatch(target):
            raise ValueError(BROKEN)
    if not folder.exists():
        if change:
            if expected != hosts.MISSING:
                raise ValueError(CONFLICT)
            folder.mkdir(exist_ok=True)
        else:
            return dict(token=revision(None), machine=inspect(root, machine))
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX if change else fcntl.LOCK_SH)
        data = snapshot(directory)
        if change and expected != revision(data):
            raise ValueError(CONFLICT)
        live = inspect(root, machine)
        if change:
            updated = rewrite(data, target)
            if not os.path.samestat(os.fstat(directory), folder.lstat()):
                raise ValueError(CONFLICT)
            replace(directory, data, updated)
            live = inspect(root, machine)
            if not matches(live[CAP], target):
                raise ValueError(UNCERTAIN)
            data = updated
        if snapshot(directory) != data or not os.path.samestat(
            os.fstat(directory), folder.lstat()
        ):
            raise ValueError(CONFLICT)
        return dict(token=revision(data), machine=live)
    finally:
        os.close(directory)


def request(machine, *change):
    home = Path(os.environ.get(dispatch.HOME, ""))
    address = dispatch.route(home, machine) if home.is_absolute() else None
    if not address:
        raise ValueError(dispatch.NO_ROUTE)
    host, root, remote_home, _ = address
    route = dispatch.fingerprint(*address)
    arguments = [
        home / dispatch.BIN / hosts.REMOTE,
        machine,
        HELPER,
        machine,
        root,
        remote_home,
    ]
    if change:
        token, target = change
        if not token.startswith(route):
            raise ValueError(CONFLICT)
        arguments.extend((token[len(route) :], target))
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(dispatch.ENV_PREFIX)
    }
    env[dispatch.HOME] = str(home)
    with TemporaryDirectory() as folder:
        registry = Path(folder) / hosts.REGISTRY.name
        registry.write_bytes((home / hosts.REGISTRY).read_bytes())
        entries = [
            dispatch.ADDRESS.search(line)
            for line in registry.read_text().splitlines()
            if line.startswith(f"- {machine} - ")
        ]
        if (
            len(entries) != 1
            or not entries[0]
            or entries[0].groups() != (host, root, remote_home)
        ):
            raise ValueError(CONFLICT)
        env[DATA] = folder

        def run(args):
            return subprocess.run(
                args,
                cwd=home,
                env=env,
                check=True,
                timeout=TIMEOUT,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
            ).stdout.strip()

        state = run(
            [
                home / dispatch.BIN / hosts.REMOTE,
                machine,
                hosts.CONTROL,
                hosts.STATE,
                machine,
            ]
        )
        if state != hosts.ALIVE:
            raise ValueError(hosts.INACTIVE)
        if dispatch.route(home, machine) != address:
            raise ValueError(CONFLICT)
        raw = run(arguments)
    value = json.loads(raw)
    if value.get(ERROR) in (NO_ACCESS, CONFLICT, BROKEN, AUTO_ONLY, UNSAFE):
        return value
    live = value[MACHINE]
    token = value[TOKEN]
    if (
        dispatch.route(home, machine) != address
        or live[hosts.HOME] != machine
        or live[hosts.ONLINE] is not True
        or (token != hosts.MISSING and not HASH.fullmatch(token))
        or (change and not matches(live[CAP], target))
    ):
        raise ValueError(UNCERTAIN)
    return dict(token=route + token, machine=live)


def main(args):
    try:
        return worker(*args[1:]) if args[0] == WORKER else request(*args)
    except PermissionError:
        return {ERROR: NO_ACCESS}
    except Exception as exc:
        message = str(exc)
        if message in (
            NO_ACCESS,
            CONFLICT,
            BROKEN,
            AUTO_ONLY,
            UNSAFE,
            dispatch.NO_ROUTE,
            hosts.INACTIVE,
        ):
            return {ERROR: message}
        return {ERROR: UNCERTAIN if len(args) > 1 else UNAVAILABLE}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
