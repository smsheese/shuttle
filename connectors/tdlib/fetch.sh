#!/usr/bin/env bash
# Download a prebuilt TDLib tdjson shared library.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

os="$(uname -s)"
arch="$(uname -m)"
case "$os-$arch" in
  Linux-x86_64|Linux-amd64) needle="linux.*x86_64|linux.*amd64|manylinux.*x86_64" ;;
  Linux-aarch64|Linux-arm64) needle="linux.*aarch64|linux.*arm64" ;;
  Darwin-arm64) needle="darwin.*arm64|macos.*arm64" ;;
  Darwin-x86_64) needle="darwin.*x86_64|macos.*x86_64" ;;
  MINGW*-x86_64|MSYS*-x86_64|CYGWIN*-x86_64) needle="" ;; # no Windows asset upstream: see the PyPI path below
  MINGW*-aarch64|MSYS*-aarch64|CYGWIN*-aarch64|MINGW*-arm64|MSYS*-arm64|CYGWIN*-arm64) needle="windows.*arm64|windows.*aarch64|win.*arm64" ;;
  *)
    echo "Unsupported platform: $os $arch" >&2
    echo "Build TDLib from https://github.com/tdlib/td and place libtdjson in $DIR" >&2
    exit 1
    ;;
esac

if [[ -z "$needle" ]]; then
  # aiotdlib publishes no Windows build, so take tdjson.dll (and the OpenSSL, zlib and C++
  # runtime DLLs it links against) from the `tdjson` wheel on PyPI (MIT-licensed packaging of
  # TDLib, BSL-1.0). Only win_amd64 wheels exist; Windows ARM64 has no prebuilt TDLib.
  python3 - "$DIR" <<'PY'
import hashlib, json, sys, urllib.request, zipfile, io
from pathlib import Path

dest = Path(sys.argv[1])
meta = json.loads(urllib.request.urlopen("https://pypi.org/pypi/tdjson/json", timeout=30).read())
wheels = [f for f in meta["urls"] if f["filename"].endswith("win_amd64.whl")]
if not wheels:
    raise SystemExit("no win_amd64 tdjson wheel on PyPI; build TDLib from https://github.com/tdlib/td")
# Every wheel carries the same TDLib build; take the plain CPython 3.12 one (Shuttle's minimum).
wheel = next((f for f in wheels if "-cp312-cp312-" in f["filename"]), sorted(wheels, key=lambda f: f["filename"])[0])
print("Downloading", wheel["url"])
data = urllib.request.urlopen(wheel["url"], timeout=120).read()
if hashlib.sha256(data).hexdigest() != wheel["digests"]["sha256"]:
    raise SystemExit("tdjson wheel failed its SHA-256 check; refusing to use it")
zf = zipfile.ZipFile(io.BytesIO(data))
found = False
for name in zf.namelist():
    if not name.startswith("tdjson.libs/") or not name.endswith(".dll"):
        continue
    base = Path(name).name
    # delvewheel hashes the library names; the connector looks for plain tdjson.dll.
    # The other DLLs keep their hashed names because tdjson.dll imports them by that name.
    if base.startswith("tdjson-"):
        base, found = "tdjson.dll", True
    (dest / base).write_bytes(zf.read(name))
    print("extracted", base)
if not found:
    raise SystemExit("no tdjson library inside wheel")
PY
  echo "TDLib installed under $DIR"
  exit 0
fi

export NEEDLE="$needle"
url="$(python3 - <<'PY'
import json, os, re, urllib.request
needle = re.compile(os.environ["NEEDLE"], re.I)
req = urllib.request.Request(
    "https://api.github.com/repos/pylakey/aiotdlib/releases/latest",
    headers={"User-Agent": "shuttle-tdlib-fetch"},
)
if os.environ.get("GITHUB_TOKEN"):
    req.add_header("Authorization", "Bearer " + os.environ["GITHUB_TOKEN"])
try:
    data = json.loads(urllib.request.urlopen(req, timeout=30).read())
except Exception as e:
    raise SystemExit(f"could not list TDLib releases: {e}")
for a in data.get("assets", []):
    name = a.get("name", "")
    if needle.search(name) and any(name.endswith(ext) for ext in (".so", ".dylib", ".dll", ".whl", ".zip", ".tar.gz")):
        print(a["browser_download_url"])
        raise SystemExit(0)
raise SystemExit("no matching tdjson asset; build TDLib from https://github.com/tdlib/td")
PY
)"

echo "Downloading $url"
archive="$(basename "$url")"
curl -fsSL -o "$archive" "$url"

if [[ "$archive" == *.whl ]]; then
  python3 - "$archive" "$DIR" <<'PY'
import sys, zipfile
from pathlib import Path
zf = zipfile.ZipFile(sys.argv[1])
dest = Path(sys.argv[2])
for name in zf.namelist():
    if "tdjson" in name and name.endswith((".so", ".dylib", ".dll")):
        target = dest / Path(name).name
        target.write_bytes(zf.read(name))
        print("extracted", target)
        break
else:
    raise SystemExit("no tdjson library inside wheel")
PY
elif [[ "$archive" == *.zip ]]; then
  python3 - "$archive" "$DIR" <<'PY'
import sys, zipfile
from pathlib import Path
zf = zipfile.ZipFile(sys.argv[1])
dest = Path(sys.argv[2])
for name in zf.namelist():
    if "tdjson" in Path(name).name:
        (dest / Path(name).name).write_bytes(zf.read(name))
        print("extracted", Path(name).name)
        break
PY
else
  chmod +x "$archive" 2>/dev/null || true
  if [[ "$archive" == *tdjson* ]]; then
    mv -f "$archive" "$DIR/libtdjson.so"
  fi
fi
rm -f "$archive"
ls -l "$DIR"/libtdjson* "$DIR"/tdjson* 2>/dev/null || true
echo "TDLib installed under $DIR (set SHUTTLE_TDLIB if the filename differs)"
