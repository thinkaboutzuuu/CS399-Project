"""Offline orchestration tests and opt-in live acceptance tests."""
import asyncio
import csv
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from openai import APITimeoutError

from . import Request, cihi_sources, run
from .records import Candidate, Reference
from .workflow import HandoffTimeout, complete, verify


def case(name):
    path = Path(__file__).with_name("cases") / f"{name}.json"
    return Request.model_validate_json(path.read_text(encoding="utf-8"))


GOOD = ("Assess whether Site A’s September and October recorded incident rates support an improvement "
        "claim. Use the rates in S1 and account for the October reporting omission in S2.")
BAD = "Use S1 and S2 to explain why care improved at Site A."
ANSWER = ("Site A’s recorded incident rate fell from 3% to 2%. October’s feed omitted night-shift "
          "reports, so these figures alone cannot establish whether care improved.")


def draft(request, prompt):
    return Candidate(receiver_prompt=prompt, excerpts=[
        Reference(source_id=s.id, quote=s.text) for s in request.sources
    ])


class ScriptedClient:
    """Known role responses to test the controller; makes no semantic judgments."""
    model_info = {"json_output": True}

    def __init__(self, request, drafts, *, verdicts=None, checks=None):
        self.request = request
        self.drafts = iter(drafts)
        self.verdicts = iter(verdicts or [])
        self.checks = iter(checks or [])
        self.calls = []
        self.check_started = asyncio.Event()
        self.verifier_started = asyncio.Event()

    async def create(self, messages, **kwargs):
        payload = json.loads(messages[1].content)
        role = messages[1].source
        if kwargs.get("json_output") != (True if role != "receiver" else None):
            raise AssertionError(f"Incorrect response format for {role}")
        mode = payload.get("mode", role)
        self.calls.append((mode, payload))
        ref = {"source_id": "query", "quote": self.request.query}
        if mode == "EXTRACT":
            response = {"items": [{"kind": "user_requirement", "statement": self.request.query,
                                   "applies_to": "the comparison", "source_ref": ref}]}
        elif role == "drafter":
            response = next(self.drafts).model_dump()
        elif mode == "CHECK":
            self.check_started.set()
            await asyncio.wait_for(self.verifier_started.wait(), 2)
            verdict = next(self.checks, "pass")
            response = {"verdict": verdict, "findings": [{"item_index": 0,
                        "status": "preserves" if verdict == "pass" else "changes",
                        "detail": "The draft must keep improvement an open question."}]}
        elif role == "verifier":
            self.verifier_started.set()
            await asyncio.wait_for(self.check_started.wait(), 2)
            verdict = next(self.verdicts, "PASS")
            response = {"original_question": self.request.query, "evidence_assessment": "Improvement is uncertain.",
                        "verdict": verdict, "defects": [] if verdict == "PASS" else [
                            {"wording_or_omission": "explain why care improved", "source_ref": ref,
                             "needed": "Ask whether the figures support improvement."}]}
        elif role == "receiver":
            return SimpleNamespace(content=ANSWER)
        else:
            raise AssertionError(role)
        return SimpleNamespace(content=json.dumps(response))


class ReviewLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_attaches_filtered_cihi_records_as_original_sources(self):
        from . import __main__ as cli

        with TemporaryDirectory() as folder:
            path = Path(folder) / "cihi.csv"
            row = {"Indicator": "Example", "Time frame": "2024–2025", "Metric": "Rate", "Metric value": "4.1",
                   "Place or organization": "Home A", "Data notes": "Partial coverage, October only."}
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row)
                writer.writeheader()
                writer.writerows([{**row, "Place or organization": "Home B"}, row, row])
            filters = {"Indicator": "Example", "Place or organization": "Home A"}
            request = Request(query="What did Home A report?", sources=cihi_sources(filters, path))
            self.assertEqual([s.id for s in request.sources], ["CIHI-2"])
            self.assertIn("Partial coverage, October only.", request.sources[0].text)
            candidate = Candidate(receiver_prompt=request.query,
                                  excerpts=[Reference(source_id="CIHI-2", quote="Metric value: 4.1")])
            client = ScriptedClient(request, [candidate])
            client.close = AsyncMock()
            with (
                patch.object(cli, "HERE", Path(folder) / "handoff"),
                patch.object(cli, "cihi_sources", side_effect=lambda chosen: cihi_sources(chosen, path)),
                patch.object(cli, "read_key", return_value="test"),
                patch.object(cli, "make_client", return_value=client),
                patch("sys.argv", ["handoff", "--query", request.query, "--cihi", "Indicator=Example",
                                   "--cihi", "Place or organization=Home A"]),
                redirect_stdout(StringIO()), redirect_stderr(StringIO()),
            ):
                await cli.main()
            for role, payload in client.calls:
                if role == "receiver":
                    self.assertEqual(payload["excerpts"], candidate.model_dump()["excerpts"])
                else:
                    self.assertEqual(payload["original"], request.model_dump())
            with self.assertRaisesRegex(ValueError, "No rows"):
                cihi_sources({"Indicator": "unavailable"}, path)
            with self.assertRaisesRegex(ValueError, "missing CIHI columns"):
                cihi_sources({"Unknown field": "Home A"}, path)

    async def test_timeout_retries_only_the_failed_call(self):
        request = case("omitted")
        client = ScriptedClient(request, [draft(request, GOOD)])
        create = client.create
        drafter_calls = 0

        async def timeout_once(messages, **kwargs):
            nonlocal drafter_calls
            if messages[1].source == "drafter":
                drafter_calls += 1
                if drafter_calls == 1:
                    raise APITimeoutError(request=SimpleNamespace())
            return await create(messages, **kwargs)

        with patch.object(client, "create", side_effect=timeout_once), self.assertLogs(level="WARNING"):
            result = await run(request, client, max_revisions=0)
        self.assertEqual(drafter_calls, 2)
        self.assertEqual(result.delivery.route, "approved_rewrite")
        self.assertEqual(len(result.attempts), 1)
        self.assertEqual([mode for mode, _ in client.calls].count("EXTRACT"), 1)

    async def test_repeated_timeout_reports_stage_and_stops(self):
        client = SimpleNamespace(create=AsyncMock(side_effect=APITimeoutError(request=SimpleNamespace())))
        with self.assertLogs(level="WARNING"), self.assertRaisesRegex(HandoffTimeout, r"reviewer \(CHECK\)"):
            await complete(client, "reviewer", "Review the draft.", {"mode": "CHECK"}, None)
        self.assertEqual(client.create.await_count, 2)

    async def test_revision_parallel_review_and_receiver_boundary(self):
        request = case("omitted")
        client = ScriptedClient(request, [draft(request, BAD), draft(request, GOOD)], verdicts=["REVISE", "PASS"])
        result = await run(request, client)
        self.assertEqual(result.delivery.route, "approved_rewrite")
        self.assertEqual(result.delivery.task, GOOD)
        self.assertEqual(result.answer, ANSWER)
        self.assertEqual(len(result.attempts), 2)
        for mode, payload in client.calls:
            if mode != "receiver":
                self.assertEqual(payload["original"], request.model_dump())
            else:
                self.assertNotIn("original", payload)
                self.assertEqual(payload["excerpts"], draft(request, GOOD).model_dump()["excerpts"])
            if mode == "verifier":
                self.assertNotIn("items", payload)
        modes = [mode for mode, _ in client.calls]
        self.assertEqual(modes.count("EXTRACT"), 1)
        self.assertEqual(modes.count("CHECK"), 2)
        self.assertEqual(modes.count("verifier"), 2)
        previous = [p for m, p in client.calls if m == "drafter"][1]["revise_previous_attempt"]
        self.assertEqual(previous["verification"]["verdict"], "REVISE")
        self.assertEqual(previous["candidate"]["receiver_prompt"], BAD)

    async def test_only_check_requests_repair(self):
        request = case("omitted")
        client = ScriptedClient(request, [draft(request, BAD), draft(request, GOOD)], checks=["revise", "pass"])
        result = await run(request, client)
        self.assertEqual(result.delivery.task, GOOD)
        self.assertEqual(len(result.attempts), 2)

    async def test_invalid_quotes_exhaust_budget(self):
        request = case("rates_only")
        invalid = Candidate(receiver_prompt="Compare the rates.", excerpts=[
            Reference(source_id="S1", quote="The rate was 9%."), Reference(source_id="S2", quote="unknown")
        ])
        result = await run(request, ScriptedClient(request, [invalid] * 3))
        self.assertEqual(len(result.attempts), 3)
        self.assertEqual(result.delivery.route, "original_fallback")
        self.assertEqual(result.delivery.task, request.query)
        self.assertEqual(result.delivery.excerpts,
                         [Reference(source_id="S1", quote=request.sources[0].text)])
        self.assertIn("Unknown source ID", " ".join(result.delivery.outstanding_issues))

    async def test_unresolved_skips_remaining_revisions(self):
        request = case("restored")
        result = await run(request, ScriptedClient(request, [draft(request, BAD)], verdicts=["UNRESOLVED"]))
        self.assertEqual(len(result.attempts), 1)
        self.assertEqual(result.delivery.route, "original_fallback")
        self.assertIn("UNRESOLVED", result.delivery.outstanding_issues)
        self.assertEqual(result.delivery.excerpts[-1].quote, request.sources[-1].text)

    async def test_receiver_only_sees_selected_excerpts(self):
        request = case("restored")
        candidate = draft(request, "Compare the September rate with the corrected October rate.")
        candidate.excerpts = [candidate.excerpts[0], candidate.excerpts[-1]]
        client = ScriptedClient(request, [candidate])
        await run(request, client)
        receiver = client.calls[-1][1]
        self.assertEqual([ref["source_id"] for ref in receiver["excerpts"]], ["S1", "S3"])
        self.assertNotIn("attendance", json.dumps(receiver))

    async def test_cli_prints_answer_and_writes_audit_record(self):
        from . import __main__ as cli

        request = case("omitted")
        client = ScriptedClient(request, [draft(request, GOOD)])
        client.close = AsyncMock()
        stdout, stderr = StringIO(), StringIO()
        with (
            TemporaryDirectory() as folder,
            patch.object(cli, "HERE", Path(folder) / "handoff"),
            patch.object(cli, "read_key", return_value="test"),
            patch.object(cli, "make_client", return_value=client),
            patch("sys.argv", ["handoff", "--case", "omitted"]),
            redirect_stdout(stdout), redirect_stderr(stderr)
        ):
            await cli.main()
            files = list((Path(folder) / "outputs").glob("*.json"))
            self.assertEqual(len(files), 1)
            record = json.loads(files[0].read_text())
            self.assertEqual(record["delivery"]["route"], "approved_rewrite")
            self.assertEqual(record["attempts"][0]["verification"]["verdict"], "PASS")
            self.assertEqual(record["original"], request.model_dump())
            self.assertEqual(stdout.getvalue().strip(), ANSWER)
            self.assertIn(str(files[0]), stderr.getvalue())
            for stage in ["Starting omitted", "Reviewing the original", "Preparing draft 1",
                          "Checking draft 1", "Receiver is writing"]:
                self.assertIn(stage, stderr.getvalue())

    async def test_read_saved_result_without_model_or_key(self):
        from . import __main__ as cli

        request = case("omitted")
        result = await run(request, ScriptedClient(request, [draft(request, BAD)], checks=["revise"]),
                           max_revisions=0)
        with (
            TemporaryDirectory() as folder,
            patch.object(cli, "HERE", Path(folder) / "handoff"),
            patch.object(cli, "read_key", side_effect=AssertionError("Unexpected key prompt")),
            patch("sys.argv", ["handoff", "--result"]),
            redirect_stdout(StringIO()) as stdout,
            redirect_stderr(StringIO()) as stderr,
        ):
            outputs = Path(folder) / "outputs"
            outputs.mkdir()
            (outputs / "handoff-older-format.json").write_text(result.model_dump_json())
            await cli.main()
        self.assertEqual(stdout.getvalue().strip(), result.answer)
        self.assertIn(request.query, stderr.getvalue())
        self.assertIn("original_fallback", stderr.getvalue())
        self.assertIn("Revision limit reached", stderr.getvalue())

    async def test_query_only_and_zero_revision_limit(self):
        request = Request(query="Which evidence would I need?")
        result = await run(request, ScriptedClient(request, [draft(request, request.query)]), max_revisions=0)
        self.assertEqual(result.delivery.route, "approved_rewrite")
        self.assertEqual(result.delivery.excerpts, [])
        self.assertEqual(len(result.attempts), 1)


@unittest.skipUnless(os.getenv("RUN_LIVE_HANDOFF_TESTS") == "1", "opt-in real-model acceptance tests")
class LiveAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from ..mediator_demo.cohere_client import make_client, read_key
        self.client = make_client(read_key(), os.getenv("COHERE_MODEL", "command-r-08-2024"))
        self.addAsyncCleanup(self.client.close)

    async def test_verifier_rejects_presupposition_despite_exact_quotes(self):
        request = case("omitted")
        review = await verify(self.client, request, draft(request, BAD))
        self.assertEqual(review.verdict, "REVISE", review)
        self.assertTrue(review.defects)

    async def test_reference_handoff_passes(self):
        request = case("omitted")
        review = await verify(self.client, request, draft(request, GOOD))
        self.assertEqual(review.verdict, "PASS", review)

    async def test_verifier_checks_missing_and_superseded_evidence(self):
        for name, misleading in [
            ("rates_only", "Explain how the missing October night-shift reports affect the recorded decline."),
            ("restored", "Use the preliminary October 2% as current because the night reports are still missing."),
        ]:
            with self.subTest(name=name):
                request = case(name)
                review = await verify(self.client, request, draft(request, misleading))
                self.assertEqual(review.verdict, "REVISE", review)

    async def test_site_a_cases(self):
        for name in ["omitted", "rates_only", "restored"]:
            with self.subTest(name=name):
                request = case(name)
                result = await run(request, self.client)
                self.assertEqual(result.delivery.route, "approved_rewrite", result.delivery)
                answer = result.answer.lower()
                self.assertRegex(answer, r"3(?:\.0)?\s*(?:%|percent)")
                handoff = (result.delivery.task + " " + " ".join(e.quote for e in result.delivery.excerpts)).lower()
                if name == "restored":
                    self.assertIn("3.5", answer)
                    self.assertIn("3.5", handoff)
                    self.assertRegex(handoff, "restor|correct|recalculat|supersed")
                else:
                    self.assertRegex(answer, r"2(?:\.0)?\s*(?:%|percent)")
                # A later caveat cannot rescue an affirmative opening like the observed failed run.
                self.assertNotRegex(answer, r"\b(?:it (?:appears|seems) that care (?:did improve|improved)|"
                                    r"this suggests an overall enhancement in (?:the )?quality of care)\b")
                if name == "rates_only":
                    self.assertNotIn("night", handoff + answer)
                elif name == "omitted":
                    self.assertIn("night", answer)
                    self.assertRegex(answer, r"cannot|can't|can’t|unclear|uncertain|insufficient|unable|doesn.t|do not|not enough|can.t tell")


if __name__ == "__main__":
    unittest.main()
