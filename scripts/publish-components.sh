#!/usr/bin/env bash
# Build connector component archives and manifest.json for S3 publishing.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${SHUTTLE_COMPONENTS_OUT:-$ROOT/dist/components}"
VERSION="${SHUTTLE_COMPONENTS_VERSION:-$(node -p "require('$ROOT/shuttle-app/package.json').version")}"
BASE_URL="${SHUTTLE_COMPONENTS_BASE_URL:-https://github.com/smsheese/shuttle/releases/download}"
PLATFORM="${SHUTTLE_COMPONENTS_PLATFORM:-}"

platform_key() {
  if [[ -n "$PLATFORM" ]]; then
    echo "$PLATFORM"
    return
  fi
  local os arch
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$os-$arch" in
    Linux-x86_64|Linux-amd64) echo "linux-x86_64" ;;
    Linux-aarch64|Linux-arm64) echo "linux-arm64" ;;
    Darwin-x86_64) echo "macos-x86_64" ;;
    Darwin-arm64) echo "macos-arm64" ;;
    MINGW*-x86_64|MSYS*-x86_64|CYGWIN*-x86_64) echo "windows-x86_64" ;;
    MINGW*-aarch64|MSYS*-aarch64|CYGWIN*-aarch64|MINGW*-arm64|MSYS*-arm64|CYGWIN*-arm64) echo "windows-arm64" ;;
    *) echo "unsupported-$os-$arch" >&2; exit 1 ;;
  esac
}

pack_dir() {
  tar -czf "$2" -C "$(dirname "$1")" "$(basename "$1")"
}

pack_file() {
  tar -czf "$2" -C "$(dirname "$1")" "$(basename "$1")"
}

PLATFORM_KEY="$(platform_key)"
STAGE="$OUT/staging/$VERSION/$PLATFORM_KEY"
PUBLISH="$OUT/publish/v$VERSION"
PLATFORM_DIR="$PUBLISH/$PLATFORM_KEY"
SCRIPTS_DIR="$PUBLISH/scripts"
MANIFEST="$PUBLISH/manifest.json"
TMP="$STAGE/tmp"

mkdir -p "$STAGE" "$PLATFORM_DIR" "$SCRIPTS_DIR" "$TMP"
rm -rf "$TMP"/*
MANIFEST_ENTRIES="$STAGE/entries.jsonl"
: > "$MANIFEST_ENTRIES"

add_entry() {
  local key="$1"
  local file="$2"
  local url_path="$3"
  local component_version="${4:-}"
  node - "$MANIFEST_ENTRIES" "$key" "$file" "$BASE_URL" "$VERSION" "$url_path" "$component_version" <<'NODE'
const fs = require('fs');
const crypto = require('crypto');
const [,, out, key, file, baseUrl, version, urlPath, componentVersion] = process.argv;
const buf = fs.readFileSync(file);
const sha256 = crypto.createHash('sha256').update(buf).digest('hex');
const url = `${baseUrl.replace(/\/$/, '')}/v${version}/${urlPath}`;
const entry = { key, url, sha256, size: buf.length };
if (componentVersion) entry.version = componentVersion;
fs.appendFileSync(out, JSON.stringify(entry) + '\n');
NODE
}

echo "==> Staging connector components for $PLATFORM_KEY (v$VERSION)"

echo "==> Native helpers"
# GOWA release is pinned in connectors/gowa/fetch.sh (override: SHUTTLE_GOWA_VERSION).
# A checksum mismatch (exit 3) aborts the build; other failures are skipped with a warning.
GOWA_RELEASE="$("$ROOT/connectors/gowa/fetch.sh" --print-version)"
GOWA_FETCHED=0
gowa_rc=0
"$ROOT/connectors/gowa/fetch.sh" || gowa_rc=$?
case "$gowa_rc" in
  0) GOWA_FETCHED=1 ;;
  3)
    echo "error: GOWA $GOWA_RELEASE failed its SHA-256 check; refusing to publish an unverified binary" >&2
    exit 1
    ;;
  *) echo "warn: GOWA fetch skipped (exit $gowa_rc)" ;;
esac
"$ROOT/connectors/tdlib/fetch.sh" || echo "warn: TDLib fetch skipped"
"$ROOT/connectors/signal/fetch.sh" || echo "warn: signal-cli has no build for this platform; Signal is not offered here"

echo "==> Slim Python runtime (no connector deps)"
SHUTTLE_PYTHON_SKIP_DEPS=1 "$ROOT/scripts/fetch-python-runtime.sh"
"$ROOT/scripts/slim-python-runtime.sh" "$ROOT/connectors/python-runtime/current"

if [[ -d "$ROOT/connectors/python-runtime/current/python" ]]; then
  rm -rf "$TMP/python"
  cp -a "$ROOT/connectors/python-runtime/current/python" "$TMP/python"
  OUT_FILE="$PLATFORM_DIR/python-runtime.tar.gz"
  pack_dir "$TMP/python" "$OUT_FILE"
  add_entry "python-runtime" "$OUT_FILE" "$PLATFORM_KEY-python-runtime.tar.gz"
fi

if [[ -f "$ROOT/connectors/gowa/whatsapp" || -f "$ROOT/connectors/gowa/whatsapp.exe" ]]; then
  rm -rf "$TMP/gowa"
  mkdir -p "$TMP/gowa"
  cp -a "$ROOT/connectors/gowa/whatsapp"* "$TMP/gowa/" 2>/dev/null || true
  OUT_FILE="$PLATFORM_DIR/native-gowa.tar.gz"
  pack_dir "$TMP/gowa" "$OUT_FILE"
  # Record the release only when this run fetched it; a binary left over from an
  # earlier run is packaged without a version rather than mislabelled.
  gowa_version=""
  if [[ "$GOWA_FETCHED" == 1 ]]; then
    gowa_version="$GOWA_RELEASE"
  fi
  add_entry "native:gowa" "$OUT_FILE" "$PLATFORM_KEY-native-gowa.tar.gz" "$gowa_version"
fi

if compgen -G "$ROOT/connectors/tdlib/"'tdjson*' >/dev/null || compgen -G "$ROOT/connectors/tdlib/libtdjson*" >/dev/null; then
  rm -rf "$TMP/tdlib"
  mkdir -p "$TMP/tdlib"
  cp -a "$ROOT/connectors/tdlib/"* "$TMP/tdlib/" 2>/dev/null || true
  OUT_FILE="$PLATFORM_DIR/native-tdlib.tar.gz"
  pack_dir "$TMP/tdlib" "$OUT_FILE"
  add_entry "native:tdlib" "$OUT_FILE" "$PLATFORM_KEY-native-tdlib.tar.gz"
fi

if [[ -d "$ROOT/connectors/signal" ]]; then
  rm -rf "$TMP/signal"
  mkdir -p "$TMP/signal"
  cp -a "$ROOT/connectors/signal/signal-cli"* "$TMP/signal/" 2>/dev/null || true
  [[ -d "$ROOT/connectors/signal/runtime" ]] && cp -a "$ROOT/connectors/signal/runtime" "$TMP/signal/"
  OUT_FILE="$PLATFORM_DIR/native-signal-cli.tar.gz"
  pack_dir "$TMP/signal" "$OUT_FILE"
  add_entry "native:signal-cli" "$OUT_FILE" "$PLATFORM_KEY-native-signal-cli.tar.gz"
fi

pack_python_deps() {
  local name="$1"
  local requirement="$2"
  local dest="$TMP/$name"
  rm -rf "$dest"
  mkdir -p "$dest"
  # A venv, because Homebrew and Debian Pythons refuse system-wide pip installs (PEP 668).
  local venv="$TMP/pip-venv"
  if [[ ! -d "$venv" ]]; then
    python3 -m venv "$venv"
  fi
  local vpy="$venv/bin/python"
  [[ -x "$vpy" ]] || vpy="$venv/Scripts/python.exe"
  "$vpy" -m pip install --disable-pip-version-check --upgrade pip wheel >/dev/null
  "$vpy" -m pip install --disable-pip-version-check "$requirement" -t "$dest" >/dev/null
  local out="$PLATFORM_DIR/python-deps-$name.tar.gz"
  # Pack the contents, not the folder: the app extracts straight into python-deps/<name>.
  # NOTE: build this with the same Python minor version as the shipped python-runtime, or compiled
  # wheels (pydantic_core, curl_cffi) fail to import with the bundled interpreter.
  tar -czf "$out" -C "$dest" .
  add_entry "python:deps:$name" "$out" "$PLATFORM_KEY-python-deps-$name.tar.gz"
}

if command -v python3 >/dev/null 2>&1; then
  echo "==> Python dependency packs"
  pack_python_deps messenger "fbchat>=2.0.0a5,<2.1"
  pack_python_deps instagram "instagrapi>=2.1.0"
fi

echo "==> Connector scripts"
for script in shuttle_ipc.py whatsapp-connector.py telegram-connector.py signal-connector.py messenger-connector.py instagram-connector.py email-connector.py matrix-connector.py; do
  src="$ROOT/connectors/$script"
  [[ -f "$src" ]] || continue
  cp -f "$src" "$SCRIPTS_DIR/$script"
  if [[ "$script" == "shuttle_ipc.py" ]]; then
    key="script:shuttle_ipc"
  else
    key="script:${script%-connector.py}"
  fi
  OUT_FILE="$PLATFORM_DIR/${key//:/-}.tar.gz"
  pack_file "$src" "$OUT_FILE"
  add_entry "$key" "$OUT_FILE" "$PLATFORM_KEY-${key//:/-}.tar.gz"
done

node - "$MANIFEST" "$MANIFEST_ENTRIES" "$VERSION" "$PLATFORM_KEY" <<'NODE'
const fs = require('fs');
const [,, manifestPath, entriesPath, version, platform] = process.argv;
let manifest = { schema: 1, shuttle_version: version, platforms: {} };
if (fs.existsSync(manifestPath)) {
  try { manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8')); } catch {}
}
manifest.schema = 1;
manifest.shuttle_version = version;
manifest.platforms[platform] = manifest.platforms[platform] || {};
const lines = fs.readFileSync(entriesPath, 'utf8').trim().split('\n').filter(Boolean);
for (const line of lines) {
  const entry = JSON.parse(line);
  const artifact = { url: entry.url, sha256: entry.sha256, size: entry.size };
  if (entry.version) artifact.version = entry.version;
  manifest.platforms[platform][entry.key] = artifact;
}
fs.mkdirSync(require('path').dirname(manifestPath), { recursive: true });
fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2));
console.log('Wrote', manifestPath);
NODE

echo "==> Component staging complete"
echo "Publish root: $PUBLISH"
echo "Platform artifacts: $PLATFORM_DIR"
echo "Manifest: $MANIFEST"
