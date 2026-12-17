import http.server
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
import tomllib
import queue
import signal

root, lab = map(Path, sys.argv[1:])
lab.mkdir()
version = subprocess.check_output(["codex", "--version"], text=True).strip()
adapter = root / "bin/fm-codex-lifecycle.py"


def check(mode):
    case = lab / mode
    case.mkdir()
    for directory in ("home", "codex", "project", "state"):
        (case / directory).mkdir()
    release = threading.Event()
    requested = threading.Event()

    class Responses(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requested.set()
            if not release.wait(60):
                return
            if mode == "failed":
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"fixture failure","type":"invalid_request_error"}}')
                return
            message = {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
                       "phase": "final_answer", "content": [{"type": "output_text", "text": "fixture complete", "annotations": []}]}
            events = [
                {"type": "response.created", "response": {"id": "resp_fixture", "status": "in_progress", "output": []}},
                {"type": "response.output_item.added", "output_index": 0, "item": {**message, "status": "in_progress", "content": []}},
                {"type": "response.output_item.done", "output_index": 0, "item": message},
                {"type": "response.completed", "response": {"id": "resp_fixture", "status": "completed", "output": [message],
                 "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}},
            ]
            data = "".join("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n" for event in events).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Responses)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    config = case / "codex/config.toml"
    config.write_text(f'''model="fixture"
model_provider="fixture"
[model_providers.fixture]
name="Loopback lifecycle fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
requires_openai_auth=false
[features]
hooks=true
shell_snapshot=false
[analytics]
enabled=false
[tui]
screen_reader_detection_done=true
[tui.model_availability_nux]
"gpt-6.1-sol"=1
[projects.{json.dumps(str(case / 'project'))}]
trust_level="trusted"
''')
    foreign = case / "codex/hooks.json"
    foreign.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command":
        shlex.join(["touch", str(case / "foreign-ran")])}]}]}}))
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update(HOME=str(case / "home"), CODEX_HOME=str(case / "codex"), HEADLESS_AGENT_RUN="1",
               OTEL_SDK_DISABLED="true", DISABLE_AUTOUPDATER="1", SHELL="/bin/sh")
    state = str(case / "state")
    gen = subprocess.check_output(["bash", str(root / "bin/fm-busy-event.sh"), "arm", state, "fixture"], text=True).strip()
    refused = subprocess.run([sys.executable, str(adapter), "prepare", state, "fixture", gen,
                              str(case / "project")], env=env, capture_output=True)
    assert refused.returncode != 0, "unreviewed foreign hook was silently approved"
    probe = subprocess.Popen(["codex", "app-server", "--stdio"], cwd=case / "project", env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, start_new_session=True)
    messages = queue.Queue()

    def read_probe():
        for line in probe.stdout:
            messages.put(json.loads(line))

    threading.Thread(target=read_probe, daemon=True).start()
    try:
        for number, method, params in [
            (1, "initialize", {"clientInfo": {"name": "fixture", "version": "1"}, "capabilities": {"experimentalApi": True}}),
            (2, "hooks/list", {"cwds": [str(case / "project")]})]:
            probe.stdin.write(json.dumps({"id": number, "method": method, "params": params}) + "\n")
            probe.stdin.flush()
            while True:
                response = messages.get(timeout=20)
                if response.get("id") == number:
                    assert "error" not in response
                    break
        fixture_hooks = [hook for entry in response["result"]["data"] for hook in entry["hooks"]]
        assert len(fixture_hooks) == 1 and fixture_hooks[0]["sourcePath"] == str(foreign)
        hook = fixture_hooks[0]
        with config.open("a") as config_file:
            config_file.write("\n[hooks.state." + json.dumps(hook["key"]) + "]\ntrusted_hash=" + json.dumps(hook["currentHash"]) + "\n")
    finally:
        os.killpg(probe.pid, signal.SIGTERM)
        try:
            probe.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(probe.pid, signal.SIGKILL)
            probe.wait()
    before = tomllib.loads(config.read_text())
    foreign_before = foreign.read_bytes()
    flags = subprocess.check_output([sys.executable, str(adapter), "prepare", state, "fixture", gen,
                                    str(case / "project")], env=env, text=True)
    command = ["codex", "--no-daemon", "--no-alt-screen", "--sandbox", "read-only", "--ask-for-approval", "never",
               *shlex.split(flags), "Return fixture complete without tools."]
    launcher = case / "run.sh"
    launcher.write_text("#!/bin/sh\nexec " + shlex.join(["env", "-i", *[key + "=" + value for key, value in env.items()], *command]) + "\n")
    socket = str(case / "socket")

    def tmux(*args):
        return subprocess.run(["tmux", "-S", socket, *args], check=True, capture_output=True, text=True)

    def classify():
        return subprocess.check_output(["bash", "-c", '. "$1"; fm_busy_classify hc fixture codex fixture "$2"',
                                        "fixture", str(root / "bin/fm-busy-lib.sh"), state], text=True).strip()

    def wait_for(verdict):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if classify() == verdict:
                return
            time.sleep(0.1)
        raise AssertionError(f"{version}: {mode} expected {verdict}, got {classify()}")

    try:
        tmux("-f", "/dev/null", "new-session", "-d", "-s", "fixture", "-x", "120", "-y", "40",
             "-c", str(case / "project"), "sh", str(launcher))
        assert requested.wait(40), f"{version}: fixture request did not arrive"
        wait_for("busy codex-hook")
        if mode == "interrupted":
            tmux("send-keys", "-t", "fixture", "Escape")
            wait_for("unknown codex-hook")
        release.set()
        if mode == "completed":
            wait_for("idle codex-hook")
        else:
            wait_for("unknown codex-hook")
        assert not (case / "foreign-ran").exists(), "unrelated hook ran"
        after = tomllib.loads(config.read_text())
        benign_ui_paths = (("tui", "screen_reader_detection_done"), ("tui", "model_availability_nux", "gpt-6.1-sol"))
        for path in benign_ui_paths:
            previous, current = before, after
            for key in path[:-1]:
                previous = previous.get(key, {})
                current = current.get(key, {})
            if previous.get(path[-1]) != current.get(path[-1]):
                print("benign native UI persistence: " + ".".join(path), flush=True)
            previous.pop(path[-1], None)
            current.pop(path[-1], None)
        assert after == before, "hook, trust, permission or other configuration changed"
        assert foreign.read_bytes() == foreign_before, "foreign hook definition changed"
        print(f"ok - {version}: isolated TUI {mode}: busy -> {classify()}; unrelated hooks disabled, operator config unchanged", flush=True)
    finally:
        release.set()
        subprocess.run(["tmux", "-S", socket, "kill-server"], capture_output=True)
        server.shutdown()
        server.server_close()
        server_thread.join()


for mode in ("completed", "interrupted", "failed"):
    check(mode)
