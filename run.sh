#!/usr/bin/env bash
# Launch UnisonMaster using the project venv (created on first run).
set -e
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "Creating virtual environment…"
    python3 -m venv .venv
    .venv/bin/pip install -e .
fi

exec .venv/bin/python -m unisonmaster "$@"
