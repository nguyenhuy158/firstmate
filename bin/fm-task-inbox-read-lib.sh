#!/usr/bin/env bash

fm_task_inbox_dir() {
  printf '%s/%s.inbox' "$1" "$2"
}

fm_task_inbox_handled_dir() {
  printf '%s/%s.inbox/handled' "$1" "$2"
}

fm_task_inbox_seq_of() {
  local n=${1%.msg}
  [ "$n" != "$1" ] || return 1
  case "$n" in ''|*[!0-9]*) return 1 ;; esac
  printf '%s' "$((10#$n))"
}

fm_task_inbox_is_fire_and_forget() {
  local rec=$1
  if [ ! -f "$rec" ]; then
    rec="${rec%/*}/handled/${rec##*/}"
    [ -f "$rec" ] || return 1
  fi
  awk '
    $0 == "--" { exit }
    $0 == "delivery=fire-and-forget" { found=1 }
    END { exit(found ? 0 : 1) }
  ' "$rec"
}
