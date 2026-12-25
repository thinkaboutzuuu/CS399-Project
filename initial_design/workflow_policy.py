"""Dependency-free, domain-neutral analytical workflow policies.

These policies apply to any domain workspace supplying source tools and
evidence. They do not encode merchant, LTC indicator, question, or answer
names. Model-facing context is compacted; full source findings and trace
remain in the workspace for the user's UI and auditing.
"""
import json


TOOL_POLICY = """Efficient analytical workflow policy (applies before generic role suggestions).
Prefer a validated, purpose-built analytical operation when its documented
inputs/outputs directly cover the requested scope and metric. Do not reinvent an
existing calculation using lower-level row reads or a free-form query. Inspect
the tool descriptions; use generic SQL or a raw source lookup if the specific
operation cannot express the question. Compute aggregates over entire relevant
populations, not display previews. Check definitions, units, denominator,
time period, missingness, null/wildcard semantics and coverage before making
claims. If the source lacks a decision criterion, explicitly report that gap;
do not invent an external threshold or imply causality from descriptive data.
For straightforward requests use the shortest valid workflow: source evidence,
answer, independent review. Delegate only a concrete unresolved subproblem.
For harder requests decompose by needed evidence or source, share evidence IDs,
and avoid duplicate actions. A failed call needs changed arguments or a different
tool, not an identical retry. When a material gap remains, reuse available
evidence and ask the appropriate specialist to resolve it within the shared budget.
Preserve the original audience and deliverable: a clear explanation and
appropriate limitations for a human decision-maker, or exact typed output if
explicitly requested."""


class ModelBudgetExhausted(Exception):
    """A globally shared model-call cap has been reached."""


def compact_result(work, ref, finding):
    """Keep deterministic scalar results and evidence ID, compact only row previews."""
    text=work.model_result(f"[{ref}] {finding.text}")
    if len(text) <= 5000:
        return text
    payload=text.partition("] ")[2]
    try:
        data=json.loads(payload)
    except (ValueError, TypeError):
        # Preserve source-produced non-JSON evidence in full rather than guessing.
        return text
    if isinstance(data,dict) and isinstance(data.get("rows"),list) and len(data["rows"])>8:
        rows=data["rows"]
        data["rows"]=rows[:5]
        data["displayed_preview_only"]=True
        data["original_displayed_rows"]=len(rows)
        data["warning"]="Additional source rows retained in workspace. Re-run an appropriate aggregate or narrow the lookup; do not compute full totals from this preview."
        return f"[{ref}] "+json.dumps(data,ensure_ascii=False,default=str)
    return text


def compact_state(work):
    """All source-backed evidence kept once; recent coordination state kept separately."""
    state=json.loads(work.state())
    board=state.pop("public_board",[])
    source_names={method.__name__ for method in work.source_methods()}
    # The evidence registry is canonical. Do not duplicate each evidence row in history.
    state["source_evidence"]=[
        {"evidence_id": ref,"result":compact_result(work,ref,finding)}
        for ref,finding in work.findings.items()
    ]
    state["recent_coordination"]=[x for x in board if x.get("action") not in source_names][-6:]
    state["context_policy"]="Full source results and action trace retained locally; use evidence IDs. Recent coordination does not replace original question."
    return json.dumps(state,ensure_ascii=False,default=str)

