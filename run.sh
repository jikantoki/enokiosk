#!/bin/sh
# Kiosk monitor launcher (no dependencies beyond Python 3.9+)
cd "$(dirname "$0")" || exit 1
exec python3 app.py "$@"
