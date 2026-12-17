import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from datetime import datetime

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import dispatch
import hosts
import tasks

DOCTOR = Path("bin/fm-remote-doctor.sh")
BACKEND = "remote_backend"
HARNESS = "harness"
BACKEND_TOKEN = "$DOCTOR_BACKEND"
HERDR = "herdr"
REX = "rex"
CURSOR = "cursor"
REQUIRED = re.compile(r"\) REQUIRED_TOOLS=\(([^)]+\$DOCTOR_BACKEND[^)]*)\)")
OPTIONAL = re.compile(r"^OPTIONAL_TOOLS=\(([^)]*)\)", re.MULTILINE)
AGENTS = re.compile(r"^HARNESS_TOOLS=\(([^)]*)\)", re.MULTILINE)
REX_API = re.compile(r"^REX_MIN_API=([0-9]+)$", re.MULTILINE)
TOOLS = {"git", "jq", HERDR, REX, "tasks-axi", "treehouse", "tmux", "gh", "no-mistakes"}
SUPPORTED = {
    "codex",
    "claude",
    "pi",
    "pi-signed",
    "kimi",
    "omp",
    "grok",
    "opencode",
    CURSOR,
}
TIME_FORMAT = "%H:%M:%S · %d/%m"
TIMEOUT = 20
SSH_FAILED = 255
DENIED = 126
SSH = (
    "ssh",
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "UpdateHostKeys=no",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "SendEnv=-*",
    "-o",
    "ConnectTimeout=8",
    "--",
)
BASH = "/usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin /bin/bash --noprofile --norc -s --"
DENIED_MSG = b"permission denied"
TIMEOUT_MSG = b"timed out"
READY = "Đủ công cụ"
REVIEW = "Cần xử lý"
CONFIG = "Kiểm tra cấu hình"
CONFIG_HINT = "Đối chiếu bản đăng ký VM, thư mục Firstmate, backend và agent đã chọn."
PERMISSION = "Thiếu quyền"
PERMISSION_HINT = "Kiểm tra tài khoản SSH và quyền đọc, thực thi trên VM."
TIMEOUT_LABEL = "Hết thời gian"
TIMEOUT_HINT = "Kiểm tra kết nối và các lệnh đọc phiên bản trên VM rồi thử lại."
OFFLINE = "Mất kết nối"
OFFLINE_HINT = "Kiểm tra nguồn VM, kết nối mạng và cấu hình SSH rồi thử lại."
OK = "ok"
MISSING = "missing"
PERM = "denied"
BAD_VERSION = "incompatible"
FAILED = "failed"
STATES = {
    OK: "Sẵn sàng",
    MISSING: "Còn thiếu",
    PERM: PERMISSION,
    BAD_VERSION: "Cần cập nhật",
    FAILED: "Chưa xác nhận",
}
HINTS = {
    MISSING: "Bổ sung công cụ vào PATH của worker.",
    PERM: "Kiểm tra quyền thực thi của tài khoản worker.",
    BAD_VERSION: "Cập nhật bản tương thích với Firstmate.",
    FAILED: "Kiểm tra lệnh đọc phiên bản và cấu hình công cụ.",
}
VERSION = re.compile(r"(?:[0-9]{1,5}(?:\.[0-9]{1,5}){1,3}[a-z]?|api-[0-9]{1,4}|-)")
OK_FIELD = "ok"
REQUIRED_FIELD = "required"
PROBE = r"""
set -eu
permission_denied=126
input_fields=6
version_flag=--version
rex_tool=rex
tmux_tool=tmux
axi_tool=tasks-axi
cursor_tool=cursor
status_ready=ok
status_missing=missing
status_denied=denied
status_outdated=incompatible
status_failed=failed
unknown_version=-
root=$1
home=$2
machine=$3
backend=$4
agent=$5
min_api=$6
shift "$input_fields"
marker=$home/.fm-secondmate-home
meta=$home/state/parent-route/$machine.meta
job=$root/bin/fm-remote-job-lib.sh
axi=$root/bin/fm-tasks-axi-lib.sh
for file in "$marker" "$meta" "$job" "$axi" "$root/AGENTS.md"; do
    [[ -f $file && ! -L $file ]] || exit 1
    [[ -r $file ]] || exit "$permission_denied"
done
[[ ! -L $root/bin && $(<"$marker") = "$machine" ]] || exit 1
grep -Fxq "harness=$agent" "$meta" && grep -Fxq "backend=$backend" "$meta" || exit 1
unset HOME
account=$(cd ~ && pwd -P)
export HOME="$account" FM_HOME="$home" FM_ROOT_OVERRIDE="$root"
. "$job"
fm_remote_job_compose_operator_path "$account" >/dev/null
fm_remote_job_build_child_path "$root" >/dev/null
export PATH="$FM_REMOTE_JOB_CHILD_PATH"
export MISE_AUTO_INSTALL=false NO_UPDATE_NOTIFIER=1 GH_NO_UPDATE_NOTIFIER=1
cd "$home"
. "$axi"
version_pattern='[0-9]{1,5}(\.[0-9]{1,5}){1,3}[a-z]?'
api_pattern='api: revision ([0-9]+)'
for tool do
    status=$status_ready
    version=$unknown_version
    if [[ $tool = "$cursor_tool" ]]; then
        cursor=$root/bin/fm-cursor-lib.sh
        [[ -f $cursor && ! -L $cursor ]] || exit 1
        . "$cursor"
        path=$(fm_cursor_resolve_binary </dev/null 2>/dev/null || true)
    else
        path=$(type -P "$tool" || true)
    fi
    if [[ -z $path ]]; then
        status=$status_missing
        IFS=: read -r -a dirs <<< "$PATH"
        for dir in "${dirs[@]}"; do
            if [[ -f $dir/$tool && ! -x $dir/$tool ]]; then status=$status_denied; break; fi
        done
    elif [[ ! -x $path ]]; then
        status=$status_denied
    else
        case $tool in
            "$rex_tool") flag=version ;;
            "$tmux_tool") flag=-V ;;
            *) flag=$version_flag ;;
        esac
        if output=$("$path" "$flag" </dev/null 2>/dev/null); then
            if [[ $output =~ $version_pattern ]]; then version=${BASH_REMATCH[0]}; fi
            if [[ $tool = "$rex_tool" ]]; then
                if [[ $output =~ $api_pattern ]]; then
                    api=${BASH_REMATCH[1]}
                    [[ $version != "$unknown_version" ]] || version=api-$api
                    [[ $api -ge $min_api ]] || status=$status_outdated
                else
                    status=$status_failed
                fi
            elif [[ $tool = "$axi_tool" ]] && ! fm_tasks_axi_compatible </dev/null >/dev/null 2>&1; then
                status=$status_outdated
            fi
        else
            if [[ $? = "$permission_denied" ]]; then status=$status_denied; else status=$status_failed; fi
        fi
    fi
    printf '%s %s %s\n' "$tool" "$status" "$version"
done
"""


def policy(home, machine):
    doctor = tasks.local_read(home, DOCTOR)
    meta = tasks.meta_for(home, machine)
    backend = meta.get(BACKEND, HERDR)
    agent = meta.get(HARNESS)
    fields = [
        pattern.search(doctor) for pattern in (REQUIRED, OPTIONAL, AGENTS, REX_API)
    ]
    if not all(fields) or backend not in (HERDR, REX):
        raise ValueError(CONFIG)
    required, optional, agents, api = [match[1] for match in fields]
    if agent not in SUPPORTED or agent not in {*agents.split(), CURSOR}:
        raise ValueError(CONFIG)
    required = shlex.split(required.replace(BACKEND_TOKEN, backend))
    optional = shlex.split(optional)
    if not set(required + optional) <= TOOLS or not required or backend not in required:
        raise ValueError(CONFIG)
    return backend, agent, api, [*required, agent], optional


def result(label, hint="", rows=None):
    return dict(
        label=label,
        hint=hint,
        checked=datetime.now().strftime(TIME_FORMAT),
        rows=rows or [],
    )


def report(raw, required, optional):
    rows = []
    lines = raw.splitlines()
    tools = required + optional
    if len(lines) != len(tools):
        raise ValueError(CONFIG)
    for tool, line in zip(tools, lines):
        name, state, version = line.split()
        if tool != name or state not in STATES or not VERSION.fullmatch(version):
            raise ValueError(CONFIG)
        rows.append(
            dict(
                tool=tool,
                required=tool in required,
                ok=state == OK,
                version=version,
                status=STATES[state],
                hint=HINTS.get(state, ""),
            )
        )
    ready = all(row[OK_FIELD] for row in rows if row[REQUIRED_FIELD])
    return result(READY if ready else REVIEW, rows=rows)


def check(home, machine, run=subprocess.run):
    try:
        address = dispatch.route(home, machine)
        if not address:
            return result(CONFIG, CONFIG_HINT)
        host, root, remote_home, _ = address
        paths = (Path(root), Path(remote_home))
        if (
            not hosts.IDENTIFIER.fullmatch(host)
            or any(
                not path.is_absolute() or path.parent == path or os.pardir in path.parts
                for path in paths
            )
            or paths[0].is_relative_to(paths[1])
            or paths[1].is_relative_to(paths[0])
        ):
            return result(CONFIG, CONFIG_HINT)
        backend, agent, api, required, optional = policy(home, machine)
        args = [root, remote_home, machine, backend, agent, api, *required, *optional]
        command = [*SSH, host, BASH, shlex.join(args)]
        response = run(
            command, input=PROBE.encode(), timeout=TIMEOUT, capture_output=True
        )
        if response.returncode == SSH_FAILED:
            if DENIED_MSG in response.stderr.lower():
                return result(PERMISSION, PERMISSION_HINT)
            if TIMEOUT_MSG in response.stderr.lower():
                return result(TIMEOUT_LABEL, TIMEOUT_HINT)
            return result(OFFLINE, OFFLINE_HINT)
        if response.returncode == DENIED:
            return result(PERMISSION, PERMISSION_HINT)
        if response.returncode:
            return result(CONFIG, CONFIG_HINT)
        return report(response.stdout.decode(), required, optional)
    except (subprocess.TimeoutExpired, TimeoutError):
        return result(TIMEOUT_LABEL, TIMEOUT_HINT)
    except PermissionError:
        return result(PERMISSION, PERMISSION_HINT)
    except (ValueError, OSError, subprocess.SubprocessError):
        return result(CONFIG, CONFIG_HINT)


if __name__ == "__main__":
    print(json.dumps(check(Path(os.environ[dispatch.HOME]), sys.argv[1])))
