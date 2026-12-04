"""Application-owned review loop and AutoGen sender/receiver boundary."""
import asyncio
import json
import logging
from typing import TypeVar

from autogen_core import AgentId, CancellationToken, MessageContext, RoutedAgent, SingleThreadedAgentRuntime, message_handler
from autogen_core.models import ChatCompletionClient, SystemMessage, UserMessage
from openai import APITimeoutError
from pydantic import ValidationError

from . import prompts
from .records import Attempt, Candidate, Check, Delivery, Extraction, Record, Reference, Request, Result, Verification


progress = logging.getLogger(__name__)


class InvalidOutput(ValueError):
    """The model responded, but the response could not be used as a review record."""


class HandoffTimeout(TimeoutError):
    """Both attempts at the same model call timed out."""


async def complete(client, role, system, payload, token, *, json_mode=None):
    messages = [SystemMessage(content=system), UserMessage(source=role, content=json.dumps(payload, ensure_ascii=False))]
    stage = f"{role} ({payload['mode']})" if "mode" in payload else role
    for attempt in range(2):
        try:
            response = await client.create(messages, cancellation_token=token, json_output=json_mode)
            break
        except APITimeoutError as error:
            if attempt == 1:
                raise HandoffTimeout(f"The {stage} request timed out twice. "
                                     "Run the same command again to start a new handoff.") from error
            progress.warning("The %s request timed out. Retrying that step once…", stage)
    if not isinstance(response.content, str) or not response.content.strip():
        raise InvalidOutput(f"{role} returned no text")
    return response.content.strip()


R = TypeVar("R", bound=Record)


async def structured(client, role, system, payload, record_type: type[R], token) -> R:
    text = await complete(client, role, system, {
        **payload,
        "output_instruction": "Return one JSON object matching this schema.",
        "output_schema": record_type.model_json_schema(),
    }, token, json_mode=True if client.model_info["json_output"] else None)
    if text.startswith(("```json\n", "```\n")) and text.endswith("```"):
        text = text.split("\n", 1)[1][:-3].strip()
    try:
        return record_type.model_validate_json(text)
    except ValidationError as error:
        raise InvalidOutput(f"{role} returned invalid {record_type.__name__} JSON: {error}") from error


def citation_errors(refs: list[Reference], request: Request, *, allow_query: bool) -> list[str]:
    originals = {source.id: source.text for source in request.sources}
    if allow_query:
        originals["query"] = request.query
    errors = []
    for ref in refs:
        if ref.source_id not in originals:
            errors.append(f"Unknown source ID {ref.source_id!r} for quote {ref.quote!r}.")
        elif ref.quote not in originals[ref.source_id]:
            errors.append(f"Quote {ref.quote!r} does not occur verbatim in {ref.source_id!r}.")
    return errors


async def verify(client, request: Request, candidate: Candidate, token=None) -> Verification:
    """Semantic review is independent of the checklist and its findings."""
    review = await structured(client, "verifier", prompts.VERIFIER, {
        "original": request.model_dump(), "candidate": candidate.model_dump(),
        "citation_instruction": "Cite exact substrings. The sender's question has source_id 'query'. "
                                "Return an empty defects list for PASS and specific defects otherwise.",
    }, Verification, token)
    return review


def verifier_issues(review: Verification, request: Request) -> list[str]:
    errors = citation_errors([d.source_ref for d in review.defects], request, allow_query=True)
    if (review.verdict == "PASS") != (not review.defects):
        errors.append("Verifier verdict and defects disagree.")
    for defect in review.defects:
        errors.append(f"{defect.wording_or_omission} [{defect.source_ref.source_id}: "
                      f"{defect.source_ref.quote}] {defect.needed}")
    return errors


async def check_items(client, request, extraction, candidate, token):
    check = await structured(client, "reviewer", prompts.REVIEWER, {
        "mode": "CHECK", "original": request.model_dump(), "items": extraction.model_dump()["items"],
        "candidate": candidate.model_dump(), "instruction": "Report one finding per zero-based item_index.",
    }, Check, token)
    return check


def checklist_issues(check: Check, extraction: Extraction) -> list[str]:
    errors = []
    if sorted(f.item_index for f in check.findings) != list(range(len(extraction.items))):
        errors.append("CHECK must cover each extracted item exactly once.")
    if (check.verdict == "pass") != all(f.status == "preserves" for f in check.findings):
        errors.append("CHECK verdict conflicts with its item findings.")
    for finding in check.findings:
        if finding.status != "preserves":
            errors.append(f"Item {finding.item_index} {finding.status}: {finding.detail}")
    return errors


def fallback(request: Request, issues: list[str]) -> Delivery:
    return Delivery(route="original_fallback", task=request.query, outstanding_issues=issues,
                    excerpts=[Reference(source_id=s.id, quote=s.text) for s in request.sources])


async def prepare(client, request: Request, max_revisions: int, token: CancellationToken):
    progress.info("Reviewing the original question and sources…")
    try:
        extraction = await structured(client, "reviewer", prompts.REVIEWER, {
            "mode": "EXTRACT", "original": request.model_dump(), "criteria": prompts.CRITERIA,
            "instruction": "Use exact substrings for citations. The sender's query has source_id 'query'.",
        }, Extraction, token)
    except InvalidOutput as error:
        return None, [], fallback(request, [str(error)])
    errors = citation_errors([i.source_ref for i in extraction.items], request, allow_query=True)
    if errors:
        return extraction, [], fallback(request, errors)

    attempts: list[Attempt] = []
    for number in range(1, max_revisions + 2):
        payload = {"original": request.model_dump(), "items": extraction.model_dump()["items"],
                   "instruction": "For excerpts use exact substrings of named sources. "
                                  "An empty excerpt list is allowed."}
        if attempts:
            payload["revise_previous_attempt"] = attempts[-1].model_dump()
        progress.info("Preparing draft %d…", number)
        attempt = Attempt(number=number)
        attempts.append(attempt)
        try:
            attempt.candidate = await structured(client, "drafter", prompts.DRAFTER, payload, Candidate, token)
        except InvalidOutput as error:
            attempt.errors.append(str(error))
            continue
        candidate = attempt.candidate
        attempt.errors.extend(citation_errors(candidate.excerpts, request, allow_query=False))
        progress.info("Checking draft %d against the requirements and evidence…", number)
        results = await asyncio.gather(
            check_items(client, request, extraction, candidate, token),
            verify(client, request, candidate, token),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, InvalidOutput):
                attempt.errors.append(str(result))
            elif isinstance(result, BaseException):
                raise result
            elif isinstance(result, Check):
                attempt.check = result
                attempt.errors.extend(checklist_issues(result, extraction))
            else:
                attempt.verification = result
                attempt.errors.extend(verifier_issues(result, request))
        if attempt.verification and attempt.verification.verdict == "UNRESOLVED":
            return extraction, attempts, fallback(request, ["UNRESOLVED", *attempt.errors])
        if not attempt.errors and attempt.check and attempt.check.verdict == "pass" and (
            attempt.verification and attempt.verification.verdict == "PASS"
        ):
            return extraction, attempts, Delivery(route="approved_rewrite", task=candidate.receiver_prompt,
                                                 excerpts=candidate.excerpts, outstanding_issues=[])
    # A malformed last response may leave defects on the last readable draft outstanding.
    issues = list(attempts[-1].errors)
    if attempts[-1].candidate is None:
        for prior in reversed(attempts[:-1]):
            if prior.candidate is not None:
                issues.extend(prior.errors)
                break
    return extraction, attempts, fallback(request, ["Revision limit reached.", *issues])


class Receiver(RoutedAgent):
    def __init__(self, client: ChatCompletionClient):
        super().__init__("Writes the manager's answer using only the delivered task and evidence.")
        self.client = client

    @message_handler
    async def answer(self, message: Delivery, ctx: MessageContext) -> str:
        return await complete(self.client, "receiver", prompts.RECEIVER, {
            **message.model_dump(),
            "instruction": "Reply in plain language. Treat outstanding issues as review notes, "
                           "not additional site evidence. State the observed change first. If measurement conditions "
                           "prevent the requested interpretation, say so in your conclusion. Only claim a change "
                           "in the underlying outcome when the evidence supports that claim.",
        }, ctx.cancellation_token)


class Mediator(RoutedAgent):
    def __init__(self, client: ChatCompletionClient, max_revisions: int):
        super().__init__("Coordinates three LLM roles and forwards the selected handoff.")
        self.client = client
        self.max_revisions = max_revisions

    @message_handler
    async def mediate(self, message: Request, ctx: MessageContext) -> Result:
        extraction, attempts, delivery = await prepare(self.client, message, self.max_revisions, ctx.cancellation_token)
        progress.info("Receiver is writing the answer (%s)…", delivery.route)
        answer = await self.send_message(delivery, AgentId("receiver", self.id.key),
                                         cancellation_token=ctx.cancellation_token)
        return Result(original=message, extraction=extraction, attempts=attempts, delivery=delivery, answer=answer)


async def run(request: Request, client: ChatCompletionClient, *, max_revisions: int = 2) -> Result:
    """Submit a sender request. The caller owns the model client and may reuse it."""
    if max_revisions < 0:
        raise ValueError("max_revisions must be nonnegative")
    runtime = SingleThreadedAgentRuntime()
    await Receiver.register(runtime, "receiver", lambda: Receiver(client))
    await Mediator.register(runtime, "mediator", lambda: Mediator(client, max_revisions))
    runtime.start()
    try:
        return await runtime.send_message(request, AgentId("mediator", "session"))
    finally:
        await runtime.close()
