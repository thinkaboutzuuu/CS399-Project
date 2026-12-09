# CS399 Long-Term Care Dashboard and Mediator Prototypes

## Project layout

- [`frontend/`](frontend/README.md) contains the React dashboard. It calls `dashboard_server.py` in the project root.
- [`initial_design/`](initial_design/system_design.md) contains the blackboard agents, CIHI analysis, and chart generation used by the dashboard.
- [`john_mediator/`](john_mediator/START_HERE.md) contains the mediator and Site A handoff prototypes.
- [`data/`](data/) contains the two long-term care comparison workbooks and the bundled sample. See the [CIHI data notes](docs/cihi-data-notes.md) for the workbook layouts and coverage findings.
- [`docs/diagrams/`](docs/diagrams/) contains the design diagrams. [`archive/mediator-demo/`](archive/mediator-demo/) contains the early demo log. The original `initial_test/` code moved to `john_mediator/`.

## Run the dashboard

Put the local export at `data/cihi.csv`. The dashboard loads `data/synthetic_rates.csv` if the export is absent. Install the Python and frontend dependencies from the root if you have not already done so.

```bash
python3.12 -m venv initial_design/.venv
initial_design/.venv/bin/python -m pip install -r requirements.txt
npm --prefix frontend ci
```

Start the API from the project root, then start Vite in a second terminal.

```bash
initial_design/.venv/bin/python dashboard_server.py --offline
npm --prefix frontend run dev
```

Open the local address printed by Vite. See the [dashboard guide](frontend/README.md) for Cohere mode.

## Test the dashboard and Python workflows

From the project root, run the Python tests and build the frontend.

```bash
initial_design/.venv/bin/python -m unittest initial_design.test_system john_mediator.handoff.test_workflow
npm --prefix frontend run build
```

These checks run without a Cohere key. The live acceptance tests are opt-in. [Live test instructions](john_mediator/README.md#acceptance-tests)

For a manual check, start both dashboard services as shown above and enter **Show how pain among Ontario long-term care residents has changed over time.** With the local CIHI export, the dashboard should show the Ontario summary, annual evidence, and a line chart. Without that export, the API loads the bundled sample. In that case, ask **Show the falls rate trend from 2021 to 2024.**

## Run the mediator demo

Install Python 3.12, then run this command from the repository root.

```bash
./john_mediator/run_demo.sh
```

The launcher creates a virtual environment, installs dependencies on the first run, and writes a log under `john_mediator/outputs/`. The default demo runs without an API key. See the [demo guide](john_mediator/mediator_demo/README.md) for route options and optional Cohere integration.

## Query the local CIHI export from the terminal

With `data/cihi.csv` in place, the blackboard agents can look up published long-term care rates. Put a question in `initial_design/query.in` and run the following from the project root.

```sh
./initial_design/run.sh --trace
```

The falls-rate demo also reads its two national indicators from this file. For a handoff about a particular indicator, facility, or reporting period, the sender can select CSV rows as cited sources. [CIHI handoff example](john_mediator/README.md#use-rows-from-cihicsv)
