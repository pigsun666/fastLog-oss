#!/bin/sh
# Run in the foreground and let the supervisor deliver signals to Python.
set -eu
cd -P "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    echo "Missing .venv/bin/python. See docs/INSTALL.md." >&2
    exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
exec .venv/bin/python -m fastlog serve
