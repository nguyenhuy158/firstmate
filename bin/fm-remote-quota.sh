#!/usr/bin/env bash
set -eu
root=${FM_ROOT_OVERRIDE:?}
script=desktop/quota.py
exec python3 -I -B "$root/$script" "$@"
