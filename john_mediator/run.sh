#!/usr/bin/env bash
set -euo pipefail

mediator_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_bin="$mediator_dir/mediator_demo/.venv/bin/python"

case "${1:-help}" in
    help|--help|-h)
        echo "Run from the Project directory:"
        echo "  ./john_mediator/run.sh omitted       Run the Site A case with a missing feed"
        echo "  ./john_mediator/run.sh rates_only    Run with the two rates alone"
        echo "  ./john_mediator/run.sh restored      Run with the corrected October rate"
        echo "  ./john_mediator/run.sh result [FILE] Read the latest or a specific saved result"
        echo "  ./john_mediator/run.sh test          Run the offline tests"
        echo "  ./john_mediator/run.sh test-live     Test the actual model using a Cohere key"
        echo "  ./john_mediator/run.sh --input FILE  Ask a question with your own sources"
        echo "  Add --cihi 'COLUMN=VALUE' to select CIHI sources. Repeat for each filter."
        exit 0 ;;
esac
if [[ ! -x "$python_bin" ]]; then
    python3.12 -m venv "$mediator_dir/mediator_demo/.venv"
fi
if ! "$python_bin" -c 'import autogen_core, autogen_ext.models.openai' 2>/dev/null; then
    "$python_bin" -m pip install -r "$mediator_dir/mediator_demo/requirements.txt"
fi
export PYTHONPATH="$mediator_dir/..${PYTHONPATH:+:$PYTHONPATH}"
case "$1" in
    test) exec "$python_bin" -m unittest -v john_mediator.handoff.test_workflow.ReviewLoopTests ;;
    test-live) export RUN_LIVE_HANDOFF_TESTS=1
        exec "$python_bin" -m unittest -v john_mediator.handoff.test_workflow.LiveAcceptanceTests ;;
    result) shift; exec "$python_bin" -m john_mediator.handoff --result "$@" ;;
    omitted|rates_only|restored) exec "$python_bin" -m john_mediator.handoff --case "$@" ;;
    *) exec "$python_bin" -m john_mediator.handoff "$@" ;;
esac
