# CS399 Long-Term Care Dashboard and Mediator Prototypes

## Project layout

- [`frontend/`](frontend/README.md) contains the React dashboard. It calls `dashboard_server.py` in the project root.
- [`initial_design/`](initial_design/system_design.md) contains the blackboard agents, CIHI analysis, and chart generation used by the dashboard.
- [`john_mediator/`](john_mediator/START_HERE.md) contains the mediator and Site A handoff prototypes.
- [`data/`](data/) contains the two long-term care comparison workbooks and the bundled sample. See the [CIHI data notes](docs/cihi-data-notes.md) for the workbook layouts and coverage findings.
- [`docs/diagrams/`](docs/diagrams/) contains the design diagrams. [`archive/mediator-demo/`](archive/mediator-demo/) contains the early demo log. The original `initial_test/` code moved to `john_mediator/`.

## Run the dashboard

### 1. Install and build

Install Python 3.12 and a Node.js LTS release, which includes `npm`. Open Terminal in the repository root, the folder containing this README and `dashboard_server.py`. The dashboard defaults to `data/cihi_ltc_with_hl.xlsx` and uses `data/synthetic_rates.csv` if the workbook is absent. [Python downloads](https://www.python.org/downloads/) · [Node.js downloads](https://nodejs.org/en/download)

Create the virtual environment once. If it already exists, skip the first command and reuse it.

```sh
python3.12 -m venv initial_design/.venv
initial_design/.venv/bin/python -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
```

### 2. Create and load a Gemini API key

Sign in to Google AI Studio, open **API Keys**, and create a key for your Google Cloud project. Copy the key. Check the project's access and quota if you plan to use the default model, `gemini-3.8-flash`. [Google AI Studio API Keys](https://aistudio.google.com/apikey) · [Google's key setup guide](https://ai.google.dev/gemini-api/docs/api-key) · [Gemini model pricing](https://aistudio.google.com/docs/pricing#gemini-3.8-flash)

In your macOS zsh terminal, run the following. Paste the key when prompted and press Return. The characters are hidden while you paste, and the key is available to programs started from this terminal. Keep the key out of source files and Git.

```zsh
read -rs 'GEMINI_API_KEY?Paste your Gemini API key and press Return: '
echo
export GEMINI_API_KEY
```

Opening a new terminal requires loading the key there again. For Bash, use `read -rsp 'Paste your Gemini API key and press Return: ' GEMINI_API_KEY` as the first command.

### 3. Start and verify live mode

If a dashboard server is already running, stop it with **Ctrl+C**. From the same terminal where you exported the key, run:

```sh
initial_design/.venv/bin/python dashboard_server.py --live
```

Wait for `Mode: Gemini gemini-3.8-flash` and **Open the dashboard at …**. Open the printed URL. The Python server serves the dashboard and API together. [Default dashboard URL](http://127.0.0.1:8000/)

With the CIHI export, submit **How does Sunnyside Home's quality of care compare with other LTC homes in Ontario?** Check **General Results** for a **Gemini response** label and **Evidence** for the facility rates and peer medians. With the sample file, try **Show the falls rate trend from 2021 to 2024.**

- If startup says `--live needs GEMINI_API_KEY`, load and export the key in the terminal that starts the server.
- If the dashboard shows **Local response**, check the server terminal for Gemini diagnostics. A 429 indicates a request or usage limit. Check your project's quota before retrying. [Google AI Studio usage](https://aistudio.google.com/usage)
- For a quick Gemini connection check, run `initial_design/.venv/bin/python -m initial_design --check-provider` in the terminal with the key loaded. It sends one test prompt and prints a diagnostic if Gemini rejects it. A comparison log entry with response mode `local_recovery` came from the offline fallback. [Gemini troubleshooting](https://aistudio.google.com/docs/troubleshooting)
- To choose another Gemini model, export `GEMINI_MODEL` with its API model ID before starting. To switch providers, follow the [Cohere setup](#run-live-with-cohere).

### Run live with OpenAI

Create an [OpenAI API key](https://platform.openai.com/api-keys) with access to the selected model.
[API billing is separate from ChatGPT](https://help.openai.com/en/articles/8156019).
In macOS zsh, enter the key at the hidden prompt. The connection check sends one fixed message without workbook data.

```zsh
read -rs 'OPENAI_API_KEY?Paste your OpenAI API key and press Return: '
echo
export OPENAI_API_KEY
export OPENAI_MODEL=gpt-5.4-mini
initial_design/.venv/bin/python -m initial_design --provider openai --check-provider --trace
```

After a successful check, start the dashboard in the same terminal.

```sh
initial_design/.venv/bin/python dashboard_server.py --dataset without-hl --live --provider openai --trace
```

Use `--dataset with-hl` for the other workbook. Select another Chat Completions model supporting JSON mode via `OPENAI_MODEL`.
For the [literature suite](#literature-questions), set `INITIAL_DESIGN_TEST_PROVIDER=openai` on the live test command.

### Run live with Cohere

1. Complete [Install and build](#1-install-and-build) from the repository root.
2. Sign in to the Cohere dashboard, open **API Keys**, and copy an existing key or create a trial key. [Cohere API Keys](https://dashboard.cohere.com/api-keys)
3. If the dashboard is running, press **Ctrl+C** in its terminal. In the same macOS zsh terminal, run the commands below. Paste your key when prompted and press Return. The characters stay hidden. In Bash, use `read -rsp 'Paste your Cohere API key and press Return: ' COHERE_API_KEY` as the first command.

```zsh
read -rs 'COHERE_API_KEY?Paste your Cohere API key and press Return: '
echo
export COHERE_API_KEY
initial_design/.venv/bin/python dashboard_server.py --live --provider cohere
```

Wait for `Mode: Cohere command-r-08-2024` and open the printed dashboard URL. Submit **Hi** to check the connection and look for **Cohere response** in General Results. Ask **How does Sunnyside Home's quality of care compare with other LTC homes in Ontario?** to test a multi-agent analysis with an evidence table. The key is available to programs started from the terminal where you exported it. Load it again when using a new terminal.

- To select another Cohere model, export `COHERE_MODEL` with its API model ID before starting. [Cohere model catalog](https://docs.cohere.com/docs/models)
- If startup reports a missing key or the server reports HTTP 401, check that a valid key is exported as `COHERE_API_KEY` in that terminal.
- If the dashboard shows **Local response**, check the server terminal for the provider diagnostic. A 429 indicates a request or usage limit. A dashboard question can generate several Cohere calls as the agents coordinate. [Cohere rate limits](https://docs.cohere.com/docs/rate-limits)

### Offline mode

```sh
initial_design/.venv/bin/python dashboard_server.py --offline
```

### Compare the LTC datasets

Run the two dashboard instances in separate terminals. If you already have a virtual environment, rerun `initial_design/.venv/bin/python -m pip install -r requirements.txt` to install the Excel reader. Rebuild the frontend with `npm --prefix frontend run build`.

```sh
initial_design/.venv/bin/python dashboard_server.py --dataset with-hl --offline
initial_design/.venv/bin/python dashboard_server.py --dataset without-hl --offline
```

Open [With HL](http://127.0.0.1:8001/) and [Without HL](http://127.0.0.1:8002/). Both instances use the same application and load the named workbook in `data/`. Each app appends the question, conversation context, answer, evidence, result status, model settings, and elapsed time to `outputs/ltc-comparison/<dataset>/queries.jsonl`. Charts are stored in the same run directory under `graphs/`. Use `--output-dir PATH` to start a fresh recording directory for a batch.

In live mode, the configured model chooses from the available tools for the selected Excel file. It can reuse existing evidence, produce a chart, finish the answer, or enlist another agent for review. Compare runs recorded as `mode: model` to measure live performance. Offline mode can answer common rate and trend questions with its local tools.

Ask the same questions in the same order, starting with a fresh conversation in each instance. For a shared-rate check, ask **What was the falls rate at Sunnyside Home in 2024–2025?** Both workbooks carry the same home-level rates. They contain facility observations, so use named homes or comparisons with reporting peer homes.

For a named home's rate, leave the date open to get annual results and a chart. Try **What percentage of residents experienced worsening pain at Baycrest?** Then ask **What about 2022–2023?** to narrow the same measure to one fiscal year. **Latest available** selects the most recent reported period. **From 2021 to 2023** includes three fiscal start years, while **2021 and 2023 only** selects two. Add **text only** to skip the chart.

Broad home profiles cover all available indicators. The dashboard displays each year's published risk-adjusted rate separately. Missing or suppressed observations stay blank. The workbooks lack the resident counts needed to calculate a combined percentage across years.

When none of the requested years have observations, the dashboard shows **Workbook coverage check** with the available fiscal years. For a named home, follow up with **Show the available years instead** to inspect that history. A partially covered range retains its missing values and identifies which years support the comparison. In the query log, `route: coverage` means the source check established a data gap. The answer keeps `status: insufficient` because the requested comparison could not be made.

For questions that use the extra fields, replace `--offline` with `--live` in both commands and use the same provider and model. Try **What are the published confidence interval limits for Sunnyside Home's falls rate in 2024–2025?** The live agents can look up the workbook's available columns. Check the logged response mode to identify any runs that recovered offline.

The dashboard shows progress and elapsed time while agents work. Select **Stop** to cancel the current query and keep the dashboard running. Stopped queries are logged with status `cancelled`. Live model requests use no client timeout.

Launch the dashboard with `--trace` to see its public blackboard in the server terminal. The trace prints agent assignments, tool results, answers, and the name of the agent waiting on the provider. While a provider call is pending, it reports the elapsed wait every 30 seconds.

For a separate terminal run, select the same dataset with `python -m initial_design` and capture its output.

```sh
initial_design/.venv/bin/python -m initial_design --dataset with-hl --offline --trace "What was the falls rate at Sunnyside Home in 2024–2025?" > with-hl.txt
initial_design/.venv/bin/python -m initial_design --dataset without-hl --offline --trace "What was the falls rate at Sunnyside Home in 2024–2025?" > without-hl.txt
```

### Investigate peer outcomes

Try **Which LTC homes have significantly worse pain outcomes than their peers?** in a fresh conversation. Select **Explore all sites and years** to open the printable report. Search for a facility, filter by measure or flag, and inspect the yearly rate, peer median, gap and peer count. The first screen uses all available years. Ask for a specific fiscal year to narrow the comparison.

The report tests for repeated extreme ranks. Review [the analysis method and assumptions](docs/agent-loop-evaluation.md#multi-year-screening) before interpreting a flag. Both live and offline modes use the same calculation. To reproduce it without an API key, run

```sh
initial_design/.venv/bin/python -m initial_design --dataset without-hl --offline "Which LTC homes have significantly worse pain outcomes than their peers?"
```

### Repair an existing macOS Python environment

An existing environment can break if a later `python3.12 -m venv` run uses a different Python installation. If pip crashes during startup with `tb_frame` or if `ensurepip` fails, check where `initial_design/.venv/bin/python3.12` points with `ls -l`. If it points to the python.org framework, repair the environment with that same interpreter.

```sh
/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 -m venv --without-pip initial_design/.venv
initial_design/.venv/bin/python -m pip check
```

## Test the dashboard and Python workflows

From the project root, run the Python tests and build the frontend.

```bash
initial_design/.venv/bin/python -m unittest initial_design.test_system initial_design.test_peer_analysis initial_design.test_literature john_mediator.handoff.test_workflow
npm --prefix frontend run build
```

These checks run without an API key. Live acceptance tests are opt-in. [Dashboard and agent live tests](initial_design/system_design.md#system-prompts-and-their-evaluation) · [Mediator live tests](john_mediator/README.md#acceptance-tests)

### Literature questions

Run the [seven manager questions](initial_design/test_literature.py) against both workbooks whenever changing the agent workflow. The default run exercises the offline dashboard. An expected failure identifies an unanswered question. Remove its marker when the offline answer passes. The live run uses the same questions with no expected failures. It sends 14 independent dashboard queries, which may each require multiple paid model calls.

```bash
initial_design/.venv/bin/python -m unittest -v initial_design.test_literature
RUN_LIVE_INITIAL_DESIGN_TESTS=1 INITIAL_DESIGN_TEST_PROVIDER=cohere initial_design/.venv/bin/python -m unittest -v initial_design.test_literature
```

Live responses and graphs are saved in `outputs/ltc-comparison/<variant>/literature/<provider>/`. The automated checks screen for missing content. For a quality evaluation, review each answer against the workbook and the following criteria.

| Case | What to verify |
|---|---|
| Worsening pain | The correct Baycrest measure and rate for every reported year, with the latest in context |
| Falls | Baycrest and an Ontario mean for matching years, the weighting used, and the direction of the difference |
| Direct comparison | All nine indicators, both homes, matched periods, missing values and favorable directions |
| Improvement | Five named Ontario sites, definition of improvement, five-year coverage, eligibility, weighting and ties |
| Association | Matched Ontario home observations, sample size, effect estimate, uncertainty, and appropriate handling of repeated years without inferring causality |
| Provincial benchmark | Explicit benchmark, favorable and unfavorable examples and a conclusion on consistency |
| Priorities | Specific gaps backed by comparisons and sensible next investigations without assuming causes |

For a manual check using an LTC workbook, enter **Show how the falls rate at Sunnyside Home changed from 2020 to 2024.** The dashboard should show annual evidence and a line chart. With the bundled sample, ask **Show the falls rate trend from 2021 to 2024.**

## Run the mediator demo

Install Python 3.12, then run this command from the repository root.

```bash
./john_mediator/run_demo.sh
```

The launcher creates a virtual environment, installs dependencies on the first run, and writes a log under `john_mediator/outputs/`. The default demo runs without an API key. See the [demo guide](john_mediator/mediator_demo/README.md) for route options and optional Cohere integration.

## Query long-term care rates from the terminal

Put a question about a named home in `initial_design/query.in` and run the following from the project root.

```sh
./initial_design/run.sh --trace
```

To test Gemini from the terminal, run `./initial_design/run.sh --live --trace`. The launcher prompts for a key if one is missing. It prints the answer and saves it to `initial_design/query.out`.

To run the same query with Cohere, use `./initial_design/run.sh --live --provider cohere --trace`. It uses `COHERE_API_KEY` or prompts for it in an interactive terminal.

The separate mediator demo uses the original export when available. For a handoff about a particular indicator, facility, or reporting period, the sender can select CSV rows as cited sources. [CIHI handoff example](john_mediator/README.md#use-rows-from-cihicsv)
