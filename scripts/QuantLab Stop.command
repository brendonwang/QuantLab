#!/bin/sh
set -eu
APP_DIR="$HOME/Library/Application Support/QuantLab/app"
cd "$APP_DIR"
./scripts/quantlab stop
