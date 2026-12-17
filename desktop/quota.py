from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import hosts

PROVIDERS = ("claude", "codex")
TOOL = (
    "quota-axi",
    "--full",
    "--json",
    "--no-credential-refresh",
    "--max-age",
    "5m",
    "--provider",
)
HELPER = "fm-remote-quota.sh"
TIMEOUT = 10
MAX_AGE = 15 * 60
MAX_PERCENT = 100
PROVIDER = "provider"
ROWS = "providers"
STATE = "state"
STATUS = "status"
CHECKED = "checked"
RESET = "reset"
GROUP = "group"
REMAINING = "remaining"
CURRENT = "fresh"
STALE = "stale"
UNKNOWN = "unavailable"
EXHAUSTED = "exhausted"
SIGN_IN = "login"
UNSUPPORTED = "unsupported"
STATES = {CURRENT, STALE, UNKNOWN, EXHAUSTED, SIGN_IN, UNSUPPORTED}
LOGIN = "auth_required"
NOT_SETUP = "notSetUp"
AUTH = "authStatus"
UNUSABLE = "unusable"
REFRESH = "refreshedAt"
SEMANTICS = "quotaSemantics"
SCOPES = "effectiveAvailability"
SCOPE = "scope"
ALL = "all_models"
KNOWN = "known"
PERCENT = "effectivePercentRemaining"
LIMITING = "limitingWindowIds"
BOUNDS = "boundedBy"
WINDOWS = "windows"
ID = "id"
RESETS = "resetsAt"
ACCOUNT = "account"
IDENTITY = "identityStatus"
UNVERIFIED = "unverified"
ACCOUNT_ID = "accountId"
DIGEST = re.compile("[0-9a-f]{64}")
HOME = "FM_HOME"
MARKER = ".fm-secondmate-home"
CLOCK = "%H:%M %d/%m"
UTC = "+00:00"
ZULU = "Z"


def epoch(text):
    if isinstance(text, str):
        try:
            stamp = datetime.fromisoformat(text.replace(ZULU, UTC))
            if stamp.tzinfo:
                return int(stamp.timestamp())
        except (ValueError, OverflowError, OSError):
            pass
    return 0


def valid_percent(number):
    return type(number) in (float, int) and 0 <= number <= MAX_PERCENT


def parse(provider, row):
    state = row[STATE]
    account = row.get(ACCOUNT) or {}
    identifier = account.get(ACCOUNT_ID)
    group = ""
    if (
        isinstance(identifier, str)
        and identifier
        and account.get(IDENTITY) != UNVERIFIED
    ):
        group = sha256((provider + identifier).encode()).hexdigest()
    checked = epoch(state.get(REFRESH))
    info = dict(provider=provider, checked=checked, group=group, status=UNKNOWN)
    if (
        row.get(NOT_SETUP)
        or state.get(AUTH) == UNUSABLE
        or (state.get(STATUS) == LOGIN and not state.get(AUTH))
    ):
        info[STATUS] = SIGN_IN
    elif state.get(STALE) or state.get(STATUS) == STALE:
        info[STATUS] = STALE
    elif state.get(STATUS) == CURRENT:
        items = row.get(SEMANTICS, {}).get(SCOPES, [])
        reading = next(
            (s for s in items if s.get(SCOPE) == ALL and s.get(STATUS) == KNOWN), {}
        )
        percent = reading.get(PERCENT)
        if valid_percent(percent):
            info[STATUS] = EXHAUSTED if percent == 0 else CURRENT
            info[REMAINING] = percent
            limits = reading.get(LIMITING) or reading.get(BOUNDS) or []
            resets = [
                epoch(w.get(RESETS))
                for w in row.get(WINDOWS, [])
                if w.get(ID) in limits
            ]
            info[RESET] = min((r for r in resets if r > 0), default=0)
    return info


def local(provider):
    fallback = dict(provider=provider, status=UNKNOWN)
    try:
        raw = subprocess.run(
            [*TOOL, provider],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT,
            check=True,
        ).stdout
        rows = json.loads(raw)[ROWS]
        return [
            parse(provider, row) for row in rows if row.get(PROVIDER) == provider
        ] or [fallback]
    except FileNotFoundError:
        fallback[STATUS] = UNSUPPORTED
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
    ):
        pass
    return [fallback]


def read():
    with ThreadPoolExecutor(max_workers=len(PROVIDERS)) as pool:
        return [row for group in pool.map(local, PROVIDERS) for row in group]


def normalize(rows):
    output = []
    groups = set()
    now = int(time.time())
    for row in rows:
        provider = row[PROVIDER]
        status = row[STATUS]
        if provider not in PROVIDERS or status not in STATES:
            continue
        group = row.get(GROUP, "")
        if not DIGEST.fullmatch(group):
            group = ""
        if group and (provider, group) in groups:
            continue
        groups.add((provider, group))
        checked = row.get(CHECKED, 0)
        reset = row.get(RESET, 0)
        remaining = row.get(REMAINING)
        if status in (CURRENT, EXHAUSTED):
            if not valid_percent(remaining):
                status = UNKNOWN
            elif (
                not checked
                or not 0 <= now - checked <= MAX_AGE
                or (reset and reset <= now)
            ):
                status = STALE
            else:
                status = EXHAUSTED if remaining == 0 else CURRENT
        output.append(
            dict(
                provider=provider,
                status=status,
                group=group,
                checked=checked,
                remaining=remaining if status in (CURRENT, EXHAUSTED) else None,
                observed=datetime.fromtimestamp(checked).strftime(CLOCK)
                if checked
                else "",
                reset=datetime.fromtimestamp(reset).strftime(CLOCK) if reset else "",
            )
        )
    return output


def collect(machine, run, bin_dir):
    try:
        rows = (
            read()
            if machine == hosts.PRIMARY
            else json.loads(run(bin_dir / hosts.REMOTE, machine, HELPER, machine))
        )
        return normalize(rows)
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
        OverflowError,
        TypeError,
        AttributeError,
    ):
        return [dict(provider=provider, status=UNKNOWN) for provider in PROVIDERS]


if __name__ == "__main__":
    marker = Path(os.environ[HOME]) / MARKER
    (machine,) = sys.argv[1:]
    if (
        not hosts.IDENTIFIER.fullmatch(machine)
        or marker.is_symlink()
        or marker.read_text().strip() != machine
    ):
        raise SystemExit("Worker mismatch")
    print(json.dumps(read()))
