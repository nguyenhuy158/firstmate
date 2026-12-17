#!/usr/bin/env bash
# Resolve the local session-lock holder and preview a dispatch handoff.
# Usage: fm-lock-holder-handoff.sh [--send] [FILE|-]
# Reads the brief from FILE or stdin. Only --send delivers it through hc send;
# the default prints the target and exact message without changing fleet state.
# FM_HOME defaults to this repository root and must be a local home directory.
# Requires hc and jq. Reads line 1 of state/.lock, the PID-bound Codex record
# state/.codex-park-session (session, PID, rollout path), and Claude's trusted
# state/.lock-session through fm-session-lock-lib.sh's read-only reader.
# Live hc terminals must have this exact cwd and a local address. Each is
# inspected with hc get; foreground PID, terminal PID, or a matching nonempty
# harness session label proves identity. Exactly one match is required.
# HC_TERMINAL_ID self-targets, unreadable candidates, and ambiguity fail closed.
# Sending reports idle/working first; hc queues delivery to a working holder.
# A failed send exits nonzero without retry. After success hc read prints the
# last 20 lines; a failed read reports delivery succeeded but readback failed.
# This never acquires a lock, wakes a fleet, spawns, or dispatches work itself.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
FM_HOME=${FM_HOME:-$(cd "$SCRIPT_DIR/.." && pwd)}
readonly STATE_DIR="$FM_HOME/state"
readonly LOCK_FILE="$STATE_DIR/.lock"
readonly CODEX_SESSION_FILE="$STATE_DIR/.codex-park-session"
readonly SESSION_LABEL='reopen.session'
readonly SEND_FLAG='--send' HELP_FLAG='--help' STDIN_FILE='-'
readonly LIVE_STATE='live' WORKING_STATE='working' IDLE_STATE='idle' DONE_STATE='done'
readonly CODEX_APP='codex' CLAUDE_APP='claude' CLAUDE_CODE_APP='claude-code'
readonly MESSAGE_HEADER='Dispatch request handed over from another session.'
readonly READBACK_LINES=20
readonly LOCAL_ADDRESS_RE='^t[[:alnum:]]+$'
readonly SESSION_ID_RE='^[[:alnum:]_-]+$'

# shellcheck source=bin/fm-session-lock-lib.sh
. "$SCRIPT_DIR/fm-session-lock-lib.sh"

fail() { printf 'error: %s\n' "$*" >&2; exit 1; }
usage() { awk 'NR == 1 {next} /^#/ {sub(/^# ?/, ""); print; next} {exit}' "${BASH_SOURCE[0]}"; }
regular_file() { [ -f "$1" ] && [ ! -L "$1" ]; }

send=0
input=$STDIN_FILE
input_set=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    "$SEND_FLAG") send=1 ;;
    "$HELP_FLAG"|-h) usage; exit 0 ;;
    "$STDIN_FILE") [ "$input_set" -eq 0 ] || fail 'only one input is allowed'; input=$1; input_set=1 ;;
    -*) fail "unknown option: $1" ;;
    *) [ "$input_set" -eq 0 ] || fail 'only one input is allowed'; input=$1; input_set=1 ;;
  esac
  shift
done
[ -d "$FM_HOME" ] || fail 'FM_HOME must name a local directory'
regular_file "$LOCK_FILE" || fail 'lock must be a regular, non-symlink file'
lock_pid=$(head -n 1 "$LOCK_FILE")
[[ "$lock_pid" =~ ^[1-9][0-9]*$ ]] || fail 'lock PID is not a positive local PID'
if [ "$input" = "$STDIN_FILE" ]; then brief=$(cat); else brief=$(cat -- "$input"); fi
[ -n "$brief" ] || fail 'dispatch brief is empty'
message=$(printf '%s\n%s' "$MESSAGE_HEADER" "$brief")
codex_session=
if regular_file "$CODEX_SESSION_FILE"; then
  recorded_pid=$(awk 'NR == 2 {print; exit}' "$CODEX_SESSION_FILE")
  if [ "$recorded_pid" = "$lock_pid" ]; then
    codex_session=$(head -n 1 "$CODEX_SESSION_FILE")
    [[ "$codex_session" =~ $SESSION_ID_RE ]] || codex_session=
  fi
fi
claude_session=$(fm_session_lock_recorded_session_id "$STATE_DIR" || true)
[[ "$claude_session" =~ $SESSION_ID_RE ]] || claude_session=
listing=$(hc ls --json) || fail 'hc ls failed'
addresses=$(jq -er --arg home "$FM_HOME" --arg live "$LIVE_STATE" \
  '.terminals | if type != "array" then error("missing terminals") else . end | map(select(.cwd == $home and .state == $live)) | map(.address) | unique | .[]?' <<< "$listing") || {
  if ! jq -e '.terminals | type == "array"' >/dev/null <<< "$listing"; then fail 'invalid hc inventory'; fi
  addresses=
}
match_count=0
candidates=
target=
while IFS= read -r address; do
  [ -n "$address" ] || continue
  [[ "$address" =~ $LOCAL_ADDRESS_RE ]] || continue
  detail=$(hc get "$address" --json) || fail "cannot inspect candidate $address"
  jq -e --arg home "$FM_HOME" --arg live "$LIVE_STATE" --arg address "$address" \
    '.cwd == $home and .state == $live and .address == $address' >/dev/null <<< "$detail" || fail "candidate changed: $address"
  app=$(jq -r '.status.app // .foreground.name // "unknown"' <<< "$detail")
  session=$(jq -r --arg key "$SESSION_LABEL" '.labels[$key] // ""' <<< "$detail")
  expected_session=
  case "$app" in
    "$CODEX_APP") expected_session=$codex_session ;;
    "$CLAUDE_APP"|"$CLAUDE_CODE_APP") expected_session=$claude_session ;;
  esac
  candidates+=$(printf '\n  address=%s agent=%s session=%s' "$address" "$app" "${session:-none}")
  if jq -e --arg pid "$lock_pid" '.foreground.pid | tostring == $pid' >/dev/null <<< "$detail" \
    || jq -e --arg pid "$lock_pid" '.pid | tostring == $pid' >/dev/null <<< "$detail" \
    || { [ -n "$expected_session" ] && [ "$session" = "$expected_session" ]; }; then
    match_count=$((match_count + 1))
    target=$address
    target_app=$app
    target_session=$session
    target_status=$(jq -r '.status.state // "unknown"' <<< "$detail")
  fi
done <<< "$addresses"
if [ "$match_count" -ne 1 ]; then
  printf 'Candidates:%s\n' "${candidates:- none}" >&2
  fail "expected exactly one holder, found $match_count"
fi
[ "$target" != "${HC_TERMINAL_ID:-}" ] || fail 'refusing self-target HC_TERMINAL_ID'
case "$target_status" in
  "$WORKING_STATE") activity=$WORKING_STATE ;;
  "$IDLE_STATE"|"$DONE_STATE") activity=$IDLE_STATE ;;
  *) fail "holder activity is unknown: $target_status" ;;
esac
printf 'Target: address=%s agent=%s session=%s\nHolder: %s\n' "$target" "$target_app" "${target_session:-none}" "$activity"
if [ "$activity" = "$WORKING_STATE" ]; then
  printf '%s\n' 'A working holder receives the request through hc queueing; delivery is not dispatch completion.'
fi
printf 'Message:\n%s\n' "$message"
[ "$send" -eq 1 ] || { printf '%s\n' 'Dry run: nothing sent.'; exit 0; }
[ "$(head -n 1 "$LOCK_FILE")" = "$lock_pid" ] || fail 'lock holder changed before send'
hc send "$target" "$message" || fail 'hc send failed; not retried'
readback=$(hc read "$target") || fail 'sent successfully, but hc read failed; do not resend'
printf '%s\n' "$readback" | tail -n "$READBACK_LINES"
