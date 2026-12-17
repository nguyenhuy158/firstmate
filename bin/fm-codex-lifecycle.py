#!/usr/bin/env python3
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

VERIFIED_VERSION = "codex-cli 0.177.4"
SOURCE = "codex-hook"
SESSION_FLAGS = "sessionFlags"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreModelRequest", "PostModelRequest", "Stop", "Interrupt", "SessionEnd")
START, SUBMIT, PRE_MODEL, MODEL, STOP, INTERRUPT, END = EVENTS
BUSY, IDLE, UNKNOWN = "busy", "idle", "unknown"
GEN_SUFFIX = ".busy-gen"
RECORD_SUFFIX = ".busy-state"
BINDING_SUFFIX = ".codex-lifecycle"
LOCK_SUFFIX = ".lock"
TEMP_SUFFIX = ".tmp"
GEN, SESSION, TURN, PHASE, SEQ, STAMP = "gen", "session", "turn", "phase", "seq", "ts"
HOOK_EVENT, SESSION_ID, TURN_ID, CWD = "hook_event_name", "session_id", "turn_id", "cwd"
MAX_IDLE_AGE = 300
RPC_TIMEOUT = 20
PROCESS_GRACE = 3
HOOK_TIMEOUT = 10
MAX_PAYLOAD = 1024 * 1024
WRITER = Path(__file__).with_name("fm-busy-event.sh")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._-]+")


RECORD_VERSION = 'v1'
ASSIGN = '='
APPEND_MODE = 'a'
BASH = 'bash'
APPLY = 'apply'
GEN_FLAG = '--gen'
SOURCE_FLAG = '--source'
EVENT_FLAG = '--event'
SOURCE_FIELD = 'source'
STARTUP_SOURCE = 'startup'
SUCCESSFUL_REQUEST = 'successful_request'
STATUS_FIELD = 'status'
COMPLETED_STATUS = 'completed'
ERROR_FIELD = 'error'
CONTINUATION_FIELD = 'stop_hook_active'
PENDING_EVENT = 'event-pending'
INVALID_EVENT = 'invalid-event'
STATE_FIELD = 'state'
UNVERIFIED_SOURCE = 'codex-unverified'
EVENT_OPERATION = 'event'
ENABLE_FLAG = '--enable'
HOOKS_FIELD = 'hooks'
CONFIG_FLAG = '-c'
HOOKS_PREFIX = 'hooks.'
TYPE_FIELD = 'type'
COMMAND_FIELD = 'command'
TIMEOUT_FIELD = 'timeout'
CODEX = 'codex'
APP_SERVER = 'app-server'
STDIO_FLAG = '--stdio'
ID_FIELD = 'id'
METHOD_FIELD = 'method'
PARAMS_FIELD = 'params'
RESULT_FIELD = 'result'
INITIALIZE_METHOD = 'initialize'
CLIENT_INFO = 'clientInfo'
NAME_FIELD = 'name'
CLIENT_NAME = 'firstmate-lifecycle'
VERSION_FIELD = 'version'
CLIENT_VERSION = '1'
CAPABILITIES_FIELD = 'capabilities'
EXPERIMENTAL_API = 'experimentalApi'
VERSION_FLAG = '--version'
HOOKS_LIST = 'hooks/list'
CWDS_FIELD = 'cwds'
DATA_FIELD = 'data'
ERRORS_FIELD = 'errors'
MANAGED_FIELD = 'isManaged'
KEY_FIELD = 'key'
ENABLED_FIELD = 'enabled'
TRUSTED_HASH = 'trusted_hash'
CURRENT_HASH = 'currentHash'
TRUST_STATUS = 'trustStatus'
TRUSTED_STATUS = 'trusted'
HOOK_SETTINGS_PREFIX = 'hooks.state='
CLASSIFY_OPERATION = 'classify'
PREPARE_OPERATION = 'prepare'
SUPPORTED_OPERATION = 'supported'
PRIVATE_MODE = 0o077
FAILURE_EXIT = 1
HELP_OPTIONS = ("--help", "-h")
LINE_ENDING = "\n"
TOML_TABLE_OPEN, TOML_TABLE_CLOSE = "{", "}"
TOML_LIST_OPEN, TOML_LIST_CLOSE = "[", "]"
TOML_SEPARATOR = ","


def digest(value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing lifecycle identity")
    return hashlib.sha256(value.encode()).hexdigest()


def path_for(state, task, suffix):
    if not TOKEN_PATTERN.fullmatch(task):
        raise ValueError("invalid task identity")
    return Path(state) / (task + suffix)


def generation(state, task):
    return path_for(state, task, GEN_SUFFIX).read_text().strip()


def record(state, task):
    fields = path_for(state, task, RECORD_SUFFIX).read_text().split()
    if fields[0] != RECORD_VERSION:
        raise ValueError("invalid busy record")
    return dict(field.split(ASSIGN, 1) for field in fields[1:])


def save(path, data):
    temporary = path.with_suffix(path.suffix + TEMP_SUFFIX)
    temporary.write_text(json.dumps(data))
    temporary.replace(path)


def apply(state, task, gen, verdict, event):
    subprocess.run([BASH, str(WRITER), APPLY, state, task, verdict,
                    GEN_FLAG, gen, SOURCE_FLAG, SOURCE, EVENT_FLAG, event],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=HOOK_TIMEOUT)
    return record(state, task)[SEQ]


def event(state, task, gen, cwd):
    binding_path = path_for(state, task, BINDING_SUFFIX)
    with path_for(state, task, BINDING_SUFFIX + LOCK_SUFFIX).open(APPEND_MODE) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if gen != generation(state, task):
            raise ValueError("stale lifecycle generation")
        apply(state, task, gen, UNKNOWN, PENDING_EVENT)
        payload_text = sys.stdin.read(MAX_PAYLOAD)
        try:
            payload = json.loads(payload_text)
            if not isinstance(payload, dict):
                raise ValueError("invalid lifecycle payload")
        except ValueError:
            apply(state, task, gen, UNKNOWN, INVALID_EVENT)
            raise
        binding = json.loads(binding_path.read_text()) if binding_path.exists() else {}
        if binding.get(GEN) != gen:
            binding = {GEN: gen}
        name = payload.get(HOOK_EVENT)
        session = digest(payload[SESSION_ID]) if payload.get(SESSION_ID) else ""
        reported_cwd = payload.get(CWD)
        same_cwd = isinstance(reported_cwd, str) and bool(reported_cwd) and Path(reported_cwd).resolve() == Path(cwd).resolve()
        verdict = UNKNOWN
        if name == START and same_cwd and not binding.get(SESSION) and payload.get(SOURCE_FIELD) == STARTUP_SOURCE:
            binding[SESSION] = session
            binding[TURN] = ""
        elif binding.get(SESSION) == session and same_cwd:
            turn = digest(payload.get(TURN_ID)) if payload.get(TURN_ID) else ""
            if name == SUBMIT and turn and turn != binding.get(TURN):
                binding[TURN] = turn
                verdict = BUSY
            elif turn and turn == binding.get(TURN):
                if name == PRE_MODEL and binding.get(PHASE) == BUSY:
                    binding[SUCCESSFUL_REQUEST] = False
                    verdict = BUSY
                elif name == MODEL and binding.get(PHASE) == BUSY:
                    verdict = BUSY if payload.get(STATUS_FIELD) == COMPLETED_STATUS and payload.get(ERROR_FIELD) is None else UNKNOWN
                    binding[SUCCESSFUL_REQUEST] = verdict == BUSY
                elif name == STOP and binding.get(PHASE) == BUSY and binding.get(SUCCESSFUL_REQUEST) and payload.get(CONTINUATION_FIELD) is False:
                    verdict = IDLE
        if name == SUBMIT or verdict != BUSY:
            binding[SUCCESSFUL_REQUEST] = False
        binding[PHASE] = verdict
        binding[STAMP] = int(time.time())
        binding[SEQ] = apply(state, task, gen, verdict, name if name in EVENTS else INVALID_EVENT)
        save(binding_path, binding)


def classify(state, task):
    try:
        with path_for(state, task, BINDING_SUFFIX + LOCK_SUFFIX).open(APPEND_MODE) as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            binding = json.loads(path_for(state, task, BINDING_SUFFIX).read_text())
            current = record(state, task)
            if binding[GEN] != generation(state, task) or current[GEN] != binding[GEN]:
                raise ValueError("stale generation")
            if current[SEQ] != binding[SEQ] or current[SOURCE_FIELD] != SOURCE:
                raise ValueError("unbound busy record")
            verdict = binding[PHASE]
            if verdict not in (BUSY, IDLE, UNKNOWN) or current[STATE_FIELD] != verdict:
                raise ValueError("invalid lifecycle state")
            if verdict == IDLE and not 0 <= time.time() - binding[STAMP] <= MAX_IDLE_AGE:
                raise ValueError("stale idle")
            if not binding.get(SESSION):
                raise ValueError("unbound session")
            print(verdict, SOURCE)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        print(UNKNOWN, UNVERIFIED_SOURCE)


def toml(value):
    if isinstance(value, dict):
        return TOML_TABLE_OPEN + TOML_SEPARATOR.join(json.dumps(key) + ASSIGN + toml(item) for key, item in value.items()) + TOML_TABLE_CLOSE
    if isinstance(value, list):
        return TOML_LIST_OPEN + TOML_SEPARATOR.join(toml(item) for item in value) + TOML_LIST_CLOSE
    return json.dumps(value)


def hook_flags(state, task, gen, cwd):
    command = shlex.join([sys.executable, str(Path(__file__).resolve()), EVENT_OPERATION, state, task, gen, cwd])
    flags = [ENABLE_FLAG, HOOKS_FIELD]
    for name in EVENTS:
        flags.extend([CONFIG_FLAG, HOOKS_PREFIX + name + ASSIGN + toml([
            {HOOKS_FIELD: [{TYPE_FIELD: COMMAND_FIELD, COMMAND_FIELD: command, TIMEOUT_FIELD: HOOK_TIMEOUT}]}])])
    return flags


@contextlib.contextmanager
def app_server(flags, cwd):
    process = subprocess.Popen([CODEX, *flags, APP_SERVER, STDIO_FLAG], cwd=cwd,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, start_new_session=True)
    messages = queue.Queue()

    def read():
        for line in process.stdout:
            try:
                messages.put(json.loads(line))
            except ValueError:
                messages.put(None)
        messages.put(None)

    threading.Thread(target=read, daemon=True).start()
    request_id = 0

    def rpc(method, params):
        nonlocal request_id
        request_id += 1
        process.stdin.write(json.dumps({ID_FIELD: request_id, METHOD_FIELD: method, PARAMS_FIELD: params}) + LINE_ENDING)
        process.stdin.flush()
        deadline = time.monotonic() + RPC_TIMEOUT
        while True:
            response = messages.get(timeout=max(0, deadline - time.monotonic()))
            if response is None:
                raise ValueError("Codex capability probe ended")
            if response.get(ID_FIELD) == request_id:
                if ERROR_FIELD in response:
                    raise ValueError("Codex capability probe refused")
                return response[RESULT_FIELD]

    try:
        rpc(INITIALIZE_METHOD, {CLIENT_INFO: {NAME_FIELD: CLIENT_NAME, VERSION_FIELD: CLIENT_VERSION},
                           CAPABILITIES_FIELD: {EXPERIMENTAL_API: True}})
        yield rpc
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=PROCESS_GRACE)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def prepare(state, task, gen, cwd):
    version = subprocess.check_output([CODEX, VERSION_FLAG], text=True, timeout=RPC_TIMEOUT).strip()
    if version != VERIFIED_VERSION or generation(state, task) != gen:
        raise ValueError("unverified Codex version or generation")
    flags = hook_flags(state, task, gen, cwd)
    with app_server(flags, cwd) as rpc:
        listing = rpc(HOOKS_LIST, {CWDS_FIELD: [cwd]})
    settings = {}
    owned = []
    for entry in listing[DATA_FIELD]:
        if entry.get(ERRORS_FIELD):
            raise ValueError("hook discovery failed")
        for hook in entry[HOOKS_FIELD]:
            if hook[MANAGED_FIELD]:
                raise ValueError("managed hooks prevent worker hook isolation")
            if hook[SOURCE_FIELD] == SESSION_FLAGS:
                owned.append(hook)
                settings[hook[KEY_FIELD]] = {ENABLED_FIELD: True, TRUSTED_HASH: hook[CURRENT_HASH]}
            else:
                if hook[TRUST_STATUS] != TRUSTED_STATUS:
                    raise ValueError("unreviewed foreign hook requires operator review")
                settings[hook[KEY_FIELD]] = {ENABLED_FIELD: False}
    if len(owned) != len(EVENTS):
        raise ValueError("worker lifecycle hooks were not discovered")
    flags.extend([CONFIG_FLAG, HOOK_SETTINGS_PREFIX + toml(settings)])
    with app_server(flags, cwd) as rpc:
        checked = rpc(HOOKS_LIST, {CWDS_FIELD: [cwd]})
    active = [hook for entry in checked[DATA_FIELD] for hook in entry[HOOKS_FIELD] if hook[ENABLED_FIELD]]
    if len(active) != len(EVENTS) or any(hook[SOURCE_FIELD] != SESSION_FLAGS or hook[TRUST_STATUS] != TRUSTED_STATUS for hook in active):
        raise ValueError("worker hook isolation was not confirmed")
    print(shlex.join(flags))


def main():
    os.umask(PRIVATE_MODE)
    operation, *args = sys.argv[1:]
    if operation in HELP_OPTIONS:
        print("usage: fm-codex-lifecycle.py prepare STATE TASK GENERATION WORKTREE | event STATE TASK GENERATION WORKTREE | classify STATE TASK | supported")
        print("prepare emits quoted invocation-only Codex flags after version and hook isolation checks; event consumes hook JSON on stdin; classify prints fail-closed busy evidence.")
    elif operation == CLASSIFY_OPERATION:
        classify(*args)
    elif operation == EVENT_OPERATION:
        event(*args)
    elif operation == PREPARE_OPERATION:
        prepare(*args)
    elif operation == SUPPORTED_OPERATION:
        if subprocess.check_output([CODEX, VERSION_FLAG], text=True, timeout=RPC_TIMEOUT).strip() != VERIFIED_VERSION:
            raise ValueError("unverified Codex version")
    else:
        raise ValueError("expected prepare, event, classify, or supported")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError, queue.Empty):
        print("Codex lifecycle unavailable; no idle evidence accepted", file=sys.stderr)
        sys.exit(FAILURE_EXIT)
