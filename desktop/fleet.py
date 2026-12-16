import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

HOME = Path(
    os.environ.get("FM_HOME", Path.home() / "Documents" / "firstmate")
).resolve()
BIN = HOME / "bin"
DATABASE = "firstmate-fleet"
PRIMARY = "main"
MINI = "vm-mini"
SHARED = "vm-techcoop"
MACHINES = (PRIMARY, MINI, SHARED)
CAPACITY = "fm-capacity.sh"
CONTROL = "fm-remote-secondmate-control.sh"
REMOTE = "fm-on.sh"
SEND = "fm-send.sh"
READ = "fm-remote-file.sh"
REPLIES = "state/parent-replies.status"
SUMMARY = HOME / "state" / "home-summary.json"
LEASE_SECONDS = 300
POLL_SECONDS = 12
REPORT_SECONDS = 160
COMMAND_TIMEOUT = 45
HISTORY_LIMIT = 30
NONCE_BYTES = 8
VM_PREFIX = "vm-"
TASK_PREFIX = "drill-"
ALIVE = "alive"
VERDICT = "verdict"
ADMIT = "admit"
OWNER = "owner"
GENERATION = "generation"
HOME_KEY = "home"
HISTORY_KEY = "history"
SUMMARY_KEY = "summary"
D1_SUCCESS = "success"
D1_RESULTS = "results"
D1_COMMAND = ("wrangler", "d1", "execute", DATABASE, "--remote", "--json", "--command")
STATE_COMMAND = "state"
JSON_FLAG = "--json"
GET_COMMAND = "get"
DRILL_OPTION = "--drill"
FIRSTMATE_REPO = HOME / "projects" / "firstmate"
GIT_ANCESTOR = ("git", "-C", FIRSTMATE_REPO, "merge-base", "--is-ancestor")
FORK_MAIN = "origin/main"
SHA = r"[0-9a-f]{40}"
ID = r"drill-[0-9a-f]{16}"
SCHEMA = """CREATE TABLE IF NOT EXISTS fleet_drills (
    task TEXT PRIMARY KEY, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    checkpoint TEXT, expires INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0
)"""
HISTORY = f"""SELECT task, owner, generation, checkpoint, done,
    max(0,expires-unixepoch()) AS remaining FROM fleet_drills
    ORDER BY rowid DESC LIMIT {HISTORY_LIMIT}"""
CLAIM = """INSERT INTO fleet_drills(task,owner,generation,expires)
    VALUES('{task}','{owner}',1,unixepoch()+{ttl}) RETURNING *"""
GUARD = """ WHERE task='{task}' AND owner='{owner}' AND generation={generation}
    AND done=0 AND expires>unixepoch() RETURNING *"""
SAVE = "UPDATE fleet_drills SET checkpoint='{sha}', expires=unixepoch()+{ttl}" + GUARD
FINISH = "UPDATE fleet_drills SET done=1, expires=unixepoch()" + GUARD
TAKE = """UPDATE fleet_drills SET owner='{next_owner}', generation=generation+1,
    expires=unixepoch()+{ttl} WHERE task='{task}' AND owner='{owner}'
    AND generation={generation} AND done=0 AND expires<=unixepoch()
    AND checkpoint='{sha}' RETURNING *"""


def run(*args):
    return subprocess.run(
        args,
        cwd=HOME,
        env=dict(os.environ, FM_HOME=str(HOME), CI="true"),
        timeout=COMMAND_TIMEOUT,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.strip()


def query(sql):
    payload = json.loads(run(*D1_COMMAND, sql))
    if len(payload) != 1 or not payload[0][D1_SUCCESS]:
        raise RuntimeError("D1 rejected request")
    return payload[0][D1_RESULTS]


def statement(template, task, owner, generation=1, sha="", next_owner=SHARED):
    if (
        not re.fullmatch(ID, task)
        or owner not in MACHINES
        or next_owner not in MACHINES
    ):
        raise ValueError("Invalid route")
    if type(generation) is not int or generation < 1:
        raise ValueError("Invalid generation")
    if template in (SAVE, TAKE) and not re.fullmatch(SHA, sha):
        raise ValueError("Invalid git SHA")
    return template.format(
        task=task,
        owner=owner,
        generation=generation,
        sha=sha,
        next_owner=next_owner,
        ttl=LEASE_SECONDS,
    )


def probe(machine):
    if machine == PRIMARY:
        result = run(BIN / CAPACITY, JSON_FLAG)
    else:
        if run(BIN / REMOTE, machine, CONTROL, STATE_COMMAND, machine) != ALIVE:
            return None
        result = run(BIN / REMOTE, machine, CAPACITY, JSON_FLAG)
    payload = json.loads(result)
    if payload[HOME_KEY] != machine:
        raise ValueError("Home mismatch")
    return payload


def snapshot():
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(MACHINES) + 1) as pool:
        pending = {machine: pool.submit(probe, machine) for machine in MACHINES}
        pending[HISTORY_KEY] = pool.submit(query, HISTORY)
        pending[SUMMARY_KEY] = pool.submit(lambda: json.loads(SUMMARY.read_text()))
        return {
            key: job.result() if job.exception() is None else None
            for key, job in pending.items()
        }


def report(machine, task, expected=None):
    nonce = secrets.token_hex(NONCE_BYTES)
    request = f"Read-only drill {task}. Run hostname and git rev-parse HEAD in your Firstmate home."
    if expected:
        request += f" Verify HEAD equals the previous checkpoint {expected}. If different, report blocked."
    request += f" Reply through the correlated parent helper with done and exact text CHECK-{nonce} <hostname> <full SHA>. No edits or other work."
    run(BIN / SEND, machine, request)
    deadline = time.monotonic() + REPORT_SECONDS
    pattern = rf"^done .*CHECK-{nonce} {machine.removeprefix(VM_PREFIX)} ({SHA})\b"
    while time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        reply = run(BIN / REMOTE, machine, READ, GET_COMMAND, REPLIES)
        match = re.search(pattern, reply, re.MULTILINE)
        if match and (expected is None or match[1] == expected):
            return match[1]
    raise RuntimeError("No verified reply. Inspect the original route before retrying.")


def require_ready(machine):
    data = probe(machine)
    if not data or not data[VERDICT][ADMIT]:
        raise RuntimeError(f"{machine} unavailable or at capacity")


def select_owner():
    for machine in (MINI, SHARED):
        try:
            require_ready(machine)
            return machine
        except (
            RuntimeError,
            subprocess.SubprocessError,
            OSError,
            ValueError,
            KeyError,
        ):
            continue
    raise RuntimeError("No available worker. Retry after capacity recovers.")


def drill():
    query(SCHEMA)
    task = TASK_PREFIX + secrets.token_hex(NONCE_BYTES)
    owner = select_owner()
    claim = query(statement(CLAIM, task, owner))[0]
    print(task, "claimed", claim[OWNER], flush=True)
    sha = report(owner, task)
    run(*GIT_ANCESTOR, sha, FORK_MAIN)
    if not query(statement(SAVE, task, owner, sha=sha)):
        raise RuntimeError("Expired before checkpoint")
    if owner == SHARED:
        if not query(statement(FINISH, task, owner)):
            raise RuntimeError("Fallback could not finish")
        print(task, "initial fallback only, no takeover tested", sha)
        return
    print(task, "checkpoint", sha, "simulating heartbeat loss", flush=True)
    if query(statement(TAKE, task, MINI, sha=sha)):
        raise RuntimeError("Early takeover")
    time.sleep(LEASE_SECONDS)
    require_ready(SHARED)
    takeover = query(statement(TAKE, task, MINI, sha=sha))
    if not takeover or query(statement(FINISH, task, MINI)):
        raise RuntimeError("Ownership check failed")
    print(task, "takeover", SHARED, "stale owner rejected", flush=True)
    report(SHARED, task, sha)
    if not query(statement(FINISH, task, SHARED, takeover[0][GENERATION])):
        raise RuntimeError("Failed to finish")
    print(task, "done", sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(DRILL_OPTION, action="store_true")
    if parser.parse_args().drill:
        drill()
    else:
        print(json.dumps(snapshot()))
