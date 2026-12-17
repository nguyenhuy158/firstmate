#!/usr/bin/env bash
set -eu
root=${FM_ROOT_OVERRIDE:?}
script=desktop/slots.py
remote=--worker
exec python3 -I -B "$root/$script" "$remote" "$@"
