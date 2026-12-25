"""Domain-neutral evidence-only review policy for the shared blackboard.

Reviewers see the original user request, source schema and actual evidence
objects, but not earlier agents' draft, free-form opinions or interpretations.
They may use the same read-only source tools and shared per-question budget
to recompute or fill gaps. This is blinded evidence review (not guaranteed
independence of the underlying model or proof of correctness).
"""
import json
from .workflow_policy import compact_result

REVIEW_INSTRUCTION = """Evidence-only verification mode.
You are intentionally NOT shown another agent's proposed answer, plan or
free-form discussion. Independently interpret the user's request and evaluate
the actual source-backed findings. Check units, filters, period, scope, missing
data and the method. If an existing finding does not support the requested
claim, choose a source tool to independently retrieve or calculate the
needed evidence within the same shared budget. Prefer an available validated analytical tool that directly implements the requested measure over reinventing the calculation with generic queries. Use the output format suitable
for the original reader. Cite evidence IDs, not agreement with other agents.
Only endorse a conclusion you can establish from the evidence; otherwise
post the concrete gap. A data gap is not a causal explanation."""
REVIEW_ASSIGNMENT = """Independently establish what the original request can
be answered with from the source findings. Recompute or check the material
calculation if necessary and the shared budget permits. Endorse the supported
answer, or post the exact unresolved gap."""


def evidence_review_state(work):
    """Prepare a new review-only view from existing local evidence objects."""
    state = json.loads(work.state())
    for field in ("public_board", "intent", "draft", "completion_gap",
                  "approved_references", "correct_or_change_previous_action",
                  "last_failure", "next_step", "coverage_checks", "chart_reference"):
        state.pop(field, None)
    # Evidence objects are produced by actual source tools. Free-form messages
    # are deliberately not copied, even if they contain an E-ID.
    state["source_evidence"] = [
        {"evidence_id": ref, "result": compact_result(work,ref,finding) if getattr(work,"review_mode","standard")=="consolidated" else work.model_result(f"[{ref}] {finding.text}")}
        for ref, finding in work.findings.items()
    ]
    state["independent_review"] = True
    return json.dumps(state, ensure_ascii=False, default=str)


def review_tools(work, default):
    """Expose source methods already available to the Analysis role.

    No extra data source or computational capability is introduced: the
    verifier uses the same functions and budget as the rest of the team.
    """
    sources={method.__name__ for method in work.source_methods()}
    available=work.tools("analysis")
    return {**default, **{name:tool for name,tool in available.items() if name in sources}}

