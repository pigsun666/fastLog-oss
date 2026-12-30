#!/bin/sh
set -eu
cd -P "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    for py in python3.12 python3.11 python3; do
        if command -v "$py" >/dev/null && "$py" -B scripts/check_python.py >/dev/null 2>&1; then
            "$py" -m venv .venv
            break
        fi
    done
fi
if [ ! -x .venv/bin/python ]; then
    echo '请先安装 Python 3.11 或 3.12。'
    exit 1
fi
.venv/bin/python -B scripts/check_python.py
if ! .venv/bin/python -B -c 'from fastlog.app import create_app' >/dev/null 2>&1; then
    .venv/bin/python -m pip install --prefer-binary -r requirements.txt
fi
exec .venv/bin/python -B scripts/demo_python.py
