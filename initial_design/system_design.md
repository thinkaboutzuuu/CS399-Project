# Blackboard agents for CIHI questions

A user gives three Microsoft AutoGen Core agents a question. They share findings on a public blackboard and can return a sourced explanation, a quantitative answer with a chart, or a focused question about a missing detail. Their default source is the `data/cihi.csv`. The bundled `data/synthetic_rates.csv` provides a small example on checkouts without the export.

With CIHI data, the agents can also explain a long-term care indicator to a family. For example, “Residents seem weaker. How do I explain our worsened number?” selects physical functioning as a possible match. The Query Agent retrieves the published indicator definition, Evaluation checks that it matches the requested measure, and Interaction drafts wording the user can say to the family. The answer identifies a match inferred from everyday wording and cites the CIHI definition. It explains what a group's rate can say and directs individual questions to the resident's own assessments. An unspecified “worsened” score can refer to several measures and prompts a clarification. These explanations run locally and require no API key.

## Run the prototype

From `Project/initial_design`, save one question in `query.in`, then run

```sh
./run.sh
```

The launcher uses the default dataset, prints the answer, and saves the same text in `query.out`. An accepted quantitative answer ends with one `Graph:` line. Open that PNG under `graphs/`. Family explanations, clarification requests, and insufficient-evidence results use text only. Use `./run.sh --trace` to see the agents' decisions and tool calls.

For a fresh checkout, set up the local Python environment once from this directory.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

You can also activate that environment and run the module from the project root. With no positional question or `--input`, it reads `initial_design/query.in`.

```sh
python -m initial_design "What was the net change in the falls rate between 2021 and 2024?" --trace
python -m initial_design "Show the antipsychotic use rate trend from 2021 to 2024."
python -m initial_design --max-queries 1 --trace
```

With `COHERE_API_KEY` set, the normal launcher uses a model-driven team. Run `./run.sh --live` to enter the key at a hidden prompt instead. Select a tool-capable model with `COHERE_MODEL`. Cohere receives the question, shared notes, and the selected source results. Python reads the CSV and creates graphs locally. With no key, or with `--offline`, local rules handle common requests. No key is needed for the Ontario pain example.

```sh
python -m initial_design --live --trace "Did the falls rate fall consistently from 2021 through 2024?"
```

## Chart selection and tool calls

Try one of these questions in `query.in`. A trend without dates uses the available years. For two indicators the default interval is their overlap. The tool pairs observations by fiscal start year and the evaluator checks coverage before plotting.

| Example question | Local chart choice | What to read |
| --- | --- | --- |
| Using the attached CIHI dataset, chart how pain among Ontario long-term care residents has changed over time. | Line with observed points | Uses Ontario's published **Experiencing Pain** rate for every available fiscal year. Asking for worsening pain selects the separate **Experiencing Worsened Pain** indicator. |
| At AgeCare — Trilogy in Ontario, how did improved and worsened physical functioning change in the most recent year? | Two lines on the same scale | Shows the two indicators for the home across the latest year and its predecessor. If the home is unnamed, a question about how both can rise still receives the definitions and a request for the home's name. |
| Show the falls rate trend from 2021 to 2024. | Line with observed points | Follow the annual path, including any reversal. |
| What was the net change in the falls rate between 2021 and 2024? | Two bars starting at zero | Compare the endpoints without implying a path between them. |
| Show the relationship between falls rate and antipsychotic use rate from 2021 to 2024. | Scatterplot | Each fiscal year supplies an x–y pair. Years with identical rates share a position. The text reports descriptive Pearson correlation for three or more nonconstant pairs. |
| Does the falls rate look random from 2021 to 2024? | Unconnected points by year | Inspect the observed spread. Testing randomness requires additional statistical assumptions. |
| What was the falls rate in 2024–2025? | Sequential 100-dot grid | Read the exact percentage and its share of the grid. Each dot encodes one percentage point, with a partial fill for a fractional point. |

In model-driven runs, Interaction chooses whether to plot and which visual encoding suits the question. Its drawing tool takes a source evidence ID and chart type. For raw CSV rows it also takes the names of two retrieved columns. Matplotlib uses the observations already on the board. The filename comes from the completed file write. `--graph-dir DIRECTORY` selects a different destination.

The chart rules apply three findings from experimental research.

- Zacks and Tversky found that readers associated lines with trends and bars with discrete comparisons. This motivates distinguishing a full annual path from a two-endpoint question. [Bars and Lines: A Study of Graphic Communication](https://doi.org/10.3758/BF03201236)
- Rensink studied how viewers perceive correlation from the positions of points in scatterplots. For paired rates, each axis here represents a measured variable. Using year on one axis to inspect variation is a separate design choice for this tool. [The Nature of Correlation Perception in Scatterplots](https://pmc.ncbi.nlm.nih.gov/articles/PMC5486871/)
- Xiong and colleagues found lower errors for several ordered icon arrangements than for random arrangements when participants estimated proportions. The graph fills equal dots in reading order and labels the exact rate. The dots represent a percentage scale, including for CIHI's risk-adjusted rates. [Investigating Perceptual Biases in Icon Arrays, CHI 2022](https://doi.org/10.1145/3491102.3501874)

## Reading Gwen’s diagram

| Sketch steps | Implemented exchange |
| --- | --- |
| 1–2 · User → Interaction → Blackboard | The user’s text opens a fresh board. Interaction posts the requested metric or metric pair, reporting period, and analysis. An unsupported request produces a clarification. |
| 3–5 · Blackboard → Query ↔ Data | The control loop activates Query with the current board. Query reads the requested years from the CSV-backed table. It alone has access to the observations in that table. |
| 6–7 · Query → Blackboard → Evaluation | Query posts both its claim and the observations used to compute it. Evaluation reads the claim, query, and evidence together. |
| 8 · Evaluation → Blackboard | Evaluation posts acceptance, a request for annual evidence, or an explanation of insufficient evidence. A request for more evidence makes Query eligible to run again. |
| 9–10 · Blackboard → Interaction → User | Interaction reads the verdict. For an accepted quantitative request it plots the checked observations and reports the answer, evidence, and graph filename. |

The central design choice is that an agent can see *why* another lookup was requested. The first claim, the evaluator’s feedback, and the replacement evidence all survive on the same board. The retry is my interpretation of the feedback arrow in [Gwen’s original sketch](../docs/diagrams/Gwen%27s_init_design.png).

## Blackboard and control unit

`deliberation.py` implements the model-driven control unit. At each scheduling decision it shows the model the user’s original question, role descriptions, remaining source reads, and public record of findings and feedback. The model calls `assign` with a contributor and an objective. That contributor sees the same board, chooses its own tools, receives the actual results, and can take another action or yield. The next assignment is decided afresh. Query can discover indicators and places, look up one or two published rates, retrieve official definitions, or select columns and filter rows in the full CSV, including measures outside the long-term care rate index.

Evaluation can post a specific evidence gap or endorse a conclusion with source IDs. Interaction can draw from those observations, publish the reviewed answer and evidence, or ask for a missing detail. The trace records assignments and tool results. Each run owns its own board and has bounded scheduling and source reads. An unsuccessful model run can still return a supported answer from the local tools. The local path in `agents.py` uses a deterministic scheduler and defaults to two data lookups. The model-driven path defaults to eight.

The scheduling decision follows the linked implementation’s use of the current board and role descriptions. Attributed tool results serve as public messages, and Evaluation checks readiness against retrieved sources. This implementation uses the project's three AutoGen roles. [Reference scheduler](https://github.com/lightflow16/sde_project_bMAS/blob/b2c5bcc55333cac112d1df5c136910a335360fea/bMAS/control_unit/scheduler.py) · [Reference blackboard](https://github.com/lightflow16/sde_project_bMAS/blob/b2c5bcc55333cac112d1df5c136910a335360fea/bMAS/blackboard/blackboard.py) · [Reference experiment loop](https://github.com/lightflow16/sde_project_bMAS/blob/b2c5bcc55333cac112d1df5c136910a335360fea/bMAS/experiment_runner/run_experiment.py)

## What counts as a trend

`trends.py` treats a **net change** as the end rate minus the start rate, in percentage points. A **trend** also asks about the path between them. For a trend, the evaluator requires one observation for every requested year, including both endpoints. It checks the posted difference and annual pattern against those observations. Rates use decimal arithmetic. Direction is descriptive and comes from consecutive annual changes. It carries no implication of statistical significance or causation.

With `--data data/synthetic_rates.csv` from the project root, the endpoints are 18.0% and 15.0%. They support a net decrease of 3.0 percentage points. Evaluation requests annual evidence, and Query posts 18.0%, 16.5%, 17.0%, and 15.0%. The rise in 2023 explains the accepted description **changed direction**. For a net-change request, those interior years are unnecessary. For a two-year trend spanning consecutive years, the endpoints already give full annual coverage.

A missing endpoint ends the run as `insufficient`. A missing interior year discovered on the full read also returns `insufficient`. With a one-lookup budget the system reports when it could only check the endpoints. It never fills gaps by interpolation.

## Data boundary and verification

The rate index keeps published unsegmented, risk-adjusted long-term care percentages separately for each national, provincial/territorial, health-region, corporation and facility series. A province query uses its published provincial row. The selected reporting place appears in the answer, source and figure. A question without a place ordinarily uses Canada. A reference to an unnamed home calls for the home's name. Years refer to fiscal **start** years, so 2024 selects 2024–2025. Exact duplicate export records count once and suppressed values leave gaps. The raw-row tool can inspect other columns and measures directly in the same export.

Supply another CIHI export or a simple CSV with `--data path/to/rates.csv`. For the simple format, the exact header is `metric,year,rate`. Each row represents one annual percentage, from 0 to 100 inclusive, for one metric and four-digit year. The loader normalizes metric names to lowercase, rejects duplicate metric–year pairs, and validates values before the agents start. The evaluator checks consistency with the posted observations. It cannot establish source quality or whether a denominator changed.

The offline CIHI path matches indicator names, everyday terms, places and time expressions independently. It handles common trend, latest-rate, comparison and family questions. New investigative workflows can be composed from the model tools without adding a sentence pattern. Board state and the data index are in memory for the duration of one run.

Run the regression suite from the repository root:

```sh
python -m unittest -v initial_design.test_system
```

The tests exercise the AutoGen runtime, evidence-request loop, endpoint-only and consecutive-year fast paths, missing data, exhausted budget, unsupported filters, model response validation, and rejection of an inconsistent claim. The model-path test uses AutoGen’s replay client so it runs without credentials.
