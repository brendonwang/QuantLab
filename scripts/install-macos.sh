#!/bin/sh
set -eu

if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
  echo "QuantLab installer requires macOS on Apple Silicon (ARM64)." >&2
  exit 1
fi
if ! command -v brew >/dev/null 2>&1 || [ -z "$(brew list --versions libomp 2>/dev/null)" ]; then
  echo "Missing Homebrew libomp; install it with: brew install libomp" >&2
  exit 1
fi
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -x "$ROOT/tools/uv" ]; then
  UV_BIN="$ROOT/tools/uv"
elif command -v uv >/dev/null 2>&1; then
  UV_BIN=$(command -v uv)
else
  echo "Missing uv: use a QuantLab release package or install uv for a source checkout." >&2
  exit 1
fi
for tool in rsync; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Missing required command: $tool" >&2
    exit 1
  fi
done

if [ ! -f "$ROOT/apps/web/out/index.html" ]; then
  echo "Missing apps/web/out/index.html; build and sync the static frontend from Colab first." >&2
  exit 1
fi
if [ -e "$ROOT/.git" ]; then
  marker="$ROOT/apps/web/out/quantlab-source-revision.txt"
  revision=$(git -C "$ROOT" rev-parse HEAD)
  if [ -L "$marker" ] || [ ! -f "$marker" ] || ! printf '%s\n' "$revision" | cmp -s - "$marker"; then
    echo "Static frontend source revision does not match this checkout; rebuild it in Colab first." >&2
    exit 1
  fi
fi
"$UV_BIN" run --no-project --python 3.12 python "$ROOT/scripts/validate_static_export.py" "$ROOT/apps/web/out"
if [ ! -e "$ROOT/.git" ]; then
  "$UV_BIN" run --no-project --python 3.12 python \
    "$ROOT/scripts/validate_macos_release_manifest.py" "$ROOT"
fi
APP_PARENT="$HOME/Library/Application Support/QuantLab"
APP_DIR="$APP_PARENT/app"
APPLICATIONS_DIR="$HOME/Applications"
for path in "$HOME" "$HOME/Library" "$HOME/Library/Application Support" "$APP_PARENT" "$APP_DIR" "$HOME/Applications" "$HOME/Applications/QuantLab.command" "$HOME/Applications/QuantLab Stop.command"; do
  if [ -L "$path" ]; then
    echo "Refusing unsafe app destination: $path" >&2
    exit 1
  fi
done
PID_FILE="$APP_PARENT/config/service.pid"
if [ -L "$PID_FILE" ]; then
  echo "Refusing to update app with an unsafe service PID file: $PID_FILE" >&2
  exit 1
fi
if [ -e "$PID_FILE" ]; then
  if [ ! -f "$PID_FILE" ] || ! IFS= read -r service_pid < "$PID_FILE" ||
    ! expr "$service_pid" : '[1-9][0-9]*$' >/dev/null; then
    echo "Refusing to update app with an indeterminate service PID file: $PID_FILE" >&2
    exit 1
  fi
  if ! command -v ps >/dev/null 2>&1; then
    echo "Refusing to update app; cannot verify service PID $service_pid." >&2
    exit 1
  fi
  if ! process_ids=$(ps -axo pid=); then
    echo "Refusing to update app; cannot verify service PID $service_pid." >&2
    exit 1
  fi
  if printf '%s\n' "$process_ids" | awk -v pid="$service_pid" '$1 == pid { found=1 } END { exit !found }'; then
    echo "Refusing to update app while service PID $service_pid is running; stop QuantLab first." >&2
    exit 1
  fi
fi
mkdir -p "$APP_PARENT" "$APPLICATIONS_DIR"
if [ -e "$APP_DIR" ] && [ ! -d "$APP_DIR" ]; then
  echo "Refusing unsafe app destination: $APP_DIR" >&2
  exit 1
fi
mkdir -p "$APP_DIR"
rsync -a --delete \
  --exclude .git --exclude '.env' --exclude '.env.*' \
  --exclude /tools/uv \
  --exclude .venv --exclude node_modules --exclude .next \
  --exclude .pnpm-store --exclude .pytest_cache --exclude .ruff_cache \
  --exclude __pycache__ \
  "$ROOT/" "$APP_DIR/"

cd "$APP_DIR"
"$UV_BIN" sync --locked --all-packages --no-dev
"$APP_DIR/.venv/bin/python" scripts/validate_static_export.py apps/web/out
install -m 755 scripts/QuantLab.command "$APPLICATIONS_DIR/QuantLab.command"
install -m 755 scripts/QuantLab\ Stop.command "$APPLICATIONS_DIR/QuantLab Stop.command"
printf 'Installed QuantLab. Launch with %s/QuantLab.command\n' "$APPLICATIONS_DIR"
