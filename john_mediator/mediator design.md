# Mediator design

**Current implementation · 29 November 2026**

**Sender → Mediator → Receiver → Natural-language answer**

The mediator prepares a self-contained prompt for the receiver. A successful handoff preserves two things: **the question the sender asked** and **what the supplied evidence allows the receiver to conclude**. For example, changing “Did care improve?” to “Explain why care improved” introduces a conclusion, even if every accompanying quotation is accurate.

## What crosses each boundary

| Participant | What it receives | What it produces |
| --- | --- | --- |
| Sender | A person’s question or another agent’s request | A `query` and an optional ordered list of sources. Each source has a unique `id` and its original `text`. Prior messages, tables, and measurement notes can all be sources. |
| Mediator | The full query and original sources, available to all three roles on every call | A delivery for the receiver, plus a record of how the application chose it. |
| Receiver | On approval, the prepared task and selected excerpts. On fallback, the original query, every original source, and the outstanding issues marked as review notes. | A plain-language answer for a healthcare site manager. It states what was observed, what can be inferred, and what further information would resolve an open question. |

For a CIHI-backed question, the sender can select rows from the local export by column value. Each distinct matching record becomes an original source with a record number that reviewers can cite. [CIHI handoff example](README.md#use-rows-from-cihicsv)

AutoGen routes messages between the mediator and receiver. Inside the mediator, the application calls three LLM roles with distinct instructions and inputs. The current CLI uses one Cohere model for all three roles and the receiver. The mediator requests structured JSON and validates it against typed records. The receiver writes prose. [Role prompts](handoff/prompts.py) · [Message contracts](handoff/records.py)

## How a draft earns approval

1. **LLM 1 extracts requirements once.** It reads the originals and review criteria, then records each user requirement, source fact, or open question. Each item gives its statement, the claim or task it affects, and an exact source reference. The reserved ID `query` lets a reviewer cite the sender’s wording. The criteria guide inspection. Site-specific facts must come from the originals.
2. **LLM 2 drafts the handoff.** It reads the originals itself, uses the extracted items as a starting point, and selects additional context when omission would change the interpretation. It returns `receiver_prompt` and `excerpts`, each carrying a source ID and exact quote. A qualification belongs with the metric, population, or period it affects.
3. **Two reviewers examine each readable draft in parallel.** LLM 1 runs in CHECK mode and marks each extracted item as preserved, omitted, or changed. LLM 3 independently reads the originals and the complete draft, including its excerpts. It asks what a receiver could reasonably infer and can catch a defect that LLM 1 missed. The application separately checks that each quote occurs in its named source. Exact copying establishes provenance. Semantic review assesses how the draft uses the quote.
4. **The application chooses the route.** Approval requires complete item coverage, two passing verdicts, valid citations, and no validation errors. A repairable defect goes back to LLM 2 with the previous attempt and specific feedback. The default budget is one draft plus two revisions. An unreadable draft consumes an attempt. An invalid initial extraction, an `UNRESOLVED` verdict, or an exhausted budget triggers fallback. [Control loop](handoff/workflow.py)

An uncertain answer can still have an approved handoff. For example, “Assess whether these figures establish improvement” faithfully carries an open question. The verifier uses `UNRESOLVED` when ambiguity or conflict prevents it from passing on the task faithfully.

## Site A acceptance example

All three fictional cases ask **“Did care improve at Site A from September to October?”** The question stays fixed so the team can see whether the handoff changes appropriately with the evidence.

| Case | What a faithful handoff must preserve |
| --- | --- |
| [Omitted reports](handoff/cases/omitted.json) | The recorded rate fell from 3% to 2%. October missed night-shift reports. Ask whether the figures support an improvement claim and keep the reporting gap attached to October. |
| [Rates only](handoff/cases/rates_only.json) | The same recorded decline is visible. Its cause and the change in care quality remain open. Introducing a night-shift omission would invent a site fact. |
| [Restored reports](handoff/cases/restored.json) | A later correction restored the reports and replaced October’s preliminary 2% with 3.5%. Use 3% and 3.5% for the current comparison. The omission explains the earlier 2% figure. |

## What a saved result tells us

Each completed CLI run saves `original`, `extraction`, `attempts`, `delivery`, and `answer` in `outputs/handoff-*.json`. The route records what the receiver saw. Evaluate the receiver’s final claim separately.

In the November 26 `omitted` run, the drafter returned prose on all three attempts. The application could not parse a candidate for review and used `original_fallback`. The receiver mentioned the missing reports but still opened by suggesting that care improved. That run exposed two different problems: draft formatting and an unsupported conclusion. The implementation now requests JSON mode for the mediator calls when supported and asks the receiver to carry measurement limitations into its conclusion. The live cases test whether the model follows those instructions. [Regression and acceptance tests](handoff/test_workflow.py)

## Model request timeouts

A timeout while contacting Cohere is a transport failure. The handoff retries only the affected model call once with the same inputs and preserves completed work within the run. A timeout retry consumes no draft revision. A second timeout ends the run and identifies the affected role. Both mediator demos explicitly disable the client-side timeout so a slow live request can finish. The user can interrupt the CLI with Ctrl+C. A service or network gateway may still terminate the connection.

## Keeping this record current

Update the relevant section when a role, message contract, approval rule, fallback, or acceptance case changes. Record the reason when a run leads to a design decision. Keep individual run results in their JSON files and command examples in the [usage and testing guide](START_HERE.md).
