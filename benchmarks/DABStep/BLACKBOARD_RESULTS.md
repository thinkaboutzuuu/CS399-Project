# CS399 DABStep: matched development run results

Model: gpt-5.4-mini (openai); layout: merchant; split: dev; 10 tasks; max 12 model calls and 8 source reads per task.

Development-only results using the vendored official scorer. These are not the hidden 450-task leaderboard score. Tasks were reused for development, so improvements may overfit; execution failures are retained in denominators.

| Variant | Easy correct | Hard correct | Overall correct | Accuracy | Model calls | Source reads | Input tokens | Output tokens |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1/3 | 0/7 | 1/10 | 10.0% | 53 | 22 | 486,786 | 10,276 |
| semantics | 2/3 | 1/7 | 3/10 | 30.0% | 36 | 12 | 310,059 | 4,940 |
| semantic_tools | 2/3 | 1/7 | 3/10 | 30.0% | 42 | 14 | 438,249 | 4,347 |
| consolidated | 2/3 | 1/7 | 3/10 | 30.0% | 50 | 21 | 304,420 | 5,472 |

## Paired question outcomes

| Task | Level | baseline | semantics | semantic_tools | consolidated |
|---|---|---|---|---|---|
| 5 | easy | Correct | Correct | Correct | Correct |
| 49 | easy | Wrong | Wrong | Correct | Wrong |
| 70 | easy | Wrong | Correct | Wrong | Correct |
| 1273 | hard | Wrong | Wrong | Wrong | Wrong |
| 1305 | hard | Wrong | Wrong | Wrong | Correct |
| 1464 | hard | Wrong | Wrong | Wrong | Wrong |
| 1681 | hard | Wrong | insufficient | partial | Wrong |
| 1753 | hard | budget_exhausted | Wrong | Wrong | Wrong |
| 1871 | hard | Wrong | Correct | Correct | Wrong |
| 2697 | hard | budget_exhausted | Wrong | Wrong | Wrong |

## Changes vs. baseline

- semantics: 2 wrong→correct (70, 1871); 0 correct→wrong (none).
- semantic_tools: 2 wrong→correct (49, 1871); 0 correct→wrong (none).
- consolidated: 2 wrong→correct (70, 1305); 0 correct→wrong (none).

## Reproduction / trace locations

- baseline: `blackboard_20261224-012607`; source snapshot verified files 4/4. See config.json, scores.jsonl, predictions.jsonl and summary.json.
- semantics: `blackboard_20261224-013130`; source snapshot verified files 4/4. See config.json, scores.jsonl, predictions.jsonl and summary.json.
- semantic_tools: `blackboard_20261224-013706`; source snapshot verified files 5/5. See config.json, scores.jsonl, predictions.jsonl and summary.json.
- consolidated: `blackboard_20261224-014610`; source snapshot verified files 9/9. See config.json, scores.jsonl, predictions.jsonl and summary.json.

No public submission was made. Run a non-overlapping holdout and compare a single-agent control with equivalent tools/model/budget before drawing conclusions about multi-agent architecture or transfer to LTC.
