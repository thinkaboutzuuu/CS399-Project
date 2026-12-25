# DABstep local evaluation

Run from this directory with Python 3.10+ and its standard library. The questions, seven context files and scoring function are included. The runner reads local files and writes local results. No Hugging Face account, downloads or submissions are needed.

| Split | Easy | Hard | Reference answers |
| --- | ---: | ---: | --- |
| dev (default) | 3 | 7 | All 10 included |
| all | 72 | 378 | Adyen keeps all 450 labels private |

Six task IDs overlap between the two files. Treat each split independently. The full split supports prediction collection and scoring with a supplied local key. Hidden scores appear as JSON null. The development score measures a small sample and cannot reproduce the leaderboard score.

## Quick start

From the project root, run this smoke test with a constant “Not Applicable” prediction. It should score 1/10.

```sh
cd benchmarks/DABStep
python3 evaluate.py --demo
```

Score your own JSONL file with one prediction per selected task. For example, a file containing only `{"task_id":"5","agent_answer":"NL"}` works with the second command.

```sh
python3 evaluate.py --predictions predictions.jsonl
python3 evaluate.py --predictions one.jsonl --ids 5
```

## Choose a data layout

The default `--layout original` reads the seven files in `data/context`. Use
`--layout merchant` to pass `data/merchant` to the agent. It contains the two
Markdown guides and `dabstep.xlsx`. The Overview links to five merchant payment
tabs and four shared lookup sheets. All 30 profiles appear in `merchant_data`.
Each payment tab preserves all 21 columns and the original order within that
merchant. JSON arrays are stored as JSON text. The workbook reader uses openpyxl.
Use `--layout merchant_csv` for the separate CSVs in `data/merchant_csv/payments/`.

Run the sample SQL agent with the project's
Python environment from this directory and substitute your installed model ID.

```sh
../../initial_design/.venv/bin/python evaluate.py --model MODEL_ID --layout merchant --split dev
../../initial_design/.venv/bin/python evaluate.py --model MODEL_ID --layout original --split dev
```

Each merchant tab becomes a table. The SQL view `payments` combines them with
UNION ALL for questions covering multiple merchants. Custom commands receive
the selected directory in `context_dir` and must support its file format.
Saved prediction scoring uses task IDs and answers only. The summary records
the selected layout. Use the same split and filters for comparisons.

## Run an agent automatically

The included sample agent loads the five data files into SQLite and supplies the two Markdown documents and table schemas to a Chat Completions model. It allows up to 12 model turns per task and shows up to 50 rows per SQL query. A turn limit exhaustion yields a blank answer. Use a running local server with JSON mode and a context window sufficient for the manual and query history. Replace MODEL_ID with its installed model name. The default endpoint is http://localhost:11434/v1.

```sh
python3 evaluate.py --model MODEL_ID --level easy --limit 1
python3 evaluate.py --model MODEL_ID --split dev
python3 evaluate.py --model MODEL_ID --split all --out runs/full
```

Set `--base-url` for another compatible server. If it requires authentication, set `DABSTEP_API_KEY` in your shell. A remote endpoint receives benchmark prompts and retrieved data and may charge for calls.

To evaluate an existing agent, supply a command. The runner starts it once per question, with the current working directory inherited. It sends a single JSON object over stdin containing task_id, question, guidelines, level and the absolute context_dir. Return a single JSON object containing agent_answer on stdout. Send logs to stderr. Only context_dir should be used as the agent's data source. The command runs with your normal file access.

```sh
python3 evaluate.py --agent 'python3 my_agent.py' --split dev
python3 evaluate.py --agent 'python3 my_agent.py' --split all --level hard --limit 5
python3 evaluate.py --split all --predictions runs/full/predictions.jsonl --references my_key.jsonl
```

A supplied key must contain one record such as `{"task_id":"5","answer":"NL"}` for every selected ID. The runner rejects duplicate IDs and incomplete selections. Filters apply in source order before the limit. Use a fresh output directory for each run.

## Scoring and sources

Each run writes predictions.jsonl, scores.jsonl and summary.json under runs/ by default. Per-task files are flushed after each completed task. Adyen's original question_scorer compares the prediction with the reference, including its numeric tolerance, list matching and string normalization. The leaderboard reports mean correctness as a percentage separately for easy and hard. The runner adds overall accuracy across selected questions. The sample agent is a local example, independent of the LTC dashboard and the paper's baselines.

- [Paper](https://arxiv.org/abs/2506.23719)
- [Adyen dataset at the downloaded revision](https://huggingface.co/datasets/adyen/DABstep/tree/748a1d248461b19a2c10713b138e210be342b9b6). The original files are in data/context and data/tasks.
- [Adyen scoring implementation](https://huggingface.co/spaces/adyen/DABstep/tree/d4431c2e4a695cbe43c33aab2adaa304a37ae64a/dabstep_benchmark). The scorer and its tests are under upstream/. The leaderboard source is retained as text for reference.
- Attribution and CC BY 4.0 terms are in data/LICENSE and upstream/LICENSE. The local runner and SQL example are additions.


## Evaluate the actual CS399 blackboard team

The sample SQL agent above is not the project's multi-agent architecture.
The blackboard adapter uses initial_design's coordinator, specialist
roles, tool action validation, evidence board and publishing mechanism.
See RESEARCH_LOG.md for the observed failure analysis and literature basis,
and BLACKBOARD_RESULTS.md for matched measured runs.

From Project with a key already safely exported in your own terminal:

    initial_design/.venv/bin/python -B benchmarks/DABStep/run_blackboard.py --provider openai --layout merchant --split dev --max-requests 12 --variant consolidated --max-total-input-tokens 350000

The public development set contains ten labeled questions. All variants
use the existing upstream scorer, identical task IDs, same model, layout and
per-task model/source-read cap. A run stores source hashes/snapshots, predictions,
scorer results, usage and evidence/tool traces in runs/blackboard_*.
The optional input-token ceiling is checked between completed questions,
not a hard pre-call spending limit; incomplete runs are not matched full-dev
results. No API credential is printed or stored in the run.

Variants:

- baseline: existing controller with minimum payment data adapter.
- semantics: source-derived DABStep metric/rule definitions, unchanged tools.
- semantic_tools: domain-specific deterministic payment/fee functions, not
  an LTC architecture improvement by itself.
- general_review / general_review_raw: optional evidence-only review
  experiment on adapted / baseline tool sets, no standalone paid run made.
- consolidated: bundled generalizable evidence-only verification,
  capability-first tool selection, compact context/on-demand source document
  retrieval, bounded recovery and resource budgeting. Uses the documented
  DABStep data adapter; the shared workflow does not contain answer keys.

Run offline checks without API tokens:

    cd benchmarks/DABStep
    ../../initial_design/.venv/bin/python -B -m unittest -v test_blackboard_agent test_fee_tools test_general_review

Regenerate matched results from Project:

    initial_design/.venv/bin/python -B benchmarks/DABStep/summarize_blackboard_runs.py

The hidden full-set answers remain private. No leaderboard submission or
clinical claims follow from dev correctness. Do not expose evaluator labels
or any CIHI data to benchmark agents or public leaderboard traces.
