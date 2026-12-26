#!/bin/sh
set -eu

export QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS=1
unset \
  TIINGO_API_TOKEN TIINGO_RIGHTS_REVIEW_JSON \
  ALPACA_PAPER_API_KEY ALPACA_PAPER_SECRET_KEY \
  ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON \
  QUANTLAB_GITHUB_TOKEN GITHUB_TOKEN GH_TOKEN

# Keep interpreter discovery isolated from an activated development environment.
unset VIRTUAL_ENV

REQUIRE_STATIC_EXPORT=${QUANTLAB_REQUIRE_STATIC_EXPORT:-0}
case "$REQUIRE_STATIC_EXPORT" in
  0|1) ;;
  *)
    echo "QUANTLAB_REQUIRE_STATIC_EXPORT must be 0 or 1." >&2
    exit 1
    ;;
esac
KEEP_TEST_ROOT=${QUANTLAB_KEEP_TEST_ROOT:-0}
case "$KEEP_TEST_ROOT" in
  0|1) ;;
  *)
    echo "QUANTLAB_KEEP_TEST_ROOT must be 0 or 1." >&2
    exit 1
    ;;
esac
if [ "$REQUIRE_STATIC_EXPORT" = 1 ] && [ -z "${QUANTLAB_STATIC_EXPORT:-}" ]; then
  echo "Set QUANTLAB_STATIC_EXPORT to the current Colab build before production acceptance." >&2
  exit 1
fi
if [ "$REQUIRE_STATIC_EXPORT" = 1 ] && [ -z "${QUANTLAB_MODEL_BUNDLE:-}" ]; then
  echo "Set QUANTLAB_MODEL_BUNDLE to a synthetic model bundle before production acceptance." >&2
  exit 1
fi
if [ "$REQUIRE_STATIC_EXPORT" = 1 ] && [ -z "${QUANTLAB_TRAINING_RESULT:-}" ]; then
  echo "Set QUANTLAB_TRAINING_RESULT to the matching synthetic training result before production acceptance." >&2
  exit 1
fi
if [ "$REQUIRE_STATIC_EXPORT" = 1 ] && [ -z "${QUANTLAB_DATASET_MANIFEST:-}" ]; then
  echo "Set QUANTLAB_DATASET_MANIFEST to the matching synthetic dataset manifest before production acceptance." >&2
  exit 1
fi

if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
  echo "QuantLab release acceptance requires macOS on Apple Silicon (ARM64)." >&2
  exit 1
fi

for tool in brew curl file git lsof python3 rsync tar uv; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing required command: $tool" >&2
    exit 1
  fi
done

QUANTLAB_TEST_PORT=${QUANTLAB_TEST_PORT:-8765}
case "$QUANTLAB_TEST_PORT" in
  ''|*[!0-9]*)
    echo "QUANTLAB_TEST_PORT must be an integer between 1 and 65535." >&2
    exit 1
    ;;
esac
if ! QUANTLAB_TEST_PORT=$(python3 -c 'import sys; port = int(sys.argv[1]); print(port) if 1 <= port <= 65535 else sys.exit(1)' "$QUANTLAB_TEST_PORT" 2>/dev/null); then
  echo "QUANTLAB_TEST_PORT must be an integer between 1 and 65535." >&2
  exit 1
fi
export QUANTLAB_TEST_PORT
BASE_URL="http://127.0.0.1:$QUANTLAB_TEST_PORT"
QUANTLAB_DEV_FRONTEND_ORIGIN=$BASE_URL
export QUANTLAB_DEV_FRONTEND_ORIGIN

if lsof -nP -iTCP:"$QUANTLAB_TEST_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $QUANTLAB_TEST_PORT is already in use; refusing to start or stop any process." >&2
  exit 1
fi

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/quantlab-release.XXXXXX")
TEST_HOME="$TEST_ROOT/home"
PACKAGE="$TEST_ROOT/QuantLab-macos-arm64.tar.gz"
REPEAT_PACKAGE="$TEST_ROOT/QuantLab-macos-arm64-repeat.tar.gz"
SOURCE="$TEST_ROOT/package/QuantLab"
APP="$TEST_HOME/Library/Application Support/QuantLab/app"
RESTORED_DATA="$TEST_ROOT/restored-data"
APP_SOURCE_SHA=$(git -C "$ROOT" rev-parse HEAD)
MODEL_VERIFIER="$APP/scripts/verify_macos_model_portability.py"
MODEL_PYTHONPATH="$APP/apps/api:$APP/packages/quantlab_core/src"
run_packaged_model_check() {
  PYTHONPATH="$MODEL_PYTHONPATH" "$APP/.venv/bin/python" "$MODEL_VERIFIER" \
    --model-bundle "$QUANTLAB_MODEL_BUNDLE" \
    --source-sha "$APP_SOURCE_SHA" \
    --packaged-app "$@"
}
cleanup() {
  exit_status=$?
  for data_dir in "$TEST_ROOT/data" "$RESTORED_DATA"; do
    if [ -d "$data_dir" ] && [ -x "$APP/scripts/quantlab" ]; then
      QUANTLAB_DATA_DIR="$data_dir" "$APP/scripts/quantlab" stop >/dev/null 2>&1 || true
    fi
  done
  for pid_file in "$TEST_ROOT/data/config/service.pid" "$RESTORED_DATA/config/service.pid"; do
    if [ -r "$pid_file" ]; then
      IFS= read -r pid < "$pid_file" || true
      case "${pid:-}" in
        ''|*[!0-9]*) ;;
        *)
          if kill -0 "$pid" 2>/dev/null; then
            echo "QuantLab PID $pid remains; preserving isolated files at $TEST_ROOT." >&2
            if [ "$exit_status" -eq 0 ]; then
              trap - EXIT
              exit 1
            fi
            return "$exit_status"
          fi
          ;;
      esac
    fi
  done
  if [ "$exit_status" -ne 0 ]; then
    echo "Acceptance failed; preserving isolated files at $TEST_ROOT." >&2
    return "$exit_status"
  fi
  if [ "$KEEP_TEST_ROOT" = 1 ]; then
    echo "Acceptance passed; preserving isolated files at $TEST_ROOT."
    return 0
  fi
  rm -rf "$TEST_ROOT"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$TEST_HOME"

# Use a supplied Colab export when available; otherwise keep the lightweight fixture.
STATIC_EXPORT=${QUANTLAB_STATIC_EXPORT:-"$TEST_ROOT/static-export"}
if [ -z "${QUANTLAB_STATIC_EXPORT:-}" ]; then
  mkdir -p "$STATIC_EXPORT"
  cat > "$STATIC_EXPORT/index.html" <<'HTML'
<!doctype html><html><title>QuantLab release acceptance</title><script src="/release-smoke.js"></script></html>
HTML
  printf 'void 0;\n' > "$STATIC_EXPORT/release-smoke.js"
  git -C "$ROOT" rev-parse HEAD > "$STATIC_EXPORT/quantlab-source-revision.txt"
fi
python3 "$ROOT/scripts/package_macos.py" "$STATIC_EXPORT" "$PACKAGE"
python3 "$ROOT/scripts/package_macos.py" "$STATIC_EXPORT" "$REPEAT_PACKAGE"
if ! cmp -s "$PACKAGE" "$REPEAT_PACKAGE"; then
  echo "Repeated package builds differ; release packaging is not reproducible." >&2
  exit 1
fi
mkdir -p "$TEST_ROOT/package"
tar -xzf "$PACKAGE" -C "$TEST_ROOT/package"
test -x "$SOURCE/tools/uv"
"$SOURCE/tools/uv" --version | grep -F 'uv 0.11.14'
python3 - "$SOURCE/release-manifest.json" "$(git -C "$ROOT" rev-parse HEAD)" "$STATIC_EXPORT" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

manifest = json.load(open(sys.argv[1], encoding="utf-8"))
assert manifest["source_commit"] == sys.argv[2]
assert manifest["uv_version"] == "0.11.14"
assert len(manifest["static_export_sha256"]) == 64
root = Path(sys.argv[3])
digest = hashlib.sha256()
for path in sorted(root.rglob("*")):
    if path.is_file():
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
assert manifest["static_export_sha256"] == digest.hexdigest()
PY

if [ -z "${UV_CACHE_DIR:-}" ]; then
  UV_CACHE_DIR=$("$SOURCE/tools/uv" cache dir)
  export UV_CACHE_DIR
fi
if [ -z "${UV_PYTHON_INSTALL_DIR:-}" ]; then
  UV_PYTHON_INSTALL_DIR=$("$SOURCE/tools/uv" python dir)
  export UV_PYTHON_INSTALL_DIR
fi
SYSTEM_BIN_PATH="$(brew --prefix)/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
UV_PYTHON=$(cd "$TEST_HOME" && env -u UV_PROJECT_ENVIRONMENT \
  PATH="$SYSTEM_BIN_PATH" "$SOURCE/tools/uv" python find --no-project --system 3.12)
case "$UV_PYTHON" in
  "$ROOT"/*|*/.venv/*|*/venv/*)
    echo "Release acceptance selected a checkout or virtual-environment Python." >&2
    exit 1
    ;;
esac
"$UV_PYTHON" -c 'import platform, sys; assert sys.version_info[:2] == (3, 12); assert platform.machine() == "arm64"'
export UV_PYTHON
export HOME="$TEST_HOME"
export QUANTLAB_DATA_DIR="$TEST_ROOT/data"
UV_OFFLINE=${UV_OFFLINE:-1}
export UV_OFFLINE
TEST_TOOLS="$TEST_ROOT/path"
mkdir "$TEST_TOOLS"
# Homebrew infers its prefix from the executable path, including a temporary symlink.
QUANTLAB_TEST_BREW=$(command -v brew)
export QUANTLAB_TEST_BREW
cat > "$TEST_TOOLS/brew" <<'BREW'
#!/bin/sh
exec "$QUANTLAB_TEST_BREW" "$@"
BREW
chmod 755 "$TEST_TOOLS/brew"
ln -s "$(command -v rsync)" "$TEST_TOOLS/rsync"
ln -s "$UV_PYTHON" "$TEST_TOOLS/python3.12"
cat > "$TEST_TOOLS/open" <<'OPEN'
#!/bin/sh
printf '%s\n' "$@" > "$QUANTLAB_OPEN_CAPTURE"
OPEN
chmod 755 "$TEST_TOOLS/open"
QUANTLAB_OPEN_CAPTURE="$TEST_ROOT/opened-url"
export QUANTLAB_OPEN_CAPTURE
PATH="$TEST_TOOLS:/usr/bin:/bin:/usr/sbin:/sbin"
export PATH
if command -v uv >/dev/null 2>&1; then
  echo "Release acceptance PATH unexpectedly contains uv." >&2
  exit 1
fi
sh "$SOURCE/scripts/install-macos.sh"
"$SOURCE/tools/uv" --offline --no-cache pip check --python "$APP/.venv/bin/python"
test -x "$TEST_HOME/Applications/QuantLab.command"
test -x "$TEST_HOME/Applications/QuantLab Stop.command"
mv "$TEST_ROOT/package" "$TEST_ROOT/package-unavailable"
test ! -e "$SOURCE"

if [ "$REQUIRE_STATIC_EXPORT" = 1 ]; then
  run_packaged_model_check --mode prepare-data --data-dir "$QUANTLAB_DATA_DIR"
fi

"$APP/scripts/quantlab" start
"$APP/scripts/quantlab" status | grep -Fx running
curl --fail --silent --show-error "$BASE_URL/" > "$TEST_ROOT/index.html"
if ! cmp -s "$STATIC_EXPORT/index.html" "$TEST_ROOT/index.html"; then
  echo "Installed app did not serve the supplied static export homepage." >&2
  exit 1
fi
"$UV_PYTHON" "$ROOT/scripts/verify_macos_static_assets.py" "$STATIC_EXPORT" "$TEST_ROOT/index.html" "$BASE_URL"

if [ "$REQUIRE_STATIC_EXPORT" = 1 ]; then
  run_packaged_model_check \
    --mode import \
    --training-result "$QUANTLAB_TRAINING_RESULT" \
    --dataset-manifest "$QUANTLAB_DATASET_MANIFEST" \
    --base-url "$BASE_URL" \
    --data-dir "$QUANTLAB_DATA_DIR" \
    --receipt-file "$TEST_ROOT/model-acceptance.json"
fi

curl --fail --silent --show-error \
  -H 'Content-Type: application/json' \
  --data '{"name":"release acceptance persistence"}' \
  "$BASE_URL/api/strategies" > "$TEST_ROOT/created.json"
"$APP/scripts/quantlab" stop
"$APP/scripts/quantlab" start
curl --fail --silent --show-error "$BASE_URL/api/strategies" > "$TEST_ROOT/strategies.json"
"$APP/.venv/bin/python" - "$TEST_ROOT/created.json" "$TEST_ROOT/strategies.json" <<'PY'
import json
import sys

created = json.load(open(sys.argv[1], encoding="utf-8"))
strategies = json.load(open(sys.argv[2], encoding="utf-8"))
assert any(item["id"] == created["id"] for item in strategies), "SQLite data did not persist after restart"
PY
if [ "$REQUIRE_STATIC_EXPORT" = 1 ]; then
  run_packaged_model_check \
    --mode restart \
    --base-url "$BASE_URL" \
    --data-dir "$QUANTLAB_DATA_DIR" \
    --receipt-file "$TEST_ROOT/model-acceptance.json"
fi
BACKUP_ARCHIVE="$TEST_ROOT/QuantLab-backup.zip"
"$APP/scripts/quantlab" stop
"$APP/scripts/quantlab" backup "$BACKUP_ARCHIVE"
test -f "$BACKUP_ARCHIVE"
test ! -e "$RESTORED_DATA"
"$APP/scripts/quantlab" restore "$BACKUP_ARCHIVE" "$RESTORED_DATA"
test -d "$RESTORED_DATA"
test -f "$RESTORED_DATA/quantlab.db"
test -d "$QUANTLAB_DATA_DIR"
test -f "$QUANTLAB_DATA_DIR/quantlab.db"
QUANTLAB_DATA_DIR="$RESTORED_DATA" "$APP/scripts/quantlab" start
curl --fail --silent --show-error "$BASE_URL/api/strategies" > "$TEST_ROOT/restored-strategies.json"
test -d "$RESTORED_DATA"
test -f "$RESTORED_DATA/quantlab.db"
"$APP/.venv/bin/python" - "$TEST_ROOT/created.json" "$TEST_ROOT/restored-strategies.json" <<'PY'
import json
import sys

created = json.load(open(sys.argv[1], encoding="utf-8"))
strategies = json.load(open(sys.argv[2], encoding="utf-8"))
assert any(item["id"] == created["id"] for item in strategies), "SQLite data did not survive backup and restore"
PY
QUANTLAB_DATA_DIR="$RESTORED_DATA" "$APP/scripts/quantlab" stop
"$APP/scripts/quantlab" start
"$APP/scripts/quantlab" status | grep -Fx running
"$APP/scripts/quantlab" stop
if "$APP/scripts/quantlab" status >/dev/null 2>&1; then
  echo "QuantLab still reports running after stop." >&2
  exit 1
fi

"$TEST_HOME/Applications/QuantLab.command"
"$APP/scripts/quantlab" status | grep -Fx running
grep -Fx "$BASE_URL" "$QUANTLAB_OPEN_CAPTURE"
"$TEST_HOME/Applications/QuantLab Stop.command"
if "$APP/scripts/quantlab" status >/dev/null 2>&1; then
  echo "QuantLab still reports running after the installed Stop launcher." >&2
  exit 1
fi

if [ "$REQUIRE_STATIC_EXPORT" = 1 ]; then
  echo "macOS release smoke passed with the required Colab static export and synthetic model; full browser acceptance is separate."
elif [ -n "${QUANTLAB_STATIC_EXPORT:-}" ]; then
  echo "macOS staged installer smoke passed with a supplied Colab static export; full browser acceptance is separate."
else
  echo "macOS staged installer smoke passed with fixture HTML; this is not production acceptance."
fi
