import json
from pathlib import Path
import subprocess
import sys

root, lab = map(Path, sys.argv[1:])
lab.mkdir()
writer = root / "bin/fm-busy-event.sh"
adapter = root / "bin/fm-codex-lifecycle.py"
task = "fixture"
state = str(lab)


def arm():
    return subprocess.check_output(["bash", str(writer), "arm", state, task], text=True).strip()


def event(name, **fields):
    payload = {"hook_event_name": name, "cwd": state, "session_id": "fixture-session",
               "turn_id": "fixture-turn", "source": "startup", "stop_hook_active": False,
               "status": "completed", "error": None, **fields}
    return subprocess.run([sys.executable, str(adapter), "event", state, task, gen, state],
                          input=json.dumps(payload), text=True, capture_output=True)


def expect(verdict):
    actual = subprocess.check_output(["bash", "-c", '. "$1"; fm_busy_classify hc fixture codex "$2" "$3"',
                                      "fixture", str(root / "bin/fm-busy-lib.sh"), task, state], text=True).strip()
    assert actual.split()[0] == verdict, (actual, verdict)


def begin():
    global gen
    gen = arm()
    assert event("SessionStart").returncode == 0
    expect("unknown")
    assert event("UserPromptSubmit").returncode == 0
    expect("busy")


def complete():
    assert event("PreModelRequest").returncode == 0
    assert event("PostModelRequest").returncode == 0
    assert event("Stop").returncode == 0
    expect("idle")


expect("unknown")
begin()
complete()
assert "fixture-session" not in (lab / (task + ".codex-lifecycle")).read_text()
assert "fixture-turn" not in (lab / (task + ".codex-lifecycle")).read_text()
print("ok - Codex lifecycle binds successful Stop to generation, session and turn without raw identities")

for name, fields in [("Stop", {}), ("Interrupt", {}), ("SessionEnd", {}),
                     ("PostModelRequest", {"status": "failed", "error": "fixture"}),
                     ("Stop", {"session_id": "foreign-session"}),
                     ("SessionStart", {"session_id": "foreign-session"}),
                     ("Stop", {"turn_id": "older-turn"}),
                     ("Stop", {"cwd": str(root)}),
                     ("Stop", {"cwd": None}),
                     ("Stop", {"stop_hook_active": True})]:
    begin()
    if fields or name != "Stop":
        event("PreModelRequest")
        event("PostModelRequest")
    event(name, **fields)
    expect("unknown")
    event("Stop")
    expect("unknown")
print("ok - missing completion, interruption, failure, foreign identity and continuation never become idle")

begin()
event("PreModelRequest")
event("PostModelRequest")
event("PreModelRequest")
event("Stop")
expect("unknown")
begin()
complete()
binding = lab / (task + ".codex-lifecycle")
data = json.loads(binding.read_text())
data["ts"] = 1
binding.write_text(json.dumps(data))
expect("unknown")
begin()
complete()
old_gen = gen
gen = arm()
expect("unknown")
stale = subprocess.run([sys.executable, str(adapter), "event", state, task, old_gen, state],
                       input=json.dumps({"hook_event_name": "Stop"}), text=True, capture_output=True)
assert stale.returncode != 0
expect("unknown")
print("ok - unfinished model request, expired idle and replaced generations fail closed")

begin()
complete()
subprocess.run([sys.executable, str(adapter), "event", state, task, gen, state],
               input="{", text=True, capture_output=True)
expect("unknown")
begin()
complete()
subprocess.run([sys.executable, str(adapter), "event", state, task, gen, state],
               input=json.dumps({"session_id": ["invalid-shape"]}), text=True, capture_output=True)
expect("unknown")
begin()
complete()
subprocess.run(["bash", str(writer), "apply", state, task, "idle", "--gen", gen,
                "--source", "fm-recovery", "--event", "fixture"], check=True)
expect("unknown")
binding.unlink()
expect("unknown")
print("ok - malformed payload, unrelated writer and missing binding cannot provide idle evidence")
