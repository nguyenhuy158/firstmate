#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
app_name=Firstmate
bundle_id=io.github.firstmate.fleet
bundle="${HOME}/Applications/${app_name}.app"
contents="$bundle/Contents"
plist="$contents/Info.plist"
icon=icon.icns
resources="$contents/Resources"
target_dir="${CARGO_TARGET_DIR:-$HOME/Library/Caches/Firstmate/cargo}"
binary=firstmate-desktop
tool_path="$HOME/.local/share/mise/shims:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [[ -e "$bundle" || -L "$bundle" ]]; then
  [[ ! -L "$bundle" && $(plutil -extract CFBundleIdentifier raw "$plist") == "$bundle_id" ]] || exit 1
fi
mise exec -- cargo build --release --locked --target-dir "$target_dir"
mkdir -p "$contents/MacOS" "$resources"
install -m 644 "icons/$icon" "$resources/$icon"
install -m 755 "$target_dir/release/$binary" "$contents/MacOS/$app_name"
plutil -create xml1 "$plist"
plutil -insert CFBundleIdentifier -string "$bundle_id" "$plist"
plutil -insert CFBundleExecutable -string "$app_name" "$plist"
plutil -insert CFBundleIconFile -string "$icon" "$plist"
plutil -insert CFBundleName -string "$app_name" "$plist"
plutil -insert CFBundlePackageType -string APPL "$plist"
plutil -insert LSEnvironment -dictionary "$plist"
plutil -insert LSEnvironment.PATH -string "$tool_path" "$plist"
codesign --force --sign - "$bundle"
codesign --verify "$bundle"
printf '%s\n' "$bundle"
