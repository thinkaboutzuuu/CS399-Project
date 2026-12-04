"""Sender API, model response contracts, and evaluation records."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Preserve whitespace in the originals and quotes while rejecting whitespace-only values.
Text = Annotated[str, StringConstraints(pattern=r"\S")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Record):
    id: Text
    text: Text


class Request(Record):
    query: Text
    sources: list[Source] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_ids(self):
        ids = [s.id for s in self.sources]
        if "query" in ids or len(set(ids)) != len(ids):
            raise ValueError("Use unique source IDs. 'query' is reserved for the sender's message.")
        return self


class Reference(Record):
    source_id: Text
    quote: Text


class Item(Record):
    kind: Literal["user_requirement", "source_fact", "open_question"]
    statement: Text
    applies_to: Text
    source_ref: Reference


class Extraction(Record):
    items: list[Item] = Field(min_length=1)


class Candidate(Record):
    receiver_prompt: Text
    excerpts: list[Reference]


class Finding(Record):
    item_index: int = Field(ge=0)
    status: Literal["preserves", "omits", "changes"]
    detail: Text


class Check(Record):
    verdict: Literal["pass", "revise"]
    findings: list[Finding]


class Defect(Record):
    wording_or_omission: Text
    source_ref: Reference
    needed: Text


class Verification(Record):
    original_question: Text
    evidence_assessment: Text
    verdict: Literal["PASS", "REVISE", "UNRESOLVED"]
    defects: list[Defect]


class Attempt(Record):
    number: int
    candidate: Candidate | None = None
    check: Check | None = None
    verification: Verification | None = None
    errors: list[str] = Field(default_factory=list)


class Delivery(Record):
    route: Literal["approved_rewrite", "original_fallback"]
    task: Text
    excerpts: list[Reference]
    outstanding_issues: list[str]


class Result(Record):
    original: Request
    extraction: Extraction | None
    attempts: list[Attempt]
    delivery: Delivery
    answer: Text
