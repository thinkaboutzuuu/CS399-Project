# CS399 — DABStep iterative agent evaluation

## Objective and experimental scope
Evaluate the existing AutoGen blackboard team (coordinator, query, analysis,
evaluation, interaction) on a non-healthcare hierarchical dataset. Merchant
groups are analogous to provinces, but benchmark typed-answer correctness is
not a measure of care-quality sensemaking, UI usability, or clinical validity.
Only public DABStep data is sent to the model. The CIHI workbook is unchanged.

## Iteration 0 — baseline integration (2026-12-24)
**Status: live baseline completed; 1 of 10 correct.**
The independent sample SQL agent and earlier constant-answer/demo runs are
not the CS399 system baseline. Reuse the existing project controller and
AutoGen runtime through optional workspace and prompt hooks in
initial_design/deliberation.py; adapt the CIHI data/prompt layer to DABStep in
blackboard_agent.py. The payment workspace shares the existing coordinator,
assignment, model action parser, specialist scheduler and review/publish
mechanism. It replaces domain-specific CIHI lookups with read-only SQLite
over the merchant workbook (or original/grouped files), and returns the
benchmark's exact answer rather than an explanatory dashboard response.
This is the minimum transport/domain adaptation, not evidence of an
accuracy improvement. No task-specific solution or gold answer is included
in model input.

### Checks completed
- Public context contains 138,236 payment rows in five merchant partitions.
  Original and merchant workbook layouts agree on total and group count.
  JSON rule arrays are queryable (6,842 expanded merchant-category entries).
- Scripted-client control-loop test: coordinator assigns Analysis, Analysis
  queries SQLite and posts E1, coordinator submits, Evaluation endorses;
  5 mock model calls, 1 actual SQLite query. This is a plumbing test only.
- Existing CIHI suite: 96 tests, OK (1 skipped, 8 existing expected failures).
- Official local scorer already present in the project. 10 labeled development
  tasks (3 easy/7 hard); hidden labels for the 450 full-set tasks (72 easy/
  378 hard); some IDs overlap. No public leaderboard submission.

### Reproduction

From Project, in a terminal holding the user's existing OpenAI API key:

    initial_design/.venv/bin/python -B benchmarks/DABStep/run_blackboard.py --provider openai --layout merchant --split dev --max-requests 12

Each run records model, input layout, split and task IDs, controller/adapter
hashes and context hashes, capped model requests (12/task), capped source
reads (8/task), 240-second task timeout, predictions, official local score,
model calls, token usage, wall time, and role/tool trace. No API key is logged.
Use the same exact IDs, model, budget, layout, answer formatting and scorer
for comparisons. A failed/unreviewed answer is scored incorrect rather than
silently removed. See the generated runs/blackboard_*/ folders.

| Iteration | Modification | Easy | Hard | Overall | Calls/tokens | Status |
|---|---|---:|---:|---:|---|---|
| 0 | Domain adaptation only, existing controller | 1/3 (33.3%) | 0/7 (0%) | 1/10 (10%) | 53 calls; 486,786 input / 10,276 output tokens | Complete |
| 1 | Semantic/context layer, same controller and tools | 2/3 (66.7%) | 1/7 (14.3%) | 3/10 (30%) | 36 calls; 310,059 input / 4,940 output tokens | Complete |
| 2 | Semantic context + deterministic payment/fee operations | 2/3 (66.7%) | 1/7 (14.3%) | 3/10 (30%) | 42 calls; 438,249 input / 4,347 output tokens | Complete (domain-tool ablation) |
| 3 | Bundled transferable harness; same adapted data and tools plus on-demand document retrieval | 2/3 (66.7%) | 1/7 (14.3%) | 3/10 (30%) | 50 calls; 304,420 input / 5,472 output tokens | Complete |

## Candidate interventions (hypotheses, not measured improvements)

Select based on actual baseline traces. Change one factor at a time, record
source hash, code/prompt diff, prior and new per-task results, and cost. Keep
a held-out data/question set; tuning repeatedly on the 10 public dev tasks
does not establish generalization. Use hidden benchmark test evaluation only
after selecting a configuration; public submission requires appropriate
visibility and must exclude private CIHI data and traces.

1. **Tool/action reliability** — If malformed or repeated unsupported calls
   dominate, use explicit argument validation and native structured tool
   calls where the model/provider supports it, and structured correction.
   Keep execution local and compare invalid action rate. Cohere's strict
   tool documentation illustrates the schema approach, but OpenAI's
   supported behavior must be tested on the selected model. Why Do
   Multi-Agent LLM Systems Fail? describes specification and inter-agent
   coordination failures. The current controller already has some validation,
   so don't attribute existing fixes to the experiment.
   - https://arxiv.org/abs/2503.13657
   - https://docs.cohere.com/v2/docs/tool-use-parameter-types
2. **Evidence-first context** — If the result has correct SQL syntax but
   wrong domain semantics, structure metric definitions and data context
   from the official manual; store calculations with source/scope/denominator.
   Avoid task-specific answers. Separate computed evidence from hypotheses.
   Shankar's analytics research vision motivates explicit semantics and
   context; Anthropic's controlled cascade experiment motivates limiting
   the propagation of unsupported agent conclusions. Measure scope and
   aggregation mistakes separately from final answer correctness.
   - https://fsdatalab.github.io/blog/analytics-after-agi/
   - https://www.anthropic.com/research/multi-agent-governance
3. **Independent verification / conditional routing** — If traces show the
   reviewer accepts an unsupported answer or specialists repeatedly hand
   off work, give the verifier a separate read-only calculation opportunity
   before seeing the draft, and compare with the same shared model and
   total request budget. For easy queries let the coordinator work directly;
   for genuinely cross-merchant or multi-source tasks use specialist
   decomposition. AMS motivates task-specific organization and independent
   exploration; it does not prove accuracy gains on DABStep.
   - https://agent-sciences.org/blog/ams/
   - https://arxiv.org/abs/2503.13657

Benchmark paper: https://arxiv.org/abs/2506.23719
Dataset: https://huggingface.co/datasets/adyen/DABstep
Official scorer is vendored under upstream/ with source/license in README.md.

## Continued work
After a real baseline is available, analyze the failures by type (schema,
source selection, date/group scope, fee logic, aggregation, output type,
review, budget/timeout, provider infrastructure). Choose and implement a
targeted intervention, re-run the same dev tasks, then repeat. Distinguish
an experimental gain from noise or dev-set overfitting. Do not claim
leaderboard performance from ten tasks or extrapolate to LTC care quality.


## Baseline observations (real OpenAI gpt-5.4-mini run)
Run: `runs/blackboard_20261224-012607/`, ten dev questions, merchant workbook layout.
53 model calls, 22 source reads, 0 recorded tool validation errors. The accepted
answer status is not correctness: eight accepted, only one scored correct.
The baseline run's exact sources were retained and verified against its run
config hashes. No leaderboard submission was made.

| Task | Outcome | Trace-based failure |
|---|---|---|
| 5 | Correct | Issuing country transaction count. |
| 49 | Incorrect | Ranked fraudulent transaction counts rather than monthly/pooled euro-volume fraud rate. Evaluation endorsed the wrong metric. |
| 70 | Incorrect | Invented a 0.8% fine criterion without a supplied rule. Evaluation endorsed unsupported threshold. |
| 1273 | Incorrect | Retrieved only a preview of fee rows, did not compute full average in SQL, excluded unrestricted nullable credit rules. |
| 1305 | Incorrect | Added real merchant join where a hypothetical fee rule query was requested; omitted unrestricted lists. |
| 1464 | Incorrect | Used substring membership and excluded empty rule arrays. |
| 1681 | Incorrect | Scalar subquery reduced scheme coverage; incomplete fee applicability computation returned empty list. |
| 1753 | Incorrect / budget exhausted | Complex rule matching produced no eligible IDs, repeatedly queried similar relations, and could not finish within cap. |
| 1871 | Incorrect | Rate-change calculation did not evaluate whether the specified fee rule applies to each transaction. |
| 2697 | Incorrect | Repeated multi-source SQL attempts failed to compute the ACI counterfactual; hit model-call cap. |

The marked failure list is development diagnostics, not validation evidence.
All raw answers, statuses, and tool actions are recorded in scores.jsonl.
The manual §7 explicitly defines fraud by relative euro volume; §5 describes
fee calculation, natural months, wildcard nulls and rule characteristics.
The source has 720 empty account-type arrays, 112 empty ACI arrays, and
127 empty MCC arrays, no nulls in those array fields. Treating those empty
arrays as unrestricted is a disclosed data-derived assumption, not a
verbatim documented rule. This must be checked on held-out questions.

## Iteration 1 — semantic context
Variant: `semantics`. Rationale: first baseline traces demonstrate the model
overlooks definitions and unsupported thresholds, and confuses rule scope.
Derived from the original DABStep manual and input schema/data profile;
motivated by Shankar's semantic/context layer: https://fsdatalab.github.io/blog/analytics-after-agi/.
Provide the structured definitions for payment count, euro volume, fraud
ratio, pooled-vs-group mean, natural month, fee formula, intracountry,
rule wildcards, hypothetical rule scope, exact full-relation aggregates,
and supported/unsupported thresholds to every role. No task-specific
answers or IDs, identical model/controller/tool set/read and call cap.
Run: `runs/blackboard_20261224-013130/` (completed: 3/10 correct, 36 model calls, 12 source reads, 2 tool errors).

## Iteration 2 — semantic computation tools
Variant: `semantic_tools`. Rationale: baseline multi-source fee tasks require
long error-prone joins and repeated rule matching. Instead of asking an
LLM to reinvent the computation each turn, implement the domain's
documented fee rules as deterministic algorithms, keeping the agent in
charge of scope, tool selection, interpretation and verification. Adds
`fee_rule_summary` for hypothetical partial criteria and `fee_simulation`
for actual merchant-period fee IDs and amounts, including counterfactual
merchant attributes, single-rule rate changes, card-scheme choices, or
ACI changes restricted to fraudulent transactions. Adds payment_metrics
for documented count/volume/fraud-rate aggregation across arbitrary
groups. Preserves read-only SQL and the
same controller, semantic layer, model and model/source budget; this
variant changes tool capability, not only team organization. It also
lets Evaluation access the fee tools and replaces repeated source query
results with a reference reuse message (logged as a coupled efficiency change).
Fee calculation/aggregation follows DABStep manual §5 and fraud §7.
Empty arrays, range endpoints, additive matching and all payments as
merchant monthly base are explicit assumptions, potentially needing revision.
Inspired by separating executable semantic computations from context
and runtime validation (Shankar) and role/specification/verification
failures in MAST (https://arxiv.org/abs/2503.13657).
This domain helper must not be mistaken for a validated CIHI clinical metric.

Offline tests: eight independent DABStep unit/integration tests passed, including fee rule field matching, exact hypothetical SQL average cross-check, group/pooled counts and volume, no-change rate delta = 0, variant separation and actual scheduling plumbing.

### Iteration 1 observed results
- Gain: 70 and 1871; no previously correct task regressed. 53 → 36 calls and 486,786 → 310,059 input tokens. Repeated tasks and only ten examples mean this is a development-set improvement, not a reliable effect-size estimate.
- 49 still used raw fraud count despite the documented semantic context. 1273 switched from a truncated-row calculation to SQL AVG but still omitted unrestricted null credit rules. 1681 encountered invalid SQL column selection. 1753 did not compute all applicable fee criteria. This motivates deterministic tools rather than adding more instructions alone.
- Iteration 2 (semantic_tools) ran under the same configuration in runs/blackboard_20261224-013706/.

### Deterministic tool validation (evaluator-side, not an LLM score)
An independent direct call to the new tools, with parameters interpreted by
the evaluator rather than an LLM, reproduced six of seven public hard-dev
reference answers (1273, 1305, 1464, 1681, 1753, 1871) using the official
scorer. This establishes calculation coverage for those cases only. It
does not show whether an agent selects the correct tools/parameters.
The counterfactual ACI task 2697 remains mismatched: under the documented
calculation and disclosed assumptions, comparing all ACI choices yields
a different least-cost choice and amount whether comparing all period
fees or only affected fraudulent-payment fees. Do not hardcode the
reference or change definitions simply to score this one question.
Investigate the source's intended counterfactual and fee coverage on a
non-overlapping validation sample. No reference answers are passed to
model calls or stored in any tool implementation.

## Iteration 2 actual result and distinction important for the paper
Iteration 2 completed at 3/10, equal accuracy to semantic-context-only, with
42 model calls and 438,249 input tokens. It gained task 49 but lost task 70
relative to the previous result. The fee tool was never chosen for the three
hypothetical rule tasks despite independent helper-level correctness; it was
used for two actual/counterfactual tasks. This is primarily tool-selection
and review behavior, not proof that adding domain-specific tools improves
the MAS. Preserve the specialized tools and merchant workbook as a documented
dataset-adaptation ablation, not as the transferable LTC architecture. The
user's objective is an analyst/explainer bridging data and LTC homes, not
a DABStep-specialized payment system.

## Consolidated next iteration: generalizable harness (all fixes together)
At the user's direction, avoid costly single-change reruns. No standalone
general_review experiment was launched. The consolidated condition combines
all identified transferable fixes in the shared CS399 controller and workflow
modules. The CIHI CLI accepts --review-mode consolidated; the dashboard's
current default and source workbook are unchanged pending validation.

- **Capability-first tool selection and task-dependent coordination:** prefer
  an available validated semantic operation for the actual metric/scope, then
  generic SQL/read tools when needed. Prioritize the source tool schemas;
  tackle simple requests directly and delegate concrete gaps on complex tasks.
  Motivation: https://www.anthropic.com/research/building-effective-agents
  and https://agent-sciences.org/blog/ams/. No merchant- or question-name
  routing. The same policy favors the CIHI indicator/peer/trend/association
  tools rather than reinventing their methods.
- **Evidence-only verification and source access:** reviewer sees original
  question and real evidence objects, not other agents' draft or opinions;
  it can recompute with the existing source tools within the same budget.
  Motivation: https://www.anthropic.com/research/multi-agent-governance
  (information cascades) and https://arxiv.org/abs/2503.13657 (verification
  failure modes). Same model is not true statistical independence.
- **Efficient context and retrieval:** unique source evidence IDs in the model
  context, bounded recent coordination, compact only preview rows (not full
  stored evidence), indexed source Markdown sections on demand instead of
  repeatedly embedding the entire manual. Source text remains accessible;
  no paid embedding or summarizer. Motivation:
  https://www.anthropic.com/research/effective-context-engineering-for-ai-agents
  and https://fsdatalab.github.io/blog/analytics-after-agi/.
- **Controlled repair, resource budget, and careful termination:** recover once
  after repeated invalid actions even without an explicit plan; shared model
  call/source-read cap; reuse prior query evidence; no invented thresholds,
  unsupported causal conclusions, or conclusions from truncated previews.
  Same user-facing explanations and citations in CIHI. Motivation: MAST
  https://arxiv.org/abs/2503.13657 and Anthropic governance research.
- **Domain adapters only:** preserve DABStep data partition and documented
  calculation functions in benchmarks/DABStep; their applicability and
  assumptions are recorded. The core generic workflow knows no DABStep
  merchant/rule/ACI names, gold, task IDs or specific benchmark questions.
  Do not force a clinical decision or explain causality from quality
  indicator rates; the LTC stakeholder is still the intended user.

Offline gate before next paid run: 98 existing/new CIHI tests OK (1 skipped,
8 pre-existing expected failures) and 10 benchmark offline tests OK. Tests
exercise the same controller across domains, verify withholding an erroneous
draft, retain user-facing explanation, and use documentation/source tools.
A scripted test is not live model accuracy. Run consolidated once on the
same ten dev tasks, same model, 12 model calls/task, 8 source reads/task,
with optional soft total input token cap and stop on provider failure.
Compare actual scores and usage, flag any unresolved ambiguity rather than
overfitting reference answers. This is a bundled intervention, so individual
component effects cannot be causally isolated from these runs.

### Applying the transferable policy to the LTC dashboard
Use an opt-in flag rather than switching the production/default path
without live LTC verification. In the user's existing provider terminal:

    initial_design/.venv/bin/python dashboard_server.py --dataset without-hl --live --provider openai --review-mode consolidated

This preserves the same interactive dashboard, CIHI workbook, indicator
definitions and chart/evidence rendering. It selects the generic workflow
policy and logs reviewMode for query comparisons. A mock-model offline
test through dashboard_server.ask confirms the explanatory narrative is
returned with the source data and without the intentionally wrong draft;
three review policy tests pass. No additional paid LTC queries were made.

Consolidated run completed: runs/blackboard_20261224-014610/ with a 350,000
soft input-token ceiling checked between questions. Source snapshots/hashes
record all new policy modules. No further paid trial will be started without
the user's approval.

## Final consolidated outcome and decision (Dec 24, 2026)
**Accuracy: 3/10 (30%).** Easy 2/3; hard 1/7. 50 model calls,
21 source reads, 7 tool errors, 304,420 input and 5,472 output tokens.
All 10 questions completed within the optional 350,000 soft input-token
ceiling. The input-context cost declined 30.5% versus the domain-tools
condition and 37.5% versus the baseline; model-call count increased
versus domain-tools (42 to 50). It did not improve correctness beyond
either of the 30% intermediate conditions. **Do not present this as an
accuracy gain from the shared architecture.** All ten outputs were marked
accepted by their own reviewers but seven were scored wrong: reviewer
agreement is not ground truth.

Compared with semantic_tools, the consolidated workflow corrected the
unsupported-fine and hypothetical-fee questions (70, 1305) but regressed
on fraud-country ranking and a fee-rate counterfactual (49, 1871).
The additional verification and source selection did not consistently
repair incorrect evidence. There were 15 raw SQL tool actions, five
document retrieval actions, one payment_metrics action, one fee_rule_summary
action, and one fee_simulation action. The validated fee-rule tool that
independently matched many references remained underused. In 49 the
attempt to use payment_metrics failed on an unsupported filter; subsequent
SQL ranked by fraud volume rather than fraud rate. In 1273 SQL used an
explicit credit filter but omitted unrestricted null rules; in 1464 the
reviewer repeated an ineffective query and incorrectly took null output
as Not Applicable. In 1305 the agent successfully selected a documented
fee_rule_summary operation and got the correct result. These traces
support investigating tool selection and independent evidence generation
rather than simply adding more prompts or payment-specific rules.

**Research conclusion.** The defensible dataset transformations and
domain tools stay isolated. The reusable workflow modules and opt-in
dashboard policy remain available, but neither this ten-question dev run
nor the scripted CIHI checks establish improved live care-quality
sensemaking. The standard dashboard remains the default. Next study,
only with a separately agreed token budget: preregister a non-overlapping
holdout; test one consolidated generalizable typed analysis plan and
validated capability-driven dispatch (no benchmark-specific task rules),
with independent recomputation and a same-model, same-tools single-agent
control. Measure answer correctness as well as evidence validity, accurate
scope, abstention, unsupported-causal-claim rate, comprehensibility, and
latency/token budget on CIHI manager scenarios. No more paid reruns in
this work pass; no public leaderboard submission. The paired result table,
all traces and exact source snapshots are retained for the paper.
