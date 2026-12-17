#!/usr/bin/env bash
# Fixture-only handoff resolution and delivery tests; never reaches a real hc.
set -euo pipefail
# shellcheck source=tests/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
TMP_ROOT=$(fm_test_tmproot fm-lock-holder-handoff)
HANDOFF="$ROOT/bin/fm-lock-holder-handoff.sh"
export HC_FIXTURE="$TMP_ROOT/hc"
mkdir -p "$HC_FIXTURE" "$TMP_ROOT/bin" "$TMP_ROOT/home/state"
export FM_HOME="$TMP_ROOT/home"
export PATH="$TMP_ROOT/bin:$PATH"
cat > "$TMP_ROOT/bin/hc" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$1" >> "$HC_FIXTURE/calls"
case "$1" in
  ls) cat "$HC_FIXTURE/list" ;;
  get) cat "$HC_FIXTURE/$2" ;;
  send)
    [ ! -e "$HC_FIXTURE/send-fail" ] || exit 1
    printf '%s' "$3" > "$HC_FIXTURE/sent"
    ;;
  read) printf '%s\n' 'holder screen' ;;
  *) exit 1 ;;
esac
SH
chmod +x "$TMP_ROOT/bin/hc"

reset_fixture() {
  rm -f "$HC_FIXTURE/sent" "$HC_FIXTURE/send-fail" "$FM_HOME/state/.lock-session" "$FM_HOME/state/.codex-park-session"
  : > "$HC_FIXTURE/calls"
  unset HC_TERMINAL_ID
  printf '42\n' > "$FM_HOME/state/.lock"
  printf 'session-one\n42\n/fixture/rollout\n' > "$FM_HOME/state/.codex-park-session"
  jq -n --arg home "$FM_HOME" '{terminals:[{address:"t1",cwd:$home,state:"live"}]}' > "$HC_FIXTURE/list"
  jq -n --arg home "$FM_HOME" '{address:"t1",cwd:$home,state:"live",pid:100,foreground:{pid:101},status:{app:"codex",state:"done"},labels:{"reopen.session":"session-one"}}' > "$HC_FIXTURE/t1"
}
change_detail() {
  jq "$1" "$HC_FIXTURE/t1" > "$HC_FIXTURE/new"
  mv "$HC_FIXTURE/new" "$HC_FIXTURE/t1"
}
preview() { printf 'Synthetic dispatch brief\n' | bash "$HANDOFF" "$@"; }
refuses() {
  local output
  if output=$(preview "$@" 2>&1); then fail "unexpected success: $output"; fi
  [ ! -e "$HC_FIXTURE/sent" ] || fail 'refusal sent a message'
}
test_session_id() {
  reset_fixture
  assert_contains "$(preview)" 'Target: address=t1 agent=codex session=session-one' 'session identity resolves daemon mismatch'
  [ ! -e "$HC_FIXTURE/sent" ] || fail 'dry run sent'
  pass 'session identity with different PIDs and dry-run isolation'
}
test_foreground_pid() {
  reset_fixture
  change_detail '.foreground.pid=42 | .labels={}'
  assert_contains "$(preview)" 'Target: address=t1' 'foreground PID'
  pass 'foreground PID'
}
test_direct_pid() {
  reset_fixture
  change_detail '.pid=42 | .labels={}'
  assert_contains "$(preview)" 'Target: address=t1' 'direct PID'
  pass 'direct PID'
}
test_zero() {
  reset_fixture
  change_detail '.labels={}'
  local output
  output=$(preview 2>&1) && fail 'zero matches succeeded'
  assert_contains "$output" 'found 0' 'zero match diagnostic'
  assert_contains "$output" 'address=t1' 'candidate listed'
  pass 'zero match candidate diagnostic'
}
test_multiple() {
  reset_fixture
  jq '.terminals += [.terminals[0] | .address="t2"]' "$HC_FIXTURE/list" > "$HC_FIXTURE/new"
  mv "$HC_FIXTURE/new" "$HC_FIXTURE/list"
  jq '.address="t2"' "$HC_FIXTURE/t1" > "$HC_FIXTURE/t2"
  local output
  output=$(preview --send 2>&1) && fail 'multiple matches succeeded'
  assert_contains "$output" 'found 2' 'ambiguity diagnostic'
  [ ! -e "$HC_FIXTURE/sent" ] || fail 'ambiguous send'
  pass 'multiple matches refuse delivery'
}
test_self() {
  reset_fixture
  export HC_TERMINAL_ID=t1
  refuses --send
  pass 'self-target refusal'
}
test_send_failure() {
  reset_fixture
  touch "$HC_FIXTURE/send-fail"
  refuses --send
  if grep -qx read "$HC_FIXTURE/calls"; then fail 'read after failed send'; fi
  pass 'send failure propagates without retry or readback'
}
test_send() {
  reset_fixture
  change_detail '.status.state="working"'
  local output
  output=$(preview --send)
  assert_contains "$output" 'Holder: working' 'working status'
  assert_contains "$output" 'queueing' 'queue explanation'
  assert_contains "$output" 'holder screen' 'readback'
  assert_equals $'Dispatch request handed over from another session.\nSynthetic dispatch brief' "$(cat "$HC_FIXTURE/sent")" 'fixed header and brief'
  pass 'explicit send queues working holder and reads back'
}
test_stale_sidecar() {
  reset_fixture
  printf 'session-one\n43\n/fixture/rollout\n' > "$FM_HOME/state/.codex-park-session"
  refuses
  pass 'stale Codex PID binding refused'
}
test_empty_session() {
  reset_fixture
  printf '\n42\n/fixture/rollout\n' > "$FM_HOME/state/.codex-park-session"
  change_detail '.labels={"reopen.session":""}'
  refuses
  pass 'empty session cannot match'
}
test_claude() {
  reset_fixture
  printf 'claude-session\n' > "$FM_HOME/state/.lock-session"
  change_detail '.status.app="claude-code" | .labels["reopen.session"]="claude-session"'
  assert_contains "$(preview)" 'agent=claude-code session=claude-session' 'trusted Claude sidecar'
  rm "$FM_HOME/state/.lock-session"
  ln -s "$FM_HOME/state/.codex-park-session" "$FM_HOME/state/.lock-session"
  refuses
  pass 'Claude sidecar and symlink refusal'
}
test_scope() {
  reset_fixture
  jq '.terminals += [{address:"remote/t2",cwd:.terminals[0].cwd,state:"live"},{address:"t3",cwd:"/other/home",state:"live"},{address:"t4",cwd:.terminals[0].cwd,state:"finished"}]' "$HC_FIXTURE/list" > "$HC_FIXTURE/new"
  mv "$HC_FIXTURE/new" "$HC_FIXTURE/list"
  preview >/dev/null
  assert_equals 1 "$(grep -c '^get$' "$HC_FIXTURE/calls")" 'only local live home inspected'
  pass 'remote, other-home and finished terminals excluded'
}
test_file() {
  reset_fixture
  printf 'File dispatch' > "$TMP_ROOT/brief"
  assert_contains "$(bash "$HANDOFF" "$TMP_ROOT/brief")" 'File dispatch' 'file input'
  pass 'file input'
}
fm_test_run test_session_id test_foreground_pid test_direct_pid test_zero test_multiple test_self test_send_failure test_send test_stale_sidecar test_empty_session test_claude test_scope test_file
