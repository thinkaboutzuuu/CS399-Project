# Live agent workflow and evaluation

The design draws on publicly documented product features and SDK patterns. Those sources do not disclose the complete internal architecture of the hosted assistants.

| Public reference | Decision for the dashboard |
| --- | --- |
| [OpenAI Agents SDK loop](https://openai.github.io/openai-agents-python/running_agents/) | Allow a tool action, specialist handoff or a draft for review. Planning is optional. |
| [ChatGPT data analysis](https://help.openai.com/en/articles/8437071-data-analysis-with-chatgpt) and [Gemini code execution](https://ai.google.dev/gemini-api/docs/code-execution) | Keep a workspace where an agent can compose calculations over the entire source. The dashboard uses read-only SQLite so an agent can join, intersect, aggregate or rank data without running arbitrary Python on the host. |
| [Claude Code loop](https://code.claude.com/docs/en/how-claude-code-works) and [Anthropic's evaluator pattern](https://www.anthropic.com/research/building-effective-agents) | Ask Evaluation to check the user's question against the results and return the answer or a concrete gap for another pass. |
| [Anthropic on writing tools](https://www.anthropic.com/research/writing-tools-for-agents) | Retain full calculation output locally and send compact evidence when possible. Give specific correction feedback. |
| [Gemini function calling](https://ai.google.dev/gemini-api/docs/function-calling) | The application validates model-selected arguments, executes approved functions and feeds back results. The existing Cohere and Gemini clients still use JSON actions. |

## Failure reproduced

The December 11 user trace asked which homes had the best pain management outcomes. The old run took 12 model requests and 392 seconds, then returned a partial nine-indicator report. The first calculation had ranked each measure separately. The later comparison used two shortened lists, and the validator expected a peer benchmark without a target home.

The revised ranking calculates each measure's first-ranked set over the full selected cohort and then intersects those sets. A home must lead every selected measure to appear in that intersection. This is one explicit criterion for strong outcomes. It does not measure overall quality, assign weights, establish statistical significance or infer a causal effect.

## Reproduce the calculation

Run from the project root.

```sh
initial_design/.venv/bin/python -m initial_design.benchmark_analysis
```

Both workbooks produced the same 2024–2025 result. Of 1,307 facilities reporting both measures, Orchard View Long Term Care, River East Personal Care Home and Shannex — Blomidon Court reported 0.0% for both. The separate first-place counts were 51 for pain and 13 for worsened pain. A separate SQLite window query reproduced the intersection from the same underlying rate index. This cross-check tests the calculation, not the source's accuracy.

With scripted model responses and real workbook data, both the direct draft path (three requests) and the extra-lookup path (four requests) produced an accepted response. These tests exercise orchestration with known model decisions. They do not predict provider response time, tool selection or accuracy.

## Compare live runs

```sh
initial_design/.venv/bin/python -m initial_design.benchmark_analysis --dataset without-hl --live cohere
```

The optional live mode sends the question and tool results to the selected provider. It reports elapsed time, model request count, response status, mode, summary and missing expected names. Repeat on both variants under the same provider and model. Check that the summary identifies the three homes, states the criterion and period, and avoids claiming statistically significant superiority. A name match alone does not verify the interpretation. Local ranking timing excludes loading the workbook and all model calls.

See the [technical walkthrough](deliberation-walkthrough.md) for the role, evidence and recovery paths.

## Peer comparison regression

A scripted replay supplied the incorrect claim that Baycrest and York Care Centre had significantly worse pain outcomes at both drafting and endorsement. The dashboard computed the following comparisons independently from the two 2024–2025 workbooks.

| Home | Indicator | Rate | Peer median | Difference in percentage points |
| --- | --- | ---: | ---: | ---: |
| Baycrest | Pain | 2.0% | 3.1% | −1.1 |
| Baycrest | Worsened pain | 7.6% | 8.7% | −1.1 |
| York Care Centre | Pain | 1.8% | 5.45% | −3.65 |
| York Care Centre | Worsened pain | 8.0% | 8.4% | −0.4 |

Both variants gave the same values. Each median excludes the home itself and uses other facilities reporting that measure in the same province and fiscal year. Lower rates are favorable for both measures. This test verifies rendering and attribution with selected evidence. It does not measure a live model's ability to select the relevant cohort.

### Population peer comparison

The December 12 trace put an indicator in the facility field, searched the catalog for it and repeated both actions. The original run read no rates. A replay of those actions now recovers the indicator on the first call, reads the data once and preserves the calculation as partial when the reviewer fails.

For 2024–2025, both workbooks produced the same descriptive counts. I checked each of the 2,614 medians per workbook by explicitly removing the target home and applying Python's `statistics.median` to the remaining rates in the same province or territory.

| Measure | Comparable homes | Above peer median | Equal | Below peer median |
| --- | ---: | ---: | ---: | ---: |
| Pain | 1,308 | 639 | 19 | 650 |
| Worsened pain | 1,306 | 648 | 6 | 652 |

Of the 1,306 homes with both comparisons, 412 were above both medians. These counts cannot identify statistically significant differences. Neither workbook supplies a test against those leave-one-out medians.

### Multi-year screening

The snapshot above answers a different question from persistent performance. For an undated population peer question, the dashboard now uses the reporting history. The example covers fiscal years 2020–2021 through 2024–2025. It uses both [experiencing pain](https://www.cihi.ca/en/indicators/experiencing-pain-in-long-term-care) and [experiencing worsened pain](https://www.cihi.ca/en/indicators/experiencing-worsened-pain-in-long-term-care). CIHI describes lower values as favourable for both and uses a national average for its published facility classifications. This project computes its own comparison within each province or territory by default.

**What managers see.** The site report keeps one row per home and indicator. In the default worse-outcome view a positive gap is unfavourable. For a lower-is-better measure, the gap is the site's reported rate minus the median of all *other* reporting homes in its cohort that year. The subtraction reverses for higher-is-better measures. Missing rates and homes without another reporter contribute no gap. The chart shows the 10th to 90th percentiles of these gaps across comparable homes each year and highlights the same site on every measure.

**Two questions, two calculations.**

1. Which home consistently has a large gap? For each home with complete coverage, take the smallest gap across all selected years and measures. Order this value from largest to smallest. A home can rank first only by sustaining the largest minimum gap. This descriptive criterion gives every comparison a veto over a claim that a site was consistently worse. Measure-specific summaries separately rank complete histories by their mean gap.
2. Which homes repeatedly rank near the unfavourable end? In each cohort, year and measure with at least ten reporters, take the worst 10% of reported rates, rounding the number of slots down. Include all ties at the cutoff and require a positive gap. For each home and measure with at least three eligible years, compare its observed number of extreme years to what would happen if annual ranks were independently reassigned among reporting sites.

For this second question, let each year's probability equal the actual fraction of the cohort in the extreme group. It can differ from 10% because of ties and cohort size. The sum of these independent indicators under the null has a Poisson-binomial distribution. The one-sided p-value is its probability of at least the observed count. The code builds this distribution by adding one year at a time. It then applies [Holm's adjustment](https://stat.ethz.ch/R-manual/R-devel/RHOME/library/stats/html/p.adjust.html) to the full family of eligible home and measure pairs within that analysis. A flag requires an adjusted p-value at or below 0.05. The thresholds, reference group and ranking rule are project choices. Filtering the rendered table leaves the family of tests unchanged.

**Interpretation.** The screen is exploratory. Stable facility differences, repeated residents and reporting practices can violate exchangeability and independence across years. Positive serial correlation could overstate the evidence for persistence. A flag cannot establish that a home's underlying resident risk exceeded the provincial median, that care caused the pattern, or that a home is worse overall. A missing flag also cannot establish equivalence. Formal inference about resident-level effects needs appropriate uncertainty and dependence information. Review the annual comparisons, data quality, assessment changes and local context before acting.

**Regression results.** Both workbooks yielded 12,529 annual comparisons and 2,443 eligible tests across 1,223 homes. The screen flagged 23 homes for pain and 13 for worsened pain. Iroquois Lodge, Norview Lodge and The Convalescent Home of Winnipeg met the threshold for both. This yields 33 distinct flagged homes. Of 1,144 complete histories, 113 had positive gaps on both measures every year. Norview Lodge had the largest minimum gap at 9.3 percentage points. These figures were independently checked by removing each target from its annual cohort, enumerating every combination of extreme years and applying Holm's sequential rejection rule. The checks used only the two LTC workbooks.
