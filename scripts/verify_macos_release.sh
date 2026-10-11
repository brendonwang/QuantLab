#!/bin/sh
set -eu

if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
  echo "QuantLab release acceptance requires macOS on Apple Silicon (ARM64)." >&2
  exit 1
fi

for tool in curl lsof rsync uv; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing required command: $tool" >&2
    exit 1
  fi
done

if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port 8765 is already in use; refusing to start or stop any process." >&2
  exit 1
fi

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/quantlab-release.XXXXXX")
TEST_HOME="$TEST_ROOT/home"
SOURCE="$TEST_ROOT/source"
APP="$TEST_HOME/Library/Application Support/QuantLab/app"
cleanup() {
  exit_status=$?
  if [ -x "$APP/scripts/quantlab" ]; then
    "$APP/scripts/quantlab" stop >/dev/null 2>&1 || true
  fi
  pid_file="$TEST_ROOT/data/config/service.pid"
  if [ -r "$pid_file" ]; then
    IFS= read -r pid < "$pid_file" || true
    case "${pid:-}" in
      ''|*[!0-9]*) ;;
      *)
        if kill -0 "$pid" 2>/dev/null; then
          echo "QuantLab PID $pid remains; preserving isolated files at $TEST_ROOT." >&2
          return "$exit_status"
        fi
        ;;
    esac
  fi
  if [ "$exit_status" -ne 0 ]; then
    echo "Acceptance failed; preserving isolated files at $TEST_ROOT." >&2
    return "$exit_status"
  fi
  rm -rf "$TEST_ROOT"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$TEST_HOME" "$SOURCE"

# Test the real installer from an isolated source copy and never alter this checkout.
rsync -a --delete \
  --exclude .git --exclude '.env' --exclude '.env.*' \
  --exclude .venv --exclude node_modules --exclude .next --exclude /apps/web/out \
  --exclude .pnpm-store --exclude .pytest_cache --exclude .ruff_cache \
  --exclude __pycache__ \
  "$ROOT/" "$SOURCE/"
mkdir -p "$SOURCE/apps/web/out"
cat > "$SOURCE/apps/web/out/index.html" <<'HTML'
<!doctype html><html><title>QuantLab release acceptance</title></html>
HTML

if [ -z "${UV_CACHE_DIR:-}" ]; then
  UV_CACHE_DIR=$(uv cache dir)
  export UV_CACHE_DIR
fi
if [ -z "${UV_PYTHON_INSTALL_DIR:-}" ]; then
  UV_PYTHON_INSTALL_DIR=$(uv python dir)
  export UV_PYTHON_INSTALL_DIR
fi
export HOME="$TEST_HOME"
export QUANTLAB_DATA_DIR="$TEST_ROOT/data"
export UV_OFFLINE=1
sh "$SOURCE/scripts/install-macos.sh"
test -x "$TEST_HOME/Applications/QuantLab.command"
test -x "$TEST_HOME/Applications/QuantLab Stop.command"

"$APP/scripts/quantlab" start
"$APP/scripts/quantlab" status | grep -Fx running
curl --fail --silent --show-error http://127.0.0.1:8765/ | grep -F "QuantLab release acceptance"

curl --fail --silent --show-error \
  -H 'Content-Type: application/json' \
  --data '{"name":"release acceptance persistence"}' \
  http://127.0.0.1:8765/api/strategies > "$TEST_ROOT/created.json"
"$APP/scripts/quantlab" stop
"$APP/scripts/quantlab" start
curl --fail --silent --show-error http://127.0.0.1:8765/api/strategies > "$TEST_ROOT/strategies.json"
"$APP/.venv/bin/python" - "$TEST_ROOT/created.json" "$TEST_ROOT/strategies.json" <<'PY'
import json
import sys

created = json.load(open(sys.argv[1], encoding="utf-8"))
strategies = json.load(open(sys.argv[2], encoding="utf-8"))
assert any(item["id"] == created["id"] for item in strategies), "SQLite data did not persist after restart"
PY
"$APP/scripts/quantlab" status | grep -Fx running
"$APP/scripts/quantlab" stop
if "$APP/scripts/quantlab" status >/dev/null 2>&1; then
  echo "QuantLab still reports running after stop." >&2
  exit 1
fi
echo "macOS staged installer acceptance passed."
