#!/bin/bash
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR" || exit 1
exec "$APP_DIR/venv/bin/python" "$APP_DIR/app.py" "$@"
