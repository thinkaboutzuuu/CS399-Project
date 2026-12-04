# CS399 Mediator Prototype

For the Site A handoff and the earlier falls-rate demo, see the [guide to running and testing the programs](john_mediator/START_HERE.md).

This Python demo compares direct agent-to-agent messaging with a route that checks and rewrites the query before forwarding it to the receiver.

## Run locally

Install Python 3.12, then run this command from the repository root.

```bash
./john_mediator/run_demo.sh
```

The launcher creates a virtual environment, installs dependencies on the first run, and writes a log under `john_mediator/outputs/`. The default demo runs without an API key. See the [demo guide](john_mediator/mediator_demo/README.md) for route options and optional Cohere integration.

## Using the local CIHI export

With `cihi.csv` in the project root, the trend Query Agent can look up Canada's annual risk-adjusted long-term care rates. Run the following from the project root after setting up the demo environment.

```sh
john_mediator/mediator_demo/.venv/bin/python -m initial_design --trace
```

The falls-rate demo also reads its two national indicators from this file. For a handoff about a particular indicator, facility, or reporting period, the sender can select CSV rows as cited sources. [CIHI handoff example](john_mediator/README.md#use-rows-from-cihicsv)
