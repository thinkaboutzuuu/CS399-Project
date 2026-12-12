import asyncio
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from autogen_core import CancellationToken, FunctionCall
from autogen_core.models import CreateResult, FunctionExecutionResultMessage, RequestUsage, SystemMessage, UserMessage
from autogen_ext.models.replay import ReplayChatCompletionClient
from openai import BadRequestError, RateLimitError, UnprocessableEntityError
from openpyxl import Workbook
from PIL import Image

from .agents import Answer, Evidence, Feedback, run
from .charts import _plot
from .cihi import FALLS, NATIONAL_LTC_FILTERS, SAMPLE_PATH
from .deliberation import Workspace
from .family import Definition, ExplanationRequest, IMPROVED_FUNCTION, WORSENED_FUNCTION
from .prompts import COORDINATOR, ROLES
from .providers import DEFAULT_PROVIDER, api_key, check_provider, gemini_bad_request_reason
from .trends import Query, RateTable, evaluate


def model_action(tool, **arguments):
    return CreateResult(finish_reason="function_calls", usage=RequestUsage(0, 0), cached=False,
                        content=[FunctionCall(id=f"call-{tool}", name=tool, arguments=json.dumps(arguments))])


def model_replay(actions):
    return ReplayChatCompletionClient(actions, model_info={
        "vision": False, "function_calling": True, "json_output": False,
        "family": "unknown", "structured_output": False})


class BlackboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.graph_dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "graphs"
        self.ask = partial(run, graph_dir=self.graph_dir)
        self.table = RateTable(SAMPLE_PATH)
        self.question = "Show the falls rate trend from 2021 to 2024."

    def scoped_export(self):
        path = self.graph_dir.parent / "cihi.csv"
        base = {**NATIONAL_LTC_FILTERS, "Province/territory": "", "Indicator": "", "Time frame": "", "Metric value": "",
                "Performance comparison": ""}
        pain = "Experiencing Pain in Long-Term Care"
        worse_pain = "Experiencing Worsened Pain in Long-Term Care"
        places = [("Canada", "National", "-", pain, ["10", "12", "16"]),
                  ("Canada", "National", "-", worse_pain, ["9", "9", "9.1"]),
                  ("Sunnyside Home (Ont.)", "Facility", "Ontario", worse_pain, ["15", "16", "16.2"]),
                  ("Ontario Peer Home", "Facility", "Ontario", worse_pain, ["10", "11", "12"]),
                  ("Alberta Peer Home", "Facility", "Alberta", worse_pain, ["40", "45", "50"]),
                  ("Ontario", "Province/territory", "Ontario", pain, ["5", "4", "4.5"]),
                  ("Ontario", "Province/territory", "Ontario", worse_pain, ["7", "8", "9"]),
                  ("AgeCare — Trilogy (Ont.)", "Facility", "Ontario", IMPROVED_FUNCTION, ["21", "22", "23"]),
                  ("AgeCare — Trilogy (Ont.)", "Facility", "Ontario", WORSENED_FUNCTION, ["30", "31", "34"])]
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=base)
            writer.writeheader()
            for name, level, province, metric, rates in places:
                for year, value in enumerate(rates, 2022):
                    writer.writerow({**base, "Place or organization": name, "Reporting level": level,
                                     "Province/territory": province, "Indicator": metric,
                                     "Time frame": f"{year}–{year + 1}", "Metric value": value,
                                     "Performance comparison": "Below average performance"
                                     if name.startswith("Sunnyside") and year == 2024 else ""})
        return RateTable(path)

    async def test_overall_quality_comparison_uses_same_year_facility_peers(self):
        import dashboard_server

        question = "How does Sunnyside Home's quality of care compare with other LTC homes in Ontario?"
        table = self.scoped_export()
        with patch.object(dashboard_server, "build_client") as factory:
            result = await dashboard_server.ask(question, table, "")
        factory.assert_not_called()
        self.assertEqual(result["status"], "accepted")
        self.assertIn("2024–2025", result["summary"])
        row = next(row for row in result["evidence"]["rows"] if row["period"] == "Experiencing worsened pain")
        self.assertEqual(row["values"], ["16.2", "12"])
        self.assertEqual(row["peerCount"], 1)
        actions = [
            ("set_intent", {"goal": "Compare the home's overall rates against other reporting homes in Ontario",
                            "deliverables": ["answer", "table"], "places": ["Sunnyside Home"],
                            "all_indicators": True, "peer_comparison": True, "time_scope": "same_period"}),
            ("assign", {"role": "query", "task": "Retrieve the Ontario comparison."}),
            ("lookup_peer_comparison", {"place": "Sunnyside Home"}),
            ("post", {"message": "E1 has the same-year peer rates."}),
            ("assign", {"role": "evaluation", "task": "Review the comparison."}),
            ("endorse", {"answer": "Sunnyside reported more worsened pain than the peer median.", "references": ["E1"]}),
        ]
        for provider in ("gemini", "cohere"):
            with self.subTest(provider=provider):
                client = model_replay([json.dumps({"tool": tool, "arguments": arguments}) for tool, arguments in actions])
                with patch.object(dashboard_server, "build_client", return_value=client) as factory:
                    live = await dashboard_server.ask(question, table, "live-key", provider=provider)
                factory.assert_called_once_with("live-key", provider)
                self.assertEqual(live["mode"], "model")
                self.assertEqual(live["provider"], provider.capitalize())
                self.assertEqual(live["evidence"], result["evidence"])
                self.assertIn("more worsened pain", live["summary"])
                self.assertTrue(all(not call["tools"] for call in client.create_calls))
                self.assertIn("lookup_peer_comparison", client.create_calls[2]["messages"][0].content)
                self.assertIn("16.2", client.create_calls[5]["messages"][1].content)
                for call in client.create_calls:
                    self.assertEqual(call["extra_create_args"],
                                     {"response_format": {"type": "json_object"}})

        limited = model_replay([])
        limited.create = AsyncMock(side_effect=RateLimitError(
            "rate limited", response=SimpleNamespace(request=None, headers={}, status_code=429), body=None))
        with patch.object(dashboard_server, "build_client", return_value=limited):
            recovered = await dashboard_server.ask(question, table, "live-key")
        self.assertEqual(recovered["mode"], "local_recovery")
        self.assertEqual(recovered["evidence"], result["evidence"])

    async def test_dashboard_continues_national_benchmark_comparison(self):
        import dashboard_server

        table = self.scoped_export()
        question = ("Is Sunnyside Home's rate of residents experiencing worsened pain "
                    "significantly different from the national average?")
        with patch.object(dashboard_server, "DEFAULT_GRAPH_DIR", self.graph_dir):
            latest = await dashboard_server.ask(question, table, "")
            previous = await dashboard_server.ask("What about 2023?", table, "", history=(
                {"question": question, "answer": latest["answer"]},
            ))
        self.assertEqual(latest["status"], "accepted")
        self.assertIn("statistically worse", latest["answer"])
        self.assertEqual(latest["evidence"]["rows"], [{"period": "2024–2025", "values": ["9.1", "16.2"]}])
        self.assertTrue((self.graph_dir / latest["graph"]).is_file())
        self.assertEqual(previous["status"], "accepted")
        self.assertIn("rate gap alone cannot establish statistical significance", previous["answer"])
        self.assertEqual(previous["evidence"]["rows"][0]["period"], "2023–2024")

    async def test_live_conversational_reply_receives_recent_turns(self):
        client = model_replay([model_action("reply", message="You're welcome. Let me know what to explore next.")])
        self.addAsyncCleanup(client.close)
        board = await self.ask("Thanks!", self.table, client=client,
                               history=({"question": self.question, "answer": "The rate fell."},))
        self.assertEqual(board.latest(Answer).status, "accepted")
        self.assertEqual(board.query_count, 0)
        state = json.loads(client.create_calls[0]["messages"][1].content)
        self.assertEqual(state["recent_turns"][0]["question"], self.question)

    async def test_panel_followup_uses_its_source_instead_of_the_latest_turn(self):
        import dashboard_server

        context = {"title": "Created Graph", "text": "The selected Ontario trend.",
                   "question": "Chart pain in Ontario from 2022 to 2024."}
        history = ({"question": "What was the Canada pain rate in 2024?", "answer": "16%."},)
        with patch.object(dashboard_server, "DEFAULT_GRAPH_DIR", self.graph_dir):
            result = await dashboard_server.ask("Which year was lowest?", self.scoped_export(), "",
                                                history=history, context=context)
        self.assertEqual(result["status"], "accepted")
        self.assertIn("4% in 2023–2024", result["summary"])
        self.assertIn("Ontario", result["evidence"]["sources"][0])

    async def test_snowball_recap_retains_requests_and_panels_beyond_recent_answers(self):
        client = model_replay([model_action("reply", message="You're welcome.")])
        self.addAsyncCleanup(client.close)
        old_card = {"title": "Evidence", "text": "Earlier observations"}
        first = {"question": "Keep the fiscal years in the comparison.", "answer": "Understood.", "context": old_card}
        history = (first, *({"question": f"Request {number}", "answer": "Done."} for number in range(5)))
        card = {"title": "General Results", "text": "A recent result", "question": "Compare rates."}
        await self.ask("Thanks!", self.table, client=client, history=history, context=card)
        state = json.loads(client.create_calls[0]["messages"][1].content)
        recap = state["request_recap"]
        self.assertEqual(recap["latest_request"], "Thanks!")
        self.assertEqual(recap["selected_card"], card)
        self.assertEqual(recap["prior_requests"][0], {"question": first["question"], "context": old_card})
        self.assertEqual(len(state["recent_turns"]), 4)

    async def test_council_question_uses_published_provincial_rates_and_named_graph(self):
        table = self.scoped_export()
        question = ("Using the attached CIHI dataset, make a chart or set of charts showing how pain among "
                    "Ontario long-term care residents has changed over time. so that I can conclude from "
                    "the chart to answer the council’s question.")
        board = await self.ask(question, table)
        answer = board.latest(Answer)
        self.assertEqual(answer.status, "accepted")
        self.assertEqual([p.rate for p in board.latest(Evidence).points], [Decimal("5"), Decimal("4"), Decimal("4.5")])
        self.assertIn("Ontario (Province/territory)", answer.text)
        self.assertIn("ontario", Path(answer.graph.filename).name)
        with Image.open(answer.graph.filename) as graph:
            self.assertIn("Ontario", graph.info["Description"])
        worsened = await self.ask("How has worsening pain in Ontario changed since 2023?", table)
        self.assertEqual([p.rate for p in worsened.latest(Evidence).points], [8, 9])
        comparison = await self.ask("Compare pain in Ontario and Canada over time.", table)
        self.assertEqual(comparison.latest(Query).kind, "comparison")
        self.assertEqual(set(comparison.latest(Query).labels()), {"Ontario", "Canada"})
        self.assertEqual(comparison.latest(Answer).graph.chart_type, "line")
        single = await self.ask("Compare pain in Ontario and Canada in 2024.", table)
        self.assertEqual(single.latest(Answer).graph.chart_type, "bars")
        for question in ("Chart pain in Quebec over time.", "Show pain at Maple Home in Ontario."):
            result = await self.ask(question, table)
            self.assertEqual(result.latest(Answer).status, "clarify")
            self.assertEqual(result.query_count, 0)

    async def test_two_functioning_indicators_with_and_without_a_named_home(self):
        table = self.scoped_export()
        question = ("Both Improved and Worsened Physical Functioning went up for us in the most recent year. "
                    "How can more residents be getting better and more residents be getting worse at the same time? Is the data wrong?")
        unnamed = (await self.ask(question, table)).latest(Answer)
        self.assertEqual(unnamed.status, "accepted")
        self.assertIn("same partial assistance", unnamed.text)
        self.assertIn("Which long-term care home", unnamed.text)
        self.assertEqual(unnamed.text.count("https://www.cihi.ca"), 2)
        self.assertIsNone(unnamed.graph)
        named = await self.ask(question.replace("for us", "at Trilogy in Ontario"), table)
        self.assertEqual(named.latest(Query).place.level, "Facility")
        self.assertEqual([p.year for p in named.latest(Evidence).points], [2023, 2024])
        self.assertEqual([p.other_rate for p in named.latest(Evidence).points], [31, 34])
        self.assertEqual(named.latest(Answer).graph.chart_type, "line")

    async def test_feedback_reopens_query_and_exposes_reversal(self):
        board = await self.ask(self.question, self.table)
        self.assertEqual([p.author for p in board.posts],
                         ["user", "interaction", "query", "evaluation", "query", "evaluation", "interaction"])
        self.assertEqual(board.posts[3].content.verdict, "request_annual")
        self.assertEqual(board.latest(Feedback).verdict, "accept")
        self.assertIn("changed direction", board.latest(Answer).text)
        self.assertIn("-3.0 percentage points", board.latest(Answer).text)
        self.assertEqual([p.year for p in board.latest(Evidence).points], [2021, 2022, 2023, 2024])
        self.assertEqual(board.latest(Answer).graph.chart_type, "line")
        self.assertEqual([p.tool for p in board.posts if p.tool], ["lookup_rates", "lookup_rates", "draw_graph"])

    async def test_endpoint_question_needs_one_lookup(self):
        board = await self.ask(self.question.replace("trend", "net change"), self.table)
        self.assertEqual(board.query_count, 1)
        self.assertEqual(board.latest(Answer).status, "accepted")
        self.assertIsNone(board.latest(Evidence).annual_pattern)
        self.assertEqual(board.latest(Answer).graph.chart_type, "bars")

    async def test_adjacent_years_are_already_complete(self):
        board = await self.ask(self.question.replace("2021", "2023"), self.table)
        self.assertEqual(board.query_count, 1)
        self.assertIn("fell every year", board.latest(Answer).text)

    async def test_budget_and_missing_endpoint(self):
        for question in [self.question, self.question.replace("2021", "2020")]:
            board = await self.ask(question, self.table, max_queries=1)
            self.assertEqual(board.latest(Answer).status, "insufficient")
            self.assertEqual(board.query_count, 1)
            self.assertIsNone(board.latest(Answer).graph)
        self.assertFalse(self.graph_dir.exists())

    async def test_missing_interior_year(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gaps.csv"
            path.write_text("metric,year,rate\nfalls rate,2021,42\nfalls rate,2024,41\n")
            board = await self.ask(self.question, RateTable(path))
        self.assertEqual(board.query_count, 2)
        self.assertIn("missing years", board.latest(Answer).text)

    async def test_cihi_uses_national_fiscal_rates_and_preserves_gaps(self):
        first = {**NATIONAL_LTC_FILTERS, "Indicator": FALLS, "Time frame": "2023–2024", "Metric value": "15.2"}
        last = {**first, "Time frame": "2024–2025", "Metric value": "16.5"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cihi.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=first)
                writer.writeheader()
                writer.writerows([first, last, last, {**last, "Place or organization": "Ontario", "Metric value": "98"},
                                  {**last, "Main metric": "No", "Metric value": "800"},
                                  {**first, "Time frame": "2022–2023", "Metric value": "Suppressed"}])
            table = RateTable(path)
            board = await self.ask("Show the falls rate trend from 2023 to 2024.", table)
            self.assertEqual(board.latest(Answer).status, "accepted")
            self.assertIn("2024–2025 16.5%", board.latest(Answer).text)
            self.assertIn("Canada", board.latest(Evidence).source)
            missing = await self.ask("Show the falls rate trend from 2022 to 2024.", table)
            self.assertEqual(missing.latest(Answer).status, "insufficient")
            with path.open("a", newline="") as stream:
                csv.DictWriter(stream, fieldnames=first).writerow({**last, "Metric value": "99"})
            with self.assertRaisesRegex(ValueError, "Conflicting CIHI records"):
                RateTable(path)

    def test_ltc_workbooks_share_rates_and_expose_only_present_columns(self):
        base = {**NATIONAL_LTC_FILTERS, "Place or organization": "Test Home", "Reporting level": "Facility",
                "Province/territory": "Ontario", "Indicator": FALLS, "Time frame": "2024–2025",
                "Metric value": 16.5}
        reduced = {name: value for name, value in base.items() if value != "Not applicable"}
        lower = "Confidence interval lower limit"
        upper = "Confidence interval upper limit"
        tables = []
        with tempfile.TemporaryDirectory() as folder:
            for name, row in (("with_hl", {**base, lower: 15.2, upper: 17.8}), ("without_hl", reduced)):
                path = Path(folder) / f"{name}.xlsx"
                workbook = Workbook()
                workbook.active.title = "Overview"
                workbook.active["B2"] = "Summary"
                sheet = workbook.create_sheet("Ontario")
                sheet["B5"] = "Source"
                sheet.append([None, *row])
                sheet.append([None, *row.values()])
                sheet.append([None, *row.values()])
                workbook.save(path)
                tables.append(RateTable(path))
        baseline, ablated = tables
        self.assertEqual(baseline.locations, ablated.locations)
        self.assertEqual(len(baseline.locations), 1)
        filters = {"Place or organization": "Test Home", "Time frame": "2024–2025"}
        question = "What are the confidence limits?"
        full_workspace = Workspace(question, baseline, self.graph_dir, 2, (), None, None)
        full_workspace.read_rows(filters, [lower, upper])
        self.assertEqual(full_workspace.findings["E1"].rows, [{lower: "15.2", upper: "17.8"}])
        reduced_workspace = Workspace(question, ablated, self.graph_dir, 2, (), None, None)
        with self.assertRaisesRegex(ValueError, "Unknown workbook columns"):
            reduced_workspace.read_rows(filters, [lower, upper])

    def scoped_workbook(self):
        base = {**NATIONAL_LTC_FILTERS, "Reporting level": "Facility", "Time frame": "2024–2025",
                "Province/territory": "", "Place or organization": "", "Indicator": "", "Metric value": ""}
        workbook = Workbook()
        workbook.active.title = "Overview"
        for province, name, falls, function in (("Ontario", "Baycrest (Ont.)", 10.1, 12.5),
                                               ("Ontario", "Northern Peer (Ont.)", 19.2, 17.2),
                                               ("New Brunswick", "York Care Centre (N.B.)", 23.2, 37.1)):
            if province not in workbook.sheetnames:
                sheet = workbook.create_sheet(province)
                sheet["B5"] = "Source"
                sheet.append([None, *base])
            sheet = workbook[province]
            for year in range(2021, 2025):
                for indicator, rate in ((FALLS, falls + 2024 - year), (IMPROVED_FUNCTION, function - 2024 + year)):
                    row = {**base, "Place or organization": name, "Province/territory": province,
                           "Time frame": f"{year}–{year + 1}", "Indicator": indicator, "Metric value": round(rate, 1)}
                    sheet.append([None, *row.values()])
        path = self.graph_dir.parent / "ltc.xlsx"
        workbook.save(path)
        return RateTable(path)

    async def test_model_selects_indicator_tables_and_completes_from_existing_evidence(self):
        import dashboard_server

        table = self.scoped_workbook()
        question = "After accounting for differences in resident characteristics, does Baycrest perform better than York Care Centre?"
        names = ["Baycrest", "York Care Centre"]
        lookup = model_action("indicator_table", places=names)
        wording = "Baycrest had fewer falls and York had better results on improved function."
        client = model_replay([lookup, lookup, model_action("draw_graph", reference="E1", chart_type="bars"),
                               model_action("finish", answer=wording, references=["E1"])])
        self.addAsyncCleanup(client.close)
        comparison = await self.ask(question, table, client=client)
        answer = comparison.latest(Answer)
        self.assertEqual((comparison.route, answer.status, comparison.query_count), ("indicator_table", "accepted", 1))
        self.assertEqual(answer.graph.selection, "model")
        self.assertTrue(Path(answer.graph.filename).exists())
        self.assertTrue(answer.text.startswith(wording))
        self.assertIn("more favorable reported rate on 1 of 2", answer.text)
        self.assertIn("York Care Centre (N.B.) had a more favorable rate on 1", answer.text)
        self.assertIn("head-to-head significance test would need separate evidence", answer.text)
        self.assertIn("already returned E1", client.create_calls[2]["messages"][1].content)

        profile_goal = {"goal": "Summarize the home's overall results", "deliverables": ["answer", "table"],
                        "all_indicators": True, "places": ["Baycrest"]}
        profile_answer = {"answer": "Baycrest reported two indicators.", "references": ["E1"]}
        profile_steps = [("set_intent", profile_goal), ("indicator_table", {"places": ["Baycrest"]}),
                         ("finish", profile_answer), ("endorse", profile_answer)]
        profile_client = model_replay([json.dumps({"tool": tool, "arguments": args}) for tool, args in profile_steps])
        with patch.object(dashboard_server, "build_client", return_value=profile_client):
            profile = await dashboard_server.ask("Give me the lay of the land for Baycrest.", table, "test", provider="cohere")
        self.assertEqual((profile["mode"], profile["route"], profile["status"]), ("model", "indicator_table", "accepted"))
        self.assertEqual(profile["summary"], "Baycrest reported two indicators.")
        self.assertEqual(profile["evidence"]["series"], ["Baycrest (Ont.)"])

        wrong_search = {"search": "unpublished facility name"}
        steps = [
            ("query", {}), ("catalog", wrong_search), ("catalog", wrong_search),
            ("set_intent", {"goal": "Compare reported indicators across both homes", "places": names,
                            "deliverables": ["answer", "table"], "all_indicators": True, "time_scope": "same_period"}),
            ("indicator_table", {"places": names}),
            ("finish", {"answer": wording, "references": ["E1"]}),
            ("endorse", {"answer": wording, "references": ["E1"]}),
        ]
        recovering = model_replay([json.dumps({"tool": tool, "arguments": args}) for tool, args in steps])
        with patch.object(dashboard_server, "build_client", return_value=recovering):
            result = await dashboard_server.ask(question, table, "test", provider="cohere")
        self.assertEqual((result["mode"], result["status"]), ("model", "accepted"))
        self.assertEqual(result["evidence"]["series"], ["Baycrest (Ont.)", "York Care Centre (N.B.)"])
        recovery_prompt = recovering.create_calls[3]["messages"]
        self.assertNotIn('"name": "catalog"', recovery_prompt[0].content)
        state = json.loads(json.loads(recovery_prompt[1].content)[0]["content"])
        self.assertEqual([place["name"] for place in state["published_place_matches_in_request"]],
                         ["Baycrest (Ont.)", "York Care Centre (N.B.)"])
        self.assertFalse(state["evidence_ids"])
        self.assertEqual(state["remaining_source_reads"], 6)
        workspace = Workspace(question, table, self.graph_dir, 2, (), None, "cohere")
        for search in (question, "Baycrest and York Care Centre", ""):
            found = json.loads(workspace.catalog(search).partition("] ")[2])
            self.assertEqual(found["matching_places"], 2)

    async def test_intent_checks_trend_evidence_and_delivers_reviewed_chart(self):
        question = "How is our home doing compared with last year? Show how it's been changing."
        home = ["Baycrest"]
        headline = "Baycrest's falls rate declined across four reported years and improved functioning rose."
        client = model_replay([
            model_action("set_intent", goal="Explain the direction across the home's published indicators",
                         places=home, deliverables=["answer", "table", "chart"], all_indicators=True, time_scope="trend"),
            model_action("indicator_series", places=home, start=2023, end=2024),
            model_action("finish", answer="Both indicators moved in a favorable direction.", references=["E1"]),
            model_action("assign", role="query", task="Retrieve the preceding years to establish the trend."),
            model_action("indicator_series", places=home),
            model_action("post", message="E2 covers four fiscal years for both indicators."),
            model_action("finish", answer=headline, references=["E2"]),
            model_action("endorse", answer=headline, references=["E2"]),
            model_action("draw_graph", reference="E2", chart_type="line"),
            model_action("publish"),
        ])
        self.addAsyncCleanup(client.close)
        board = await self.ask(question, self.scoped_workbook(), client=client,
                               history=({"question": "Show me Baycrest", "answer": "Baycrest reporting profile"},))
        self.assertEqual(board.latest(Answer).status, "accepted")
        self.assertIn("needs at least three", client.create_calls[3]["messages"][1].content)
        self.assertTrue(any(post.author == "evaluation" and post.tool == "endorse" for post in board.posts))
        self.assertTrue(any(post.author == "interaction" and post.tool == "draw_graph" for post in board.posts))
        self.assertEqual(board.route, "indicator_series")
        self.assertTrue(Path(board.latest(Answer).graph.filename).is_file())

    async def test_overall_peer_intent_rejects_single_measure_and_can_revise_after_review(self):
        import dashboard_server

        headline = "Baycrest reported fewer falls and less improvement in physical functioning than the peer median."
        client = model_replay([
            model_action("set_intent", goal="Assess the home's overall performance against local peers", places=["Baycrest"],
                         deliverables=["answer", "table"], all_indicators=True, peer_comparison=True, time_scope="same_period"),
            model_action("lookup_peer_comparison", place="Baycrest", metrics=["falls"]),
            model_action("finish", answer="Baycrest does better than its peers.", references=["E1"]),
            model_action("lookup_peer_comparison", place="Baycrest"),
            model_action("finish", answer="Baycrest does better than its peers.", references=["E2"]),
            model_action("post", message="The measures are mixed. Describe each direction without declaring a winner."),
            model_action("finish", answer=headline, references=["E2"]),
            model_action("endorse", answer=headline, references=["E2"]),
        ])
        self.addAsyncCleanup(client.close)
        table = self.scoped_workbook()
        board = await self.ask("How are we stacking up against the other homes?", table, client=client,
                               context={"title": "Baycrest", "question": "What's Baycrest doing?"})
        self.assertEqual(board.latest(Answer).status, "accepted")
        self.assertIn("missing these indicators", client.create_calls[3]["messages"][1].content)
        self.assertTrue(board.latest(Answer).text.startswith(headline))
        report = next(post.content for post in board.posts if post.tool == "lookup_peer_comparison" and post.author == "query")
        self.assertEqual(len(dashboard_server.home_evidence(report)["rows"]), 2)

    async def test_invalid_coordinator_action_still_publishes_reviewed_evidence(self):
        client = model_replay([
            model_action("assign", role="query", task="Find the indicator names."),
            model_action("read_rows", columns=["metric"], filters={"metric": "falls rate"}),
            model_action("post", message="E1 gives the indicator name."),
            model_action("assign", role="evaluation", task="Check the result."),
            model_action("endorse", answer="The source includes a falls rate.", references=["E1"]),
            CreateResult(finish_reason="stop", usage=RequestUsage(0, 0), cached=False, content="Ready."),
        ])
        self.addAsyncCleanup(client.close)
        board = await self.ask("Which falls measure appears in this file?", self.table, client=client)
        self.assertEqual(board.latest(Answer).status, "accepted")
        self.assertIn("The source includes a falls rate", board.latest(Answer).text)
        self.assertEqual([post.tool for post in board.posts[-3:]], ["assignment_error", "publish", None])

    async def test_repeated_empty_row_search_yields_and_terminates_repeated_assignments(self):
        assignment = model_action("assign", role="query", task="Find the missing metric.")
        lookup = model_action("read_rows", columns=["metric"], filters={"metric": "missing metric"})
        client = model_replay([assignment, lookup, lookup, assignment, lookup])
        self.addAsyncCleanup(client.close)
        board = await self.ask("Which measures appear in this file?", self.table, client=client)
        self.assertEqual(board.query_count, 1)
        messages = [p.content.result for p in board.posts if p.tool == "read_rows"]
        self.assertIn("No matching rows", messages[0])
        self.assertTrue(all("already returned E1" in message for message in messages[1:]))
        self.assertEqual(len(client.create_calls), 5)
        self.assertEqual(board.latest(Answer).status, "insufficient")

    async def test_family_explanations_and_ambiguous_indicators(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cihi.csv"
            row = {**NATIONAL_LTC_FILTERS, "Indicator": WORSENED_FUNCTION,
                   "Time frame": "2024–2025", "Metric value": "17.9"}
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row)
                writer.writeheader()
                for indicator in (WORSENED_FUNCTION, "Experiencing Worsened Pain in Long-Term Care", FALLS):
                    writer.writerow({**row, "Indicator": indicator})
            table = RateTable(path)

        board = await self.ask("Residents seem weaker. How do I explain our worsened number to a family? "
                          "Can it tell me about her mother?", table)
        self.assertEqual([post.author for post in board.posts], ["user", "interaction", "query", "evaluation", "interaction"])
        self.assertTrue(board.latest(ExplanationRequest).inferred)
        self.assertEqual(board.latest(Definition).title, WORSENED_FUNCTION)
        answer = board.latest(Answer)
        self.assertEqual(answer.status, "accepted")
        self.assertIsNone(answer.graph)
        for phrase in ["already needed full help", "caused a change", "own assessments", "fiscal year", "cihi.ca/"]:
            self.assertIn(phrase, answer.text)
        self.assertNotIn("17.9", answer.text)

        falls = await self.ask("What does the falls rate mean?", table)
        self.assertEqual(falls.latest(Definition).title, FALLS)
        self.assertIn("30 days", falls.latest(Answer).text)
        ambiguous = await self.ask("How do I explain the worsened score to my family?", table)
        self.assertEqual(ambiguous.latest(Answer).status, "clarify")
        self.assertEqual(ambiguous.query_count, 0)
        scope = await self.ask("Does it tell me about one resident or the whole home?", table)
        self.assertEqual(scope.latest(Answer).status, "accepted")
        self.assertIn("own assessments", scope.latest(Answer).text)

    async def test_unsupported_filter_requests_clarification(self):
        board = await self.ask(self.question + " In Toronto only.", self.table)
        self.assertEqual(board.query_count, 0)
        self.assertEqual(board.latest(Answer).status, "clarify")

    async def test_model_can_reassign_work_and_answer_from_arbitrary_csv_columns(self):
        client = model_replay([
            model_action("assign", role="evaluation", task="Identify what would establish the answer."),
            model_action("post", message="I need to see the values in the metric column."),
            model_action("assign", role="query", task="Discover the distinct metric names."),
            model_action("read_rows", columns=["missing"], filters={}),
            model_action("read_rows", columns=["metric"], filters={}),
            model_action("post", message="E1 contains the actual metric column."),
            model_action("assign", role="evaluation", task="Check the names against the retrieved rows."),
            model_action("endorse", answer="The file includes a falls rate.", references=["invented"]),
            model_action("endorse", answer="The file includes a falls rate.", references=["E1"]),
            model_action("assign", role="interaction", task="Deliver the answer with its source."),
            model_action("publish"),
        ])
        try:
            board = await self.ask("Which measures appear in this file?", self.table, client=client)
            answer = board.latest(Answer)
            self.assertEqual(answer.status, "accepted")
            self.assertIn("synthetic_rates.csv", answer.text)
            self.assertIn("falls rate", answer.text)
            self.assertIsNone(answer.graph)
            self.assertEqual([p.content.result.split(":")[0] for p in board.posts if p.tool == "assign"],
                             ["evaluation", "query", "evaluation", "interaction"])
            self.assertIn("Unknown CSV columns", next(p.content.result for p in board.posts if p.tool == "read_rows"))
            self.assertTrue(any(result.is_error for m in client.create_calls[4]["messages"]
                                if isinstance(m, FunctionExecutionResultMessage) for result in m.content))
        finally:
            await client.close()

    async def test_cohere_422_recovers_with_model_selected_json_actions(self):
        steps = [
            ("assign", {"role": "query", "task": "Look up Ontario pain rates."}),
            ("lookup_rates", {"metric": "pain", "place": "Ontario", "kind": "trend"}),
            ("post", {"message": "E1 contains the provincial series."}),
            ("assign", {"role": "evaluation", "task": "Review the provincial observations."}),
            ("endorse", {"answer": "The latest Ontario rate was 4.5%.", "references": ["E1"]}),
            ("assign", {"role": "interaction", "task": "Chart and publish."}),
            ("draw_graph", {"reference": "E1", "chart_type": "line"}),
            ("publish", {}),
        ]
        client = model_replay([json.dumps({"tool": tool, "arguments": arguments}) for tool, arguments in steps])
        requests = []
        replay = client.create

        async def reject_native_tools(messages, *, tools=(), **kwargs):
            requests.append(list(tools))
            if tools:
                response = SimpleNamespace(request=None, headers={}, status_code=422)
                raise UnprocessableEntityError("Invalid tool request", response=response, body=None)
            return await replay(messages, **kwargs)

        client.create = reject_native_tools
        try:
            board = await self.ask("Chart the Ontario pain trend.", self.scoped_export(), client=client)
            answer = board.latest(Answer)
            self.assertEqual(answer.status, "accepted")
            self.assertEqual(answer.graph.selection, "model")
            self.assertIn("Ontario (Province/territory)", answer.text)
            self.assertTrue({"assign", "reply", "lookup_rates", "finish"} <= {tool.name for tool in requests[0]})
            self.assertTrue(all(not tools for tools in requests[1:]))
            self.assertTrue(any(post.tool == "model_text_actions" for post in board.posts))
            # Every JSON-mode turn retains its role and schemas at system priority.
            roles = [COORDINATOR, ROLES["query"], ROLES["query"], COORDINATOR,
                     ROLES["evaluation"], COORDINATOR, ROLES["interaction"], ROLES["interaction"]]
            for request, role, (tool, _) in zip(client.create_calls, roles, steps, strict=True):
                system, history = request["messages"]
                self.assertIsInstance(system, SystemMessage)
                self.assertIn(role, system.content)
                self.assertIn(f'"name": "{tool}"', system.content)
                self.assertNotIn("Chart the Ontario pain trend.", system.content)
                self.assertIsInstance(history, UserMessage)
                self.assertIn("Chart the Ontario pain trend.", history.content)
            self.assertIn("Chart options: line, scatter", client.create_calls[-2]["messages"][1].content)
            self.assertNotIn("Chart options", answer.text)
        finally:
            await client.close()

    async def test_model_can_publish_a_family_definition_without_requesting_a_home(self):
        question = "How can I explain our home's experiencing pain indicator to my mother?"
        wording = "The rate describes pain in a group. Your own assessment tells us about your pain."
        client = model_replay([
            model_action("assign", role="query", task="Find what the pain indicator measures."),
            model_action("lookup_definitions", metrics=["experiencing pain in long-term care"]),
            model_action("post", message="E1 has the definition the family needs."),
            model_action("assign", role="evaluation", task="Review a family-facing explanation."),
            model_action("endorse", answer=wording, references=["E1"]),
            model_action("assign", role="interaction", task="Deliver the explanation."),
            model_action("publish"),
        ])
        self.addAsyncCleanup(client.close)
        board = await self.ask(question, self.scoped_export(), client=client)
        answer = board.latest(Answer)
        self.assertEqual((answer.status, answer.graph, board.query_count), ("accepted", None, 1))
        self.assertTrue(answer.text.startswith(wording))
        self.assertIn("https://www.cihi.ca/en/indicators/experiencing-pain", answer.text)
        for index, role in [(0, COORDINATOR), (1, ROLES["query"]), (4, ROLES["evaluation"]), (6, ROLES["interaction"])]:
            instruction, task = client.create_calls[index]["messages"][:2]
            self.assertIsInstance(instruction, SystemMessage)
            self.assertIn(role, instruction.content)
            self.assertIn(question, task.content)

    @unittest.skipUnless(os.getenv("RUN_LIVE_INITIAL_DESIGN_TESTS") == "1", "opt-in live prompt acceptance")
    async def test_live_council_and_family_prompts(self):
        """Score the model's own conclusions and artifacts against known, deliberately different local rates."""
        from dashboard_server import build_client

        provider = os.getenv("INITIAL_DESIGN_TEST_PROVIDER", DEFAULT_PROVIDER)
        key = api_key(provider)
        self.assertTrue(key, f"Set {provider.upper()}_API_KEY to run the live prompt evaluation.")
        client = build_client(key, provider)
        self.addAsyncCleanup(client.close)
        table = self.scoped_export()
        cases = [
            ("Chart how pain in Ontario long-term care changed over time for council. "
             "What was the low point and where did it finish?", "line", ("4%", "4.5%")),
            ("At Trilogy in Ontario, compare improved and worsened physical functioning in fiscal 2024. "
             "Give both percentages, text only.", None, ("23%", "34%")),
            ("Can our home's Experiencing Pain indicator tell me whether my mother is in pain? "
             "Explain it to my family in plain language.", None, ()),
        ]
        for question, expected_chart, rates in cases:
            with self.subTest(question=question):
                board = await self.ask(question, table, client=client, provider=provider)
                answer = board.latest(Answer)
                self.assertEqual(answer.status, "accepted", answer.text)
                self.assertIn(board.posts[-2].tool, {"finish", "publish"}, "An offline fallback is not a live success.")
                conclusion, separator, support = answer.text.partition("\n\nSupporting evidence\n")
                self.assertTrue(separator and support)
                if rates:
                    for rate in rates:
                        digits = re.escape(rate[:-1])
                        self.assertRegex(conclusion, rf"(?<![\d.]){digits}(?:\.0+)?\s*(?:%|percent\b|per cent\b)")
                    self.assertIn("cihi.csv", support)
                else:
                    self.assertIn("https://www.cihi.ca/en/indicators/experiencing-pain", support)
                    self.assertRegex(conclusion.lower(), r"cannot|can.t|doesn.t|does not|can only|can.t tell|won.t|unable")
                    self.assertNotIn("%", conclusion)
                if expected_chart:
                    self.assertEqual(answer.graph.chart_type, expected_chart)
                    with Image.open(answer.graph.filename) as graph:
                        self.assertIn("Ontario", graph.info["Description"])
                else:
                    self.assertIsNone(answer.graph)

    async def test_proportion_grid_represents_fractional_percent_and_bounds(self):
        from matplotlib.figure import Figure
        from matplotlib.patches import Circle, Wedge

        for rate in (Decimal("16.5"), Decimal("0"), Decimal("100")):
            self.table.series["falls rate"][2022] = rate
            board = await self.ask("What was the falls rate in 2022?", self.table)
            query, evidence = board.latest(Query), board.latest(Evidence)
            graph = board.latest(Answer).graph
            self.assertEqual(graph.chart_type, "dot_grid")
            with Image.open(graph.filename) as image:
                self.assertEqual(image.format, "PNG")
                image.verify()
            ax = Figure().subplots()
            _plot(ax, query, evidence, graph.chart_type)
            circles = [p for p in ax.patches if isinstance(p, Circle)]
            self.assertEqual(len(circles), 100)
            filled = [p for p in circles if p.get_facecolor()[:3] != (1, 1, 1)]
            self.assertEqual([p.center for p in filled], [(i % 10, 9 - i // 10) for i in range(int(rate))])
            angles = [p.theta2 - p.theta1 for p in ax.patches if isinstance(p, Wedge)]
            self.assertEqual(angles, [180.0] if rate == Decimal("16.5") else [])

    async def test_association_joins_by_year_and_rejects_a_missing_pair(self):
        from matplotlib.figure import Figure

        # The two dictionaries deliberately have different insertion orders.
        self.table.series["antipsychotic use rate"] = {2024: Decimal(7), 2022: Decimal(4), 2023: Decimal(5)}
        question = "Show the relationship between the falls rate and antipsychotic use rate"
        board = await self.ask(question, self.table)
        query, evidence = board.latest(Query), board.latest(Evidence)
        graph = board.latest(Answer).graph
        self.assertEqual((query.start, query.end, graph.chart_type), (2022, 2024, "scatter"))
        ax = Figure().subplots()
        _plot(ax, query, evidence, graph.chart_type)
        self.assertEqual(ax.collections[0].get_offsets().tolist(), [[16.5, 4.0], [17.0, 5.0], [15.0, 7.0]])
        self.assertIn("3 paired annual rates", board.latest(Answer).text)
        del self.table.series["antipsychotic use rate"][2023]
        missing = await self.ask(question, self.table)
        self.assertIsNone(missing.latest(Answer).graph)
        self.assertEqual(missing.latest(Answer).status, "insufficient")
        self.assertEqual(len(list(self.graph_dir.glob("*.png"))), 1)

    async def test_model_chooses_data_and_chart_and_recovers_from_bad_tool_calls(self):
        client = model_replay([
            model_action("assign", role="unknown", task="Inspect the data."),
            model_action("assign", role="query", task="Check the endpoints."),
            model_action("lookup_rates", metric="unavailable", place=""),
            model_action("lookup_rates", metric="falls rate", place="", kind="net change", start=2021, end=2024),
            model_action("post", message="E1 covers both endpoints."),
            model_action("assign", role="evaluation", task="Decide whether the change is supported."),
            model_action("endorse", answer="The falls rate decreased by 3.0 percentage points.", references=["E1"]),
            model_action("assign", role="interaction", task="Show the council the two endpoints."),
            model_action("publish"),
            model_action("draw_graph", reference="E1", chart_type="dot_grid"),
            model_action("draw_graph", reference="E1", chart_type="scatter"),
            model_action("publish"),
        ])
        try:
            board = await self.ask("Make a chart comparing the endpoints of the falls series.", self.table, client=client)
            graph = board.latest(Answer).graph
            self.assertEqual((graph.chart_type, graph.selection), ("scatter", "model"))
            self.assertTrue(Path(graph.filename).is_file())
            self.assertEqual(board.latest(Evidence).points[-1].rate, Decimal("15.0"))
            self.assertEqual(board.posts[-2].tool, "publish")
        finally:
            await client.close()

    async def test_model_revisits_the_source_when_national_evidence_cannot_answer_for_ontario(self):
        client = model_replay([
            model_action("assign", role="query", task="Find the latest rate."),
            model_action("lookup_rates", metric="pain", place="Canada", kind="proportion"),
            model_action("post", message="E1 is national."),
            model_action("assign", role="evaluation", task="Check whether E1 answers the question."),
            model_action("endorse", answer="The rate was 16%.", references=["E1"]),
            model_action("post", message="Please retrieve Ontario's provincial figure."),
            model_action("assign", role="query", task="Find the provincial figure."),
            model_action("lookup_rates", metric="pain", place="Ontario", kind="proportion"),
            model_action("post", message="E2 covers Ontario."),
            model_action("assign", role="evaluation", task="Check the provincial evidence."),
            model_action("endorse", answer="Ontario's latest rate was 4.5%.", references=["E2"]),
            model_action("assign", role="interaction", task="Publish the verified result."),
            model_action("publish"),
        ])
        try:
            board = await self.ask("What is Ontario's latest pain rate? Text only.", self.scoped_export(), client=client)
            answer = board.latest(Answer)
            self.assertEqual((answer.status, board.query_count), ("accepted", 2))
            self.assertIn("Ontario (Province/territory)", answer.text)
            self.assertNotIn("16%", answer.text)
            self.assertIsNone(answer.graph)
        finally:
            await client.close()

    async def test_premature_model_clarification_recovers_a_supported_answer(self):
        client = model_replay([model_action("assign", role="interaction", task="Check the question."),
                               model_action("clarify", question="Which dates?")])
        try:
            board = await self.ask("Chart how pain changed in Ontario over time.", self.scoped_export(), client=client)
            self.assertEqual(board.latest(Answer).status, "accepted")
            self.assertEqual(board.latest(Answer).graph.selection, "local")
            self.assertTrue(Path(board.latest(Answer).graph.filename).exists())
        finally:
            await client.close()

    async def test_rate_limited_dashboard_answers_from_local_evidence(self):
        import dashboard_server

        table = self.scoped_export()
        facility = "At AgeCare — Trilogy in Ontario, how did improved and worsened physical functioning change in the most recent year?"
        for question, expected in [(facility, "accepted"), ("What was our home's pain rate?", "clarify")]:
            with self.subTest(question=question):
                client = model_replay([])
                limit = RateLimitError("rate limited", response=SimpleNamespace(request=None, headers={}, status_code=429), body=None)
                client.create = AsyncMock(side_effect=[
                    CreateResult(finish_reason="stop", usage=RequestUsage(0, 0), cached=False,
                                 content='{"tool":"assign","arguments":{"role":"query","task":"Look for evidence."}}'),
                    CreateResult(finish_reason="stop", usage=RequestUsage(0, 0), cached=False,
                                 content='{"tool":"lookup_rates","arguments":{"metric":"pain","place":"Canada","kind":"proportion"}}'),
                    limit,
                ])
                with patch.object(dashboard_server, "build_client", return_value=client), patch.object(
                    dashboard_server, "DEFAULT_GRAPH_DIR", self.graph_dir
                ):
                    result = await dashboard_server.ask(question, table, "test", provider="cohere")
                self.assertEqual(result["status"], expected)
                self.assertNotRegex(json.dumps(result), r"Cohere|HTTP 429|RateLimitError")
                if expected == "accepted":
                    self.assertEqual(result["evidence"]["rows"][-1]["values"], ["23", "34"])
                    self.assertIn("Trilogy", result["summary"])
                    self.assertTrue((self.graph_dir / result["graph"]).is_file())
                else:
                    self.assertIn("home", result["summary"])

    async def test_gemini_key_error_and_missing_endpoint_have_separate_diagnostics(self):
        import dashboard_server

        client = model_replay([])
        client.create = AsyncMock(side_effect=BadRequestError(
            "Invalid request", response=SimpleNamespace(request=None, headers={}, status_code=400),
            body=[{"error": {"status": "INVALID_ARGUMENT", "message": "raw-provider-message",
                             "details": [{"reason": "API_KEY_INVALID"}]}}]))
        with patch.object(dashboard_server, "build_client", return_value=client), patch.object(sys, "stderr") as stderr:
            result = await dashboard_server.ask("Show the falls rate trend from 2020 to 2024.", self.table, "key")
        self.assertEqual(result["mode"], "local_recovery")
        self.assertIn("2020", result["summary"])
        self.assertNotIn("Gemini", result["answer"])
        diagnostic = "".join(str(call.args[0]) for call in stderr.write.call_args_list)
        self.assertIn("Gemini rejected the API", diagnostic)
        self.assertNotIn("raw-provider-message", diagnostic)

    async def test_provider_check_uses_a_fixed_prompt_and_closes_the_client(self):
        client = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(content="OK")), close=AsyncMock())
        with patch("initial_design.providers.build_client", return_value=client) as build:
            await check_provider("test-key", "gemini")
        build.assert_called_once_with("test-key", "gemini")
        client.create.assert_awaited_once()
        self.assertEqual([message.content for message in client.create.await_args.args[0]],
                         ["Reply with OK.", "Connection check."])
        client.close.assert_awaited_once()

    async def test_dashboard_traces_public_posts_while_the_model_is_waiting(self):
        import dashboard_server

        waiting = asyncio.Event()
        release = asyncio.Event()
        posts = []

        def observe(post):
            posts.append(post)
            if post.tool == "model_wait":
                waiting.set()

        async def respond(*args, **kwargs):
            await release.wait()
            return CreateResult(finish_reason="stop", usage=RequestUsage(0, 0), cached=False,
                                content='{"tool":"reply","arguments":{"message":"Hello."}}')

        client = model_replay([])
        client.create = AsyncMock(side_effect=respond)
        with patch.object(dashboard_server, "build_client", return_value=client), patch(
                "initial_design.deliberation.MODEL_WAIT_REPORT_SECONDS", 0):
            task = asyncio.create_task(dashboard_server.ask("Hi", self.table, "key", provider="cohere", trace=observe))
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                self.assertFalse(task.done())
                self.assertEqual(posts[0].author, "user")
                self.assertTrue(any(post.author == "coordinator" and post.tool == "model_request" for post in posts))
            finally:
                release.set()
            result = await task
        self.assertEqual(result["mode"], "model")
        self.assertTrue(any(post.tool == "model_response" for post in posts))
        self.assertEqual(posts[-1].content, Answer("accepted", "Hello."))

    async def test_cancelling_a_query_releases_an_inflight_contributor(self):
        import dashboard_server

        started = asyncio.Event()
        closed = asyncio.Event()
        cancellation = CancellationToken()
        transport = asyncio.get_running_loop().create_future()
        client = model_replay([])

        async def wait_for_provider(*args, cancellation_token, **kwargs):
            cancellation_token.link_future(transport)
            started.set()
            await transport

        assignment = CreateResult(finish_reason="stop", usage=RequestUsage(0, 0), cached=False,
                                  content='{"tool":"assign","arguments":{"role":"query","task":"Look up the rates."}}')
        client.create = AsyncMock(return_value=assignment)

        async def respond(*args, **kwargs):
            if client.create.await_count == 1:
                return assignment
            await wait_for_provider(*args, **kwargs)

        client.create.side_effect = respond

        async def close():
            closed.set()

        client.close = close
        with patch.object(dashboard_server, "build_client", return_value=client):
            task = asyncio.create_task(dashboard_server.ask(self.question, self.table, "key", provider="cohere",
                                                            cancellation_token=cancellation))
            try:
                await asyncio.wait_for(started.wait(), 2)
            finally:
                cancellation.cancel()
                task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(transport.cancelled())
        self.assertTrue(closed.is_set())

    def test_gemini_diagnostic_reports_only_structured_request_fields(self):
        error = {"error": [{"error": {
            "status": "INVALID_ARGUMENT",
            "message": "Raw request text",
            "details": [{"fieldViolations": [
                {"field": "messages[0].role", "description": "Raw provider details"},
                {"field": "not a request field"},
            ]}],
        }}]}
        self.assertEqual(gemini_bad_request_reason(error), "Gemini rejected these request fields: messages[0].role.")

    def test_launcher_prints_and_saves_the_same_answer_and_resolvable_graph(self):
        source_dir = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "initial_design"
            folder.mkdir()
            shutil.copy2(source_dir / "run.sh", folder)
            for module in source_dir.glob("*.py"):
                shutil.copy2(module, folder)
            (folder / ".venv").symlink_to(sys.prefix, target_is_directory=True)
            row = {**NATIONAL_LTC_FILTERS, "Indicator": FALLS, "Time frame": "", "Metric value": ""}
            data_dir = Path(root) / "data"
            data_dir.mkdir()
            with (data_dir / "cihi.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=row)
                writer.writeheader()
                for year, rate in enumerate(["15.0", "16.5", "15.3", "16.0"], 2021):
                    writer.writerow({**row, "Time frame": f"{year}–{year + 1}", "Metric value": rate})
            (folder / "query.in").write_text(self.question)
            command = ["./run.sh", "--data", "../data/cihi.csv"]
            result = subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout, (folder / "query.out").read_text())
            references = [s.removeprefix("Graph: ") for s in result.stdout.splitlines() if s.startswith("Graph: ")]
            self.assertEqual(len(references), 1)
            self.assertEqual(Path(references[0]).parent, Path("graphs"))
            self.assertTrue((folder / references[0]).is_file())
            # query.in is a file and therefore cannot be used as a graph directory.
            failed = subprocess.run([*command, "--graph-dir", "query.in"], cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((folder / "query.out").read_text(), result.stdout)

    def test_evaluation_rejects_unsupported_claims(self):
        query = Query("falls rate", 2021, 2024, "trend")
        evidence = self.table.lookup(query, annual=True)
        for altered in [replace(evidence, change=0), replace(evidence, annual_pattern="fell every year")]:
            self.assertEqual(evaluate(query, altered, can_retry=False).verdict, "insufficient")


if __name__ == "__main__":
    unittest.main()
