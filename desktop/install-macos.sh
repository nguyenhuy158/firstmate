#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
app_name=Firstmate
bundle_id=io.github.firstmate.fleet
applications="${FM_APP_DIR:-$HOME/Applications}"
bundle="$applications/$app_name.app"
version=$(awk -F '"' '/^version = / {print $2; exit}' Cargo.toml)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
contents="$bundle/Contents"
plist="$contents/Info.plist"
icon=icon.icns
resources="$contents/Resources"
if [[ -z "${CARGO_TARGET_DIR:-}" ]]; then
  mise exec -- python3 -B -c 'import storage; storage.directory(storage.ROOT)'
fi
data_root="$HOME/.config/firstmate"
target_dir="${CARGO_TARGET_DIR:-$data_root/build/cargo}"
binary=firstmate-desktop
if [[ -e "$bundle" || -L "$bundle" ]]; then
  [[ ! -L "$bundle" && $(plutil -extract CFBundleIdentifier raw "$plist") == "$bundle_id" ]] || exit 1
fi
export RUSTFLAGS="${RUSTFLAGS:-} --remap-path-prefix=$HOME=/build"
mise exec -- cargo build --release --locked --target-dir "$target_dir"
mkdir -p "$contents/MacOS" "$resources"
install -m 644 dispatch.py fleet.py hosts.py healthcheck.py slots.py maintenance.py quota.py projects.py pr_badges.py pr_merge.py pr_reader.py reviews.py task_journal.py tasks.py storage.py updater.py "$resources/"
install -m 644 "icons/$icon" "$resources/$icon"
install -m 755 "$target_dir/release/$binary" "$contents/MacOS/$app_name"
plutil -create xml1 "$plist"
plutil -insert CFBundleIdentifier -string "$bundle_id" "$plist"
plutil -insert CFBundleExecutable -string "$app_name" "$plist"
plutil -insert CFBundleIconFile -string "$icon" "$plist"
plutil -insert CFBundleShortVersionString -string "$version" "$plist"
plutil -insert CFBundleVersion -string "$version" "$plist"
plutil -insert CFBundleName -string "$app_name" "$plist"
plutil -insert CFBundlePackageType -string APPL "$plist"
codesign --force --sign - "$bundle"
codesign --verify "$bundle"
printf '%s\n' "$bundle"
