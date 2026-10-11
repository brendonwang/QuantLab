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
APP_DIR="$HOME/Library/Application Support/QuantLab/app"
APPLICATIONS_DIR="$HOME/Applications"
mkdir -p "$APP_DIR" "$APPLICATIONS_DIR"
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
