# Sender → Mediator → Receiver

Start with the [guide to running and testing the demos](START_HERE.md).

For the architecture, review rules, and reasons behind them, see the [mediator design](mediator%20design.md).

Ask a question and supply the text the receiver can draw on. Three LLM roles prepare and review a handoff. The receiver then writes the site manager’s answer. The original [two-route mediator demo](mediator_demo/README.md) remains available through `run_demo.sh`.

## Try the Site A case

From the repository root, run:

```sh
./john_mediator/mediator_demo/.venv/bin/python -m john_mediator.handoff --case omitted
```

Paste your Cohere key at the hidden terminal prompt. You can also export `COHERE_API_KEY`. Set `COHERE_MODEL` to select a model available to your account. All three mediator roles and the receiver use the same model through separate AutoGen calls. On a fresh checkout, create the environment first:

```sh
python3.12 -m venv john_mediator/mediator_demo/.venv
./john_mediator/mediator_demo/.venv/bin/python -m pip install -r john_mediator/mediator_demo/requirements.txt
```

The answer prints to standard output. Standard error names the route and the JSON record saved under `john_mediator/outputs/`. Each completed run records the original request, extracted items, every draft and its reviews, validation errors, the exact handoff sent, and the receiver’s answer. Each run gets its own file. Source texts are included in the record.

| Fictional case | What to look for in the handoff and answer |
| --- | --- |
| `omitted` | The recorded rate fell from 3% to 2%. October’s feed missed night-shift reports. The decline alone cannot establish whether care improved. |
| `rates_only` | The same recorded decline is visible. The material gives no reason for the change. A night-shift omission would be an invented fact. |
| `restored` | The later message supersedes October’s preliminary 2% with 3.5%. The current recorded comparison is 3% to 3.5%. The omission explains the earlier figure. The manager’s question about care quality still requires interpretation. |

## Send your own prompt

Run the module without arguments to type a question. For evidence or conversation history, put a request like this in a JSON file. List earlier messages and corrections in their original order. IDs must be unique. The reserved ID `query` refers to the sender’s question in reviewer citations.

```json
{
  "query": "Did care improve at Site A from September to October?",
  "sources": [
    {"id": "S1", "text": "Site A recorded an incident rate of 3% in September and 2% in October."},
    {"id": "S2", "text": "October’s feed omitted night-shift incident reports."}
  ]
}
```

```sh
./john_mediator/mediator_demo/.venv/bin/python -m john_mediator.handoff --input my_request.json
```

Omit `sources` for a query alone. A calling program can pipe JSON to `--input -` with the key in its environment, or call the async Python API with an AutoGen `ChatCompletionClient`:

```python
from john_mediator.handoff import Request, run

async def ask(query, sources, client):
    result = await run(Request(query=query, sources=sources), client)
    return result.answer, result.model_dump()
```

## Use rows from cihi.csv

The handoff reads `data/cihi.csv`. Add one `--cihi 'COLUMN=VALUE'` argument per filter. For example, this sends the national falls record for one fiscal year to the handoff reviewers.

```sh
./john_mediator/run.sh --query 'What was the Canadian long-term care falls rate in 2024–2025?' \
  --cihi 'Place or organization=Canada' \
  --cihi 'Indicator=Falls in the Last 30 Days in Long-Term Care' \
  --cihi 'Time frame=2024–2025' --cihi 'Main metric=Yes'
```

Column names and values match the export exactly. The sender scans the local file and attaches up to 20 distinct matching rows. A broader selection prompts you to narrow the filters. Each source carries its export record number, metric, value, and other populated fields, including any coverage notes. All mediator roles receive those sources. The receiver gets the selected excerpts on approval or the original sources on fallback. The live workflow sends selected evidence to Cohere and saves it in the run record.

Python callers can import `cihi_sources` from `john_mediator.handoff` and pass `Request(query=question, sources=cihi_sources(filters))`. The `filters` dictionary maps CSV column names to exact values.

## How approval works

1. **Extract once.** LLM 1 receives the query, original sources, and generic review criteria. It returns cited requirements, source facts, and open questions. The application verifies each quoted passage against the named original.
2. **Draft.** LLM 2 receives the originals and extracted items. It writes a self-contained task and selects exact excerpts. On a revision it also receives the previous attempt and specific defects.
3. **Review in parallel.** LLM 1 checks every extracted item by index. Independently, LLM 3 receives the original request and the complete candidate. It assesses what a receiver could infer, including defects outside the checklist. For example, “explain why care improved” presupposes improvement even if both source quotations are accurate.
4. **Route.** The application requires both passing verdicts, complete item findings, and valid references. A repairable defect returns to the drafter. A valid UNRESOLVED verdict causes immediate fallback. The default budget allows the initial draft plus two revisions. Set `--max-revisions 0` to permit just the initial draft. A malformed or ungrounded extraction triggers fallback because extraction runs once.
5. **Answer.** On approval, the receiver gets the prompt and selected excerpts. On fallback, it gets the original query, all original source texts, and the outstanding review issues marked separately. Both routes use the supplied receiver system prompt. The receiver’s final prose is recorded for evaluation. The approval gate evaluates the handoff itself.

The role instructions are in [prompts.py](handoff/prompts.py), the message contracts in [records.py](handoff/records.py), and the control loop in [workflow.py](handoff/workflow.py). EXTRACT and CHECK share a system prompt. No sender prompt is needed.

## Acceptance tests

Run the offline suite to check concurrency, feedback, routing, citation validation, revision limits, and delivery through AutoGen. It uses scripted role responses.

```sh
./john_mediator/mediator_demo/.venv/bin/python -m unittest -v john_mediator.handoff.test_workflow
```

To evaluate the actual model, set `COHERE_API_KEY` and run:

```sh
RUN_LIVE_HANDOFF_TESTS=1 ./john_mediator/mediator_demo/.venv/bin/python -m unittest -v john_mediator.handoff.test_workflow.LiveAcceptanceTests
```

The live tests send the faithful reference handoff and deliberately misleading candidates to the semantic verifier, then exercise the full system on all three fictional requests. The assertions check verdicts, selected figures, and key language. Human evaluators can inspect the saved records from CLI runs against the case descriptions above.
