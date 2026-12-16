#!/usr/bin/env bash
# Strict no-emit production-consumer checks against public Pi 1.1.0 and 1.2.0,
# plus the read guard's real SDK event/abort regression on Linux.
# FM_PI_TYPES_ARTIFACT_DIR optionally retains the verified temporary lockfiles.
set -eu

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

for tool in node pnpm; do
  command -v "$tool" >/dev/null 2>&1 || {
    echo "not ok - Pi extension typecheck prerequisite not found: $tool" >&2
    exit 1
  }
done

DEPENDENCY_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/fm-pi-primary-types.XXXXXX")
trap 'rm -rf "$DEPENDENCY_ROOT"' EXIT

readonly REQUIRED_PNPM=10.26.2
pnpm_version=$(pnpm --version)
printf 'Pi production-consumer typechecks: pnpm %s\n' "$pnpm_version"
if [ "$pnpm_version" != "$REQUIRED_PNPM" ]; then
  echo "Expected pnpm $REQUIRED_PNPM, found $pnpm_version" >&2
  exit 1
fi
result=0
for version in 1.1.0 1.2.0; do
TMP_ROOT="$DEPENDENCY_ROOT/sdk-$version"
mkdir -p "$TMP_ROOT/lib"
cp "$ROOT/.pi/extensions/fm-branch-supervision.ts" "$TMP_ROOT/fm-branch-supervision.ts"
cp "$ROOT/.pi/extensions/fm-calm.ts" "$TMP_ROOT/fm-calm.ts"
cp "$ROOT/.pi/extensions/fm-primary-pi-watch.ts" "$TMP_ROOT/fm-primary-pi-watch.ts"
cp "$ROOT/.pi/extensions/fm-primary-turnend-guard.ts" "$TMP_ROOT/fm-primary-turnend-guard.ts"
cp "$ROOT/.pi/extensions/fm-primary-read-repetition.ts" "$TMP_ROOT/fm-primary-read-repetition.ts"
cp "$ROOT/.pi/extensions/lib/fm-primary-read-repetition-policy.ts" "$TMP_ROOT/lib/fm-primary-read-repetition-policy.ts"
cp "$ROOT/.pi/extensions/lib/fm-branch-dispatch.ts" "$TMP_ROOT/lib/fm-branch-dispatch.ts"
cp "$ROOT/.pi/extensions/lib/fm-native-contract.ts" "$TMP_ROOT/lib/fm-native-contract.ts"
cp "$ROOT/.pi/extensions/lib/fm-async-exec.ts" "$TMP_ROOT/lib/fm-async-exec.ts"
cp "$ROOT/.pi/extensions/lib/fm-branch-model-picker.ts" "$TMP_ROOT/lib/fm-branch-model-picker.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-assistant-layout.ts" "$TMP_ROOT/lib/fm-calm-assistant-layout.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-preservation.ts" "$TMP_ROOT/lib/fm-calm-preservation.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-operational-user-layout.ts" "$TMP_ROOT/lib/fm-calm-operational-user-layout.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-pending-operational-layout.ts" "$TMP_ROOT/lib/fm-calm-pending-operational-layout.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-visibility.ts" "$TMP_ROOT/lib/fm-calm-visibility.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-working-ship.ts" "$TMP_ROOT/lib/fm-calm-working-ship.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-working-ship-sprite.ts" "$TMP_ROOT/lib/fm-calm-working-ship-sprite.ts"
cp "$ROOT/.pi/extensions/lib/fm-calm-working-spaceship.ts" "$TMP_ROOT/lib/fm-calm-working-spaceship.ts"
cp "$ROOT/.pi/extensions/lib/fm-operational-input.ts" "$TMP_ROOT/lib/fm-operational-input.ts"
node - "$TMP_ROOT" "$version" <<'JS'
const { writeFileSync } = require("node:fs");
// Each SDK's packages must stay on its own version. Their public ^ ranges
// otherwise let a 1.1.0 matrix silently exercise the latest 1.x agent core.
const siblings = ["chord", "pi-ai", "pi-mcp", "pi-tui", "pi-codemode", "pi-agent-core", "pi-telemetry"];
writeFileSync(`${process.argv[2]}/package.json`, JSON.stringify({ type: "module",
  pnpm: { overrides: Object.fromEntries(siblings.map((name) => [`@earendil-works/${name}`, process.argv[3]])) },
}));
JS
cat > "$TMP_ROOT/tsconfig.json" <<'JSON'
{
  "compilerOptions": {
    "allowImportingTsExtensions": true,
    "module": "NodeNext",
    "moduleResolution": "NodeNext",
    "noEmit": true,
    "skipLibCheck": true,
    "strict": true,
    "target": "ES2022",
    "types": ["node"]
  },
  "include": ["*.ts", "lib/*.ts"]
}
JSON

(cd "$TMP_ROOT" && pnpm add --ignore-scripts --save-exact \
  "@earendil-works/pi-coding-agent@$version" \
  "@earendil-works/pi-ai@$version" \
  "@earendil-works/pi-tui@$version" \
  typebox@1.3.27 @types/node@22.19.19 typescript@5.9.3 yaml@2.8.3)

node - "$TMP_ROOT" "$version" <<'JS'
const { readFileSync } = require("node:fs");
const root = process.argv[2];
const { parse } = require(`${root}/node_modules/yaml`);
const lockfile = "pnpm-lock.yaml";
const lock = parse(readFileSync(`${root}/${lockfile}`, "utf8"));
const dependencies = JSON.parse(readFileSync(`${root}/package.json`, "utf8")).dependencies;
const packages = {};
for (const [name, expected] of Object.entries(dependencies)) {
  const entry = lock.packages[`${name}@${expected}`];
  const pinned = lock.importers["."].dependencies[name];
  const installed = JSON.parse(readFileSync(`${root}/node_modules/${name}/package.json`, "utf8"));
  if (installed.version !== expected || pinned.version.split("(")[0] !== expected || !entry?.resolution?.integrity) {
    throw new Error(`Unexpected package provenance for ${name}`);
  }
  packages[name] = { version: installed.version, integrity: entry.resolution.integrity };
}
const sdkScope = "@earendil-works/";
for (const id of Object.keys(lock.packages)) {
  if (id.startsWith(sdkScope) && !id.endsWith(`@${process.argv[3]}`)) {
    throw new Error(`Mixed SDK matrix: ${id}, expected ${process.argv[3]}`);
  }
}
console.log(JSON.stringify({ node: process.version, platform: process.platform, arch: process.arch, packages,
  lifecycleScriptsDisabled: true,
}));
JS
if [ -n "${FM_PI_TYPES_ARTIFACT_DIR:-}" ]; then
  mkdir -p "$FM_PI_TYPES_ARTIFACT_DIR"
  cp "$TMP_ROOT/pnpm-lock.yaml" "$FM_PI_TYPES_ARTIFACT_DIR/pi-$version-pnpm-lock.yaml"
fi
"$TMP_ROOT/node_modules/.bin/tsc" --version
if "$TMP_ROOT/node_modules/.bin/tsc" -p "$TMP_ROOT/tsconfig.json"; then
  printf 'ok - tracked Pi extensions pass strict no-emit typecheck against Pi %s\n' "$version"
else
  printf 'not ok - tracked Pi extensions fail strict no-emit typecheck against Pi %s\n' "$version" >&2
  result=1
fi
if [ "$(uname -s)" = Linux ]; then
  if node "$ROOT/tests/fixtures/fm-read-repetition-sdk.mjs" \
      "$TMP_ROOT/node_modules/@earendil-works/pi-coding-agent" "$TMP_ROOT/read-guard-lab"; then
    printf 'ok - read guard real SDK events/abort against Pi %s\n' "$version"
  else
    printf 'not ok - read guard real SDK events/abort against Pi %s\n' "$version" >&2
    result=1
  fi
else
  printf 'skip: read guard runtime matrix supports Linux only\n'
fi
done
exit "$result"
