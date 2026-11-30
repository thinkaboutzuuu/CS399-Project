#!/bin/sh
set -eu
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo 'Set up initial_design from this directory with the following commands.' >&2
    echo 'python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt' >&2
    exit 1
fi

output=$(mktemp ./query.out.XXXXXX)
trap 'rm -f "$output"' EXIT
PYTHONPATH="..${PYTHONPATH:+:$PYTHONPATH}" .venv/bin/python -m initial_design \
    --input query.in --data ../cihi.csv "$@" > "$output"
cat "$output"
mv "$output" query.out
