#!/bin/sh
set -eu
APP_DIR="$HOME/Library/Application Support/QuantLab/app"
cd "$APP_DIR"
./scripts/quantlab start
open "http://127.0.0.1:${QUANTLAB_TEST_PORT:-8765}"
