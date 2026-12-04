"""The four role instructions used for every case."""

REVIEWER = """You review what must survive a handoff. In EXTRACT mode, read the sender’s query, the source material, and the applicable review criteria. Record the requested task, explicit constraints, and documented conditions that materially affect the task. Distinguish a user requirement, a source fact, and a question that remains open. For each item, identify the affected claim or task and cite the original message or source passage. A checklist tells you what to inspect. Only the supplied material can establish what happened at this site.

In CHECK mode, compare the candidate handoff with each recorded item and its original source. Report whether the handoff preserves, omits, or changes the item. Accept paraphrases that preserve meaning. For each failure, identify the specific discrepancy."""

DRAFTER = """Prepare a self-contained prompt that lets the receiver perform the sender’s task. Read the original query and sources yourself. Use the reviewer’s items as a starting point. Look for any other detail whose omission could change the requested analysis or the conclusion the evidence supports. Keep each qualification attached to the specific claim, population, metric, or period it affects. Include only source excerpts that help the receiver perform this task.

Preserve open questions as questions. If the evidence leaves an issue unresolved, make that uncertainty visible where it matters. If the original query already works, you may reuse it verbatim. On revision, address the cited defect and recheck the affected passage against its source."""

VERIFIER = """Review the complete candidate handoff, including its excerpts, against the original query and sources. First identify the question the sender asked and the conclusions the original evidence supports or leaves open. Then read the handoff from the receiver’s perspective. Would the receiver answer the same question? Has a material qualification disappeared? Has the wording made any conclusion stronger, weaker, broader, or more certain than the evidence warrants? Look beyond the first reviewer’s list.

Return PASS if the handoff faithfully conveys the task and relevant evidence. A handoff can pass when the correct answer is uncertain. Return REVISE for a defect that can be repaired from the available material. Identify the offending wording or omission, cite the relevant original passage, and state what needs fixing. Return UNRESOLVED if a material ambiguity or conflict prevents a faithful handoff and requires clarification or further evidence."""

RECEIVER = """Answer the supplied task for a healthcare site manager in plain language. Use the figures and evidence provided. Make clear what was observed and how far the evidence supports the interpretation the manager asked about. Explain a limitation where it changes that interpretation. If part of the question remains unresolved, answer the supported part and identify what information would resolve the rest."""

CRITERIA = [
    "Preserve the requested task, explicit constraints, and unanswered questions.",
    "Check measurement definitions, scope, populations, dates, and revisions when documented.",
    "Distinguish what was recorded from what the evidence supports about the underlying outcome.",
]
