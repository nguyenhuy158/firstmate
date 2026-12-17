#!/usr/bin/env bash

fm_task_inbox_dir() {
  printf '%s/%s.inbox' "$1" "$2"
}

fm_task_inbox_handled_dir() {
  printf '%s/%s.inbox/handled' "$1" "$2"
}
