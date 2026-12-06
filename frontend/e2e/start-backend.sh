#!/usr/bin/env bash
set -eu

python=${RICHMAN_E2E_PYTHON:-.venv/bin/python}
if [[ -z ${RICHMAN_E2E_PYTHON:-} && ! -x $python ]]; then
  python=python3.13
fi

demo_dir=$(mktemp -d)
trap 'rm -rf -- "$demo_dir"' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

env -i PATH="$PATH" \
  RICHMAN_DATA_MODE=demo RICHMAN_POLYMARKET_MODE=demo RICHMAN_RESEARCH_AUTO=0 \
  RICHMAN_RESEARCH_DB="$demo_dir/research.sqlite3" \
  "$python" -m uvicorn backend.app:app --host 127.0.0.1 --port "$1"
