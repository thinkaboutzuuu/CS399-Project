# Reading `deliberation.py`

Start with `collaborate()` near the bottom of the file. It runs one live dashboard request and returns a `Board` to `agents.run()`. Most of the methods above it belong to `Workspace`. They are the tools and state that the live workflow uses. [Live entry point](../initial_design/agents.py#L182) · [Scheduler](../initial_design/deliberation.py#L1093)

## The two loops

```mermaid
flowchart TD
    A[Dashboard question] --> B[Create one Workspace]
    B --> C[Coordinator picks an action]
    C -->|Direct tool call| D[Validate and run the tool]
    C -->|assign| E[Specialist runs its own tool loop]
    D --> F[Record result on the shared board]
    E --> F
    F -->|More work needed| C
    F -->|Answer ready| G[Return the Board]
```

`collaborate()` runs the **outer loop**. Each turn, it sends the model the current board and available tool definitions. The coordinator can run a tool directly or call `assign(role, task)`. The scheduler waits for the assigned role to return, then reads the updated board. [Coordinator loop](../initial_design/deliberation.py#L1093)

`Collaborator.act()` runs the **inner loop** for Query, Analysis, Evaluation, or Interaction. Each role uses the same model client with its own prompt and tool list. A specialist gets up to six turns per assignment. Tool results go into its conversation and onto the shared board. Calling `post()` or successfully endorsing or publishing a result yields control to the scheduler. [Specialist loop](../initial_design/deliberation.py#L1056)

## What the agents share

`Workspace` is the mutable state for one request. `posts` records who did what. `findings` maps IDs such as `E1` to `Finding` objects, which can hold structured rates, source rows, definitions, or a home report. `intent` records the scope inferred by the coordinator, as an optional free-form goal, success criteria and deliverables. `draft`, `approved`, `graph`, and `answer` track progress toward delivery. `state()` turns the relevant parts into JSON for the model. [Workspace](../initial_design/deliberation.py#L114) · [Model-visible state](../initial_design/deliberation.py#L267)

## Follow a tool call

Suppose Query needs to compare Baycrest with other Ontario homes. In a configured live run, `request_action()` puts the tool schemas in the prompt, and the model can return:

```json
{
  "tool": "lookup_peer_comparison",
  "arguments": {"place": "Baycrest", "scope": "province"}
}
```

1. `request_action()` parses the JSON into an AutoGen `FunctionCall`. `tools()` determines which functions the current role is allowed to use. [Request format](../initial_design/deliberation.py#L192) · [Tool registry](../initial_design/deliberation.py#L1000)
2. `execute()` checks the tool name and arguments, then calls `FunctionTool.run_json(...)` to run the registered Python function. `lookup_peer_comparison()` resolves the home, counts a source read, and delegates the calculations to `home_reports.py`. [Tool execution](../initial_design/deliberation.py#L1011) · [Peer calculation](../initial_design/home_reports.py#L125)
3. `remember()` stores the structured result under an evidence ID. The model receives a result such as `[E1] …` and can cite that ID later. [Evidence storage](../initial_design/deliberation.py#L303)

The current registry exposes predefined functions for data lookup, calculations, and charts. The JSON above requests one of those functions by name.

## Working with all reporting homes

`analyze_rates` uses the indexed facility rates in the selected workbook. For example, this action computes provincial medians for one reporting period.

```json
{"tool":"analyze_rates","arguments":{"metrics":["falls rate"],"year":2024,"group_by":"province","statistic":"median","order":"ascending"}}
```

[The calculation](../initial_design/analysis_tools.py) filters the cohort, excludes missing rates, computes unweighted statistics and sorts each indicator separately before applying the display limit. Coverage includes the number of additional groups tied at the cutoff. For charts, use one indicator and the returned column names. A ranking describes reported results and cannot establish statistical significance.

For multiple measures, the tool computes the intersection of first-ranked groups across all eligible observations **before** it shortens the displayed table. The overlap includes the number of groups with all measures. Results can tie and the intersection can be empty.

### Custom calculations

Query, Analysis and the coordinator can use `run_sql` on the selected workbook. The first call creates an in-memory SQLite database. The request shares this database across roles and closes it at the end. The `rates` table contains reported facility percentages with fiscal start years. The `worksheet` table contains the selected workbook's source fields as text, including blanks. Check suppression labels before numeric casts.

```sql
SELECT province, year, count(*) AS homes, round(avg(rate), 2) AS mean_rate
FROM rates
WHERE metric = 'falls rate'
GROUP BY province, year
ORDER BY province, year
```

This example computes an unweighted mean across reporting facilities. To use published provincial values, check whether the source contains the corresponding reporting level. The [workspace](../initial_design/data_workspace.py) permits read-only queries with approved SQLite functions and bounds computational work. The SQL runs over the full data before the display limit applies. Inspect the query and truncation flag before using the output.

### Preserving the scope of a rate question

The board checks the active workbook and the conversation before calling a model. [`resolve_view()`](../initial_design/facility_views.py) records the named homes, measures, fiscal start years and optional peer cohort in `requested_rate_table`. A short follow-up can change one selection and inherit the others from the selected card or the last successful request. A model can supply an indicator when the reader used an unfamiliar phrase.

An undated rate question keeps the annual history. [`selected_years()`](../initial_design/questions.py) distinguishes a fiscal label, a list of years, a continuous range and a latest reading. The same function resolves date wording for population peer reports. Missing observations keep their position in the table and interrupt the chart line. Combining annual percentages would require additional denominator data.

Before the first model request, `coverage_board()` checks whether any selected rate exists in the requested years. A confirmed gap ends the run with `route="coverage"`, the actual reporting years and the original selection for follow-ups. The scheduler skips retries and offline recovery for this result. If the model first needs to identify a measure, the rate tool performs the same check after resolving it. A year guessed by a model cannot trigger a gap for an undated request.

If the selection has data but a model repeatedly sends invalid lookup arguments, the scheduler can retrieve the resolved table once and pass it to Evaluation. Partial tables retain gaps. A change between two available observations only describes that interval.

When a live agent requests a rate lookup, `execute()` checks the request against the reader's selections. An agent's guessed year cannot shrink the resulting table. Equivalent lookups share an evidence ID. Evaluation sees the verified table, and the answer, chart and evidence use the same observations. Offline execution calls `read_view()` directly. Specialized calculations such as rankings and correlations have their own tools.

### Comparing named homes

The board provides fiscal start years in which all named facilities reported at least one common indicator. For an undated head-to-head comparison, the dashboard shows the homes side by side across the reporting history. A request for the latest comparison selects the latest shared year. `lookup_peer_comparison` compares a facility with a cohort median.

`facility_report()` checks coverage before charging a read. It reuses equivalent reports after resolving facility names, measures and the year. If facility lookups stall on a standalone undated request with several named homes, the scheduler can provide their common table to Evaluation. The reviewer still decides whether this evidence answers the question. The scheduler skips this recovery for explicit calendar years, follow-ups and selected cards.

### Checking peer comparisons

For questions about a whole population, omit `place` from `lookup_peer_comparison` and pass indicator names in `metrics`. The default cohort is each home's province or territory. Use `scope="all"` for a workbook-wide reference group. [The population calculation](../initial_design/analysis_tools.py) sorts reporting facilities by rate once per cohort and measure. For each facility it skips that row when selecting the middle one or two values. This gives the median of the *other* facilities, even when values tie. A home with no other reporters in its cohort has no comparison.

The population tool defaults to the full history and respects explicit years. A standalone population question about significance gets the user's reporting window even if the model guesses a snapshot on its first call. The tool expands a broad topic to related measures using the dataset's indicator names. It keeps the full comparisons locally and sends a summary for review. [The analysis](../initial_design/peer_analysis.py) computes annual gaps, checks persistence across years, and separates a descriptive ranking from a statistical screen. [The renderer](../initial_design/peer_report.py) makes a chart and a standalone searchable report. The dashboard receives only the filenames, findings, limitations and conclusion. See [the statistical assumptions](agent-loop-evaluation.md#multi-year-screening).

The model chooses the reports to cite. For each cited peer comparison, `HomeReport.peer_facts()` keeps the facility, province or workbook cohort, fiscal year, measure, home rate, median and reporting count together. `compare_rates()` subtracts the median from the rate using decimal arithmetic. A negative result means below the median. Whether that is favorable depends on the indicator. Missing values remain unavailable and an equal pair is a tie.

`Workspace.checked_wording()` uses these rows for the draft, endorsement and delivery, including partial answers. Peer results use calculated wording even if the model suggests its own summary. A peer median supplies no test of significance. Other model prose has a conservative language check for unsupported statistical claims. That check is a safeguard for common phrases, not a general proof of every natural-language statement.

## From evidence to a finished answer

The coordinator can go straight to a tool. For more complex questions, `set_intent()` accepts a goal and optional free-text criteria and deliverables. The model can revise them. The live prompt leaves earlier classification flags out of the schema. Calls from older clients can still request explicit coverage checks.

When the coordinator calls `finish(answer, references)`, `check_evidence()` checks the evidence IDs and any applicable coverage requirements. For custom SQL projections, Evaluation reviews the query and its results because the output can omit fields used in the calculation. Successful validation stores a draft and triggers an Evaluation assignment. Evaluation can approve revised wording with `endorse()` or `post()` a gap for the coordinator to address. [Intent and evidence checks](../initial_design/deliberation.py#L660) · [Draft submission](../initial_design/deliberation.py#L884)

`publish()` checks the approved references and required deliverables. If a requested chart is missing, the scheduler can assign Interaction to draw it from cited evidence. Once ready, `deliver()` attaches the evidence and chart to the answer that the dashboard receives. [Publishing and delivery](../initial_design/deliberation.py#L853)

## What happens when a call fails

`execute()` returns the error to the model so it can change the arguments or choose a different tool. Repeating a source call with the same arguments returns its previous error or evidence ID from `source_actions`. The tool stays available with changed arguments. The next request includes the failed arguments and feedback in `correct_or_change_previous_action`. If the run stalls and the board has enough context, `recover_stall()` can make one focused handoff. A run can return a partial result, a clarification, or an insufficient result when the full answer is unavailable. `agents.run()` handles any subsequent offline recovery. [Repeated calls](../initial_design/deliberation.py#L1011) · [Stall recovery](../initial_design/deliberation.py#L1131) · [Offline recovery](../initial_design/agents.py#L195)

The scheduler checks whether the evidence, plan, draft, graph or approval changed. A live session stuck on catalog discovery can hand off to Query even without a saved plan or named home. With evidence on hand, a repeated lookup or extra search after a calculation can trigger an early Evaluation handoff. Evaluation can synthesize directly from evidence or identify a missing computation. If the reviewer exhausts its retries without feedback, the scheduler can return a calculated summary as partial with an explicit warning.

## Workspace attributes

| Attribute | What it stores |
| --- | --- |
| `question`, `history`, `context` | The original question, prior turns, and any selected dashboard card. |
| `table`, `directory`, `budget` | The indexed dataset, chart output folder, and source-read allowance. |
| `posts`, `findings` | The chronological activity log and the evidence records indexed by ID. |
| `row_searches`, `report_searches`, `source_actions` | Caches of normalized row lookups, facility reports and previous source calls. |
| `last_failure` | Most recent rejected action, its arguments and validation feedback for correction. |
| `repeated_source`, `yielded` | The repeated tool's name and the flag that returns control from a specialist to the coordinator. |
| `intent`, `draft`, `approved` | The optional plan, proposed wording with evidence IDs, and endorsed wording with evidence IDs. |
| `database`, `scope` | The lazy SQL workspace and optional explicit evidence coverage checks. |
| `completion_gap` | A message about something still needed, such as a missing chart or an unfinished review. |
| `graph`, `answer`, `route` | The chart and its evidence ID, the final response, and the route for delivered analysis or a home report. |
| `source_reads`, `model_requests` | Separate counts for budgeted lookups and model API calls. |
| `text_actions`, `require_review`, `provider_name` | Whether tool selection uses JSON text, whether a draft needs review without a plan, and the label used in diagnostics. Both configured providers request JSON object output on the text path. |
| `metric_aliases`, `metric_search` | Known indicator labels and the index used for name matching. |
| `resolutions`, `ambiguities`, `resolved_question`, `named_places` | Clear spelling corrections, possible competing matches, the corrected wording, and recognized reporting places. |
| `trace` | An optional function that receives posts and model progress events. |

## Method reference

| Methods | What they do |
| --- | --- |
| `encoded()`, `state()` | Serialize data as JSON. `state()` builds the board snapshot the model sees. |
| `add_post()`, `record()`, `post()` | Append a board entry, log a tool result, or let a specialist leave a note and yield. |
| `call_model()`, `request_action()` | Send a model request, report progress while waiting, and interpret the model's chosen action. |
| `match_places()`, `resolve_mentions()`, `apply_resolutions()` | Find place names, identify spelling corrections or ambiguities, and apply clear corrections. |
| `catalog()`, `metric()`, `place()`, `facility()` | Discover published labels and resolve tool arguments. `facility()` requires a home-level match. |
| `lookup_rates()`, `lookup_definitions()` | Retrieve a numeric rate series or a published indicator definition. |
| `indicator_table()`, `indicator_series()`, `lookup_peer_comparison()` | Build a same-period table, a multi-year table, or a peer comparison. |
| `row_filter()`, `latest_common_rows()`, `read_rows()` | Normalize filters, select a fiscal year shared by the requested places when applicable, and read the selected columns. |
| `spend_read()`, `remember()`, `remember_report()` | Charge the lookup budget, store evidence and give it an ID, or turn a home report into a finding. |
| `run_sql()`, `analyze_rates()` | Run custom SQL or grouped statistics over the selected workbook. |
| `model_result()`, `progress()`, `needs_review()` | Compact tool responses, compare board state and decide whether to request review. |
| `set_intent()`, `observations()`, `check_evidence()` | Record the scope, extract which places, indicators, and years the evidence covers, and check that coverage against the scope. |
| `finish()`, `endorse()` | Submit a draft for review and record the reviewed wording with its evidence IDs. |
| `draw_graph()`, `publish()`, `deliver()` | Render a chart from evidence, check deliverables, and assemble the final response. |
| `report_gap()`, `clarify()` | Return partial evidence with a stated gap, or ask the user for a missing detail. |
| `source_methods()`, `tools()`, `execute()` | List source functions, choose which tools a role gets, and validate and execute a selected call. |
| `Collaborator.act()` | Run a specialist's assignment using its role, model client, shared workspace, and allowed tools. |
| `collaborate()` and its helpers | Run the coordinator loop. `assign()` constructs the role and task. `delegate()` dispatches and waits for it. `reply()` handles simple conversation. `recover_stall()` can make one focused handoff when progress stops. |

`Assignment` carries a role and task. `Finding` contains model-facing text, optional data and rendering fields. `EvidenceScope` carries optional coverage checks for older structured requests. See [design references and evaluation](agent-loop-evaluation.md) for the motivation and test procedure.

## Regional analysis and recovery

A province can select a group of facilities even when there is no provincial total in the workbook.
For a question naming a workbook province without a specific facility, facility view, or existing
population peer request, `Cohort.discover` resolves the selected regions and fiscal start years.
The board distinguishes requested years from reporting years. The home count includes sites with
any observation in that window. The count eligible for a particular calculation can be smaller.

The coordinator can describe a method in `set_intent(goal, criteria)`. For a new regional plan
without findings, this hands work to Analysis. Agents see the same selection and tool schemas.
Single-home and snapshot tools are omitted for this path. Analysis can use `run_sql` over
`cohort`, inspect the result, correct its SQL, and post an evidence ID. The full `rates` and
`worksheet` tables are still available for comparison groups and extra fields. Evaluation should
check the actual SQL, including grouping, denominators, exclusions and units, before endorsing
a draft. The SQL is included with supporting evidence for cohort calculations.

The SQLite aggregate `slope(y, x)` estimates least-squares change per unit of x. It returns
NULL with fewer than two distinct usable x values. In `cohort`, `favorable_rate` reverses the sign
for lower-is-better measures so positive annual slopes indicate improvement. The full
`rates` table also exposes this numeric field. The separate `direction` column contains text.
SQLite silently treats these labels as zero in multiplication, so the workspace rejects direct
arithmetic on them and prevents CTEs from hiding the source tables. These checks catch common
mistakes and leave the interpretation of the calculation to the reviewer.

For a regional selection, `cohort_trends` stores each facility and metric's slope as
`annual_change` with the first year, last year and distinct reporting-year count. This is
computed over observed rates, so check coverage before comparing uneven histories. A home can
have a high average rate and a declining trend. The model chooses
the calculation. No default composite score is assigned to a facility.

Run `initial_design/.venv/bin/python -m initial_design.benchmark_cohort` from the project root
to replay the five-year Ontario example on both workbooks. Only the model replies are scripted.
The benchmark checks the SQL results against an independent Python calculation, including
ranking order, eligible count and rounded scores. It gives each of nine measures equal weight
and requires all five annual rates per measure. This choice excludes incomplete histories and
can hide differences between indicators. The replay tests execution and handoffs. Live model
selection and interpretation need a separate run with a configured provider.

## Association evidence

SQLite `corr(x, y)` gives a descriptive Pearson coefficient over non-null pairs.
A join can repeat facilities, so that number alone cannot support a significance claim.
For two facility indicators within a regional cohort, `test_correlation(metrics)` pairs
the reported rates by facility within each selected fiscal year. An unmatched rate is
excluded for that year only. A year with fewer than three pairs or a constant variable
is labeled untestable.

The tool compares the absolute Pearson coefficient with coefficients after shuffling
one rate across homes, assuming exchangeable homes under independence. It enumerates
all permutations for up to seven pairs. For larger samples it uses 19,999 random
permutations with a fixed seed and includes the observed pairing in the count. The
smallest simulated p-value is 0.00005. Holm adjustment covers the testable years in
the request, even when some homes recur across years. See the [SciPy pairing
test](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.permutation_test.html)
and [R adjustment methods](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/p.adjust.html).

The reviewer cites the computed evidence ID. The dashboard renders the verified counts,
coefficients and test decisions from that evidence. The results describe cross-sectional
relationships between homes. A shared operator or regional clustering can weaken the
exchangeability assumption. This analysis does not estimate a within-home change or a
resident-level drug effect.
