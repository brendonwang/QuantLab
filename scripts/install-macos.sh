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
if [ ! -f "$ROOT/apps/web/out/index.html" ]; then
  echo "Missing apps/web/out/index.html; build and sync the static frontend from Colab first." >&2
  exit 1
fi
RELEASE_MANIFEST_REQUIRED=1
if [ -e "$ROOT/.git" ]; then
  RELEASE_MANIFEST_REQUIRED=0
  marker="$ROOT/apps/web/out/quantlab-source-revision.txt"
  revision=$(git -C "$ROOT" rev-parse HEAD)
  if [ -L "$marker" ] || [ ! -f "$marker" ] || ! printf '%s\n' "$revision" | cmp -s - "$marker"; then
    echo "Static frontend source revision does not match this checkout; rebuild it in Colab first." >&2
    exit 1
  fi
fi
if [ "$RELEASE_MANIFEST_REQUIRED" -eq 1 ]; then
  UV_BIN="$ROOT/tools/uv"
  if [ -L "$UV_BIN" ] || [ ! -f "$UV_BIN" ] || [ ! -x "$UV_BIN" ]; then
    echo "Release package is missing its executable bundled tools/uv." >&2
    exit 1
  fi
  uv_version=$("$UV_BIN" --version 2>/dev/null) || {
    echo "Could not check the bundled release uv version." >&2
    exit 1
  }
  case "$uv_version" in
    "uv 0.11.14"|"uv 0.11.14 "*) ;;
    *)
    echo "Release package requires bundled uv 0.11.14; found: $uv_version" >&2
    exit 1
    ;;
  esac
elif [ -x "$ROOT/tools/uv" ]; then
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
"$UV_BIN" run --no-project --python 3.12 python "$ROOT/scripts/validate_static_export.py" "$ROOT/apps/web/out"
if [ "$RELEASE_MANIFEST_REQUIRED" -eq 1 ]; then
  "$UV_BIN" run --no-project --python 3.12 python \
    "$ROOT/scripts/validate_macos_release_manifest.py" "$ROOT"
fi
APP_PARENT="$HOME/Library/Application Support/QuantLab"
APP_DIR="$APP_PARENT/app"
APPLICATIONS_DIR="$HOME/Applications"
for path in "$HOME" "$HOME/Library" "$HOME/Library/Application Support" "$APP_PARENT" "$APP_PARENT/config" "$APP_DIR" "$HOME/Applications" "$HOME/Applications/QuantLab.command" "$HOME/Applications/QuantLab Stop.command"; do
  if [ -L "$path" ]; then
    echo "Refusing unsafe app destination: $path" >&2
    exit 1
  fi
done
if [ -e "$APP_DIR" ] && [ ! -d "$APP_DIR" ]; then
  echo "Refusing unsafe app destination: $APP_DIR" >&2
  exit 1
fi
"$UV_BIN" run --no-project --python 3.12 python \
  "$ROOT/scripts/install_macos_copy.py" "$ROOT" "$APP_DIR" \
  "$APPLICATIONS_DIR" "$UV_BIN" "$RELEASE_MANIFEST_REQUIRED"
printf 'Installed QuantLab. Launch with %s/QuantLab.command\n' "$APPLICATIONS_DIR"
