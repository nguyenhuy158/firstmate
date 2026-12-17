import json
from pathlib import Path
import re
import subprocess
import time

REGISTRY = Path("data/secondmates.md")
ENCODING = "utf-8"
IDENTIFIER = re.compile(r"(?!-|\.\.?$)[A-Za-z0-9._-]+")
REMOTE_ENTRY = re.compile(
    r"- (\S+) - .+ \(host:\s*[A-Za-z0-9._][A-Za-z0-9._-]*;\s*"
    r"root:\s*[^;)]+;\s*home:\s*[^;)]+;\s*scope:\s*.+;\s*"
    r"projects:\s*[^;)]*;\s*added\s+[0-9]{4}-[0-9]{2}-[0-9]{2}\)\s*"
)
PRIMARY = "main"
CAPACITY = "fm-capacity.sh"
CONTROL = "fm-remote-secondmate-control.sh"
REMOTE = "fm-on.sh"
STATE = "state"
ALIVE = "alive"
MISSING = "missing"
JSON_FLAG = "--json"
HOME = "home"
ONLINE = "online"
ERROR = "error"
CHECKED = "checked"
VERDICT = "verdict"
ADMIT = "admit"
CAP = "cap"
STATUS = "status"
INVALID = "invalid"
INVALID_EXIT = 1
INVALID_ID = "Mã máy không hợp lệ."
NO_SESSION = "Không tìm thấy phiên làm việc."
INACTIVE = "Phiên làm việc không hoạt động."
OFFLINE = "Không thể kết nối đến máy."
TIMEOUT = "Máy không phản hồi kịp thời."
INVALID_DATA = "Dữ liệu công suất không hợp lệ."
WRONG_HOME = "Dữ liệu trả về thuộc máy khác."


def discover(home: Path) -> list[str]:
    registry = home / REGISTRY
    if registry.is_symlink() or not registry.is_file():
        return []
    try:
        lines = registry.read_text(encoding=ENCODING).splitlines()
    except (OSError, UnicodeError):
        return []
    machines = {}
    for line in lines:
        match = REMOTE_ENTRY.fullmatch(line)
        if match:
            machine = match[1]
            if machine != PRIMARY and IDENTIFIER.fullmatch(machine):
                machines[machine] = None
    return list(machines)


def failure(reason):
    return {ONLINE: False, ERROR: reason, CHECKED: int(time.time())}


def inspect_host(machine: str, run, bin_dir: Path) -> dict:
    if not IDENTIFIER.fullmatch(machine):
        return failure(INVALID_ID)
    if machine == PRIMARY:
        return capacity(machine, run, bin_dir / CAPACITY, JSON_FLAG)
    remote = bin_dir / REMOTE
    try:
        state = run(remote, machine, CONTROL, STATE, machine)
    except (subprocess.TimeoutExpired, TimeoutError):
        return failure(TIMEOUT)
    except (subprocess.SubprocessError, OSError):
        return failure(OFFLINE)
    if state != ALIVE:
        return failure(NO_SESSION if state == MISSING else INACTIVE)
    return capacity(machine, run, remote, machine, CAPACITY, JSON_FLAG)


def capacity(machine, run, *args):
    failed = False
    try:
        try:
            raw = run(*args)
        except subprocess.CalledProcessError as exc:
            if exc.returncode != INVALID_EXIT or not exc.stdout:
                raise
            raw = exc.stdout
            failed = True
        payload = json.loads(raw)
    except (subprocess.TimeoutExpired, TimeoutError):
        return failure(TIMEOUT)
    except (subprocess.SubprocessError, OSError):
        return failure(OFFLINE)
    except (ValueError, RecursionError):
        return failure(INVALID_DATA)
    if not isinstance(payload, dict) or HOME not in payload:
        return failure(INVALID_DATA)
    if payload[HOME] != machine:
        return failure(WRONG_HOME)
    verdict = payload.get(VERDICT)
    if not isinstance(verdict, dict) or not isinstance(verdict.get(ADMIT), bool):
        return failure(INVALID_DATA)
    cap = payload.get(CAP)
    if failed and (
        not isinstance(cap, dict) or cap.get(STATUS) != INVALID or verdict[ADMIT]
    ):
        return failure(INVALID_DATA)
    return {**payload, ONLINE: True, ERROR: "", CHECKED: int(time.time())}
