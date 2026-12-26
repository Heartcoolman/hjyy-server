#!/bin/sh
set -eu
cd "$(dirname "$0")"
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export PATH
if command -v uv >/dev/null 2>&1; then
    exec uv run --locked python -X utf8 start.py "$@"
fi
if [ -x .venv/bin/python ]; then
    exec .venv/bin/python -X utf8 start.py "$@"
fi
exec python3 -X utf8 start.py "$@"
