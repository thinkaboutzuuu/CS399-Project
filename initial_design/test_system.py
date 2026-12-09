import csv
import json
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

from autogen_core import FunctionCall
from autogen_core.models import CreateResult, FunctionExecutionResultMessage, RequestUsage
from autogen_ext.models.replay import ReplayChatCompletionClient
from openai import UnprocessableEntityError
from PIL import Image

from .agents import Answer, Evidence, Feedback, run
from .charts import _plot
from .cihi import FALLS, NATIONAL_LTC_FILTERS, SAMPLE_PATH
from .family import Definition, ExplanationRequest, IMPROVED_FUNCTION, WORSENED_FUNCTION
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
        base = {**NATIONAL_LTC_FILTERS, "Province/territory": "", "Indicator": "", "Time frame": "", "Metric value": ""}
        pain = "Experiencing Pain in Long-Term Care"
        worse_pain = "Experiencing Worsened Pain in Long-Term Care"
        places = [("Canada", "National", "-", pain, ["10", "12", "16"]),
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
                                     "Time frame": f"{year}–{year + 1}", "Metric value": value})
        return RateTable(path)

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
            self.assertEqual([tool.name for tool in requests[0]], ["assign"])
            self.assertTrue(all(not tools for tools in requests[1:]))
            self.assertTrue(any(post.tool == "model_text_actions" for post in board.posts))
        finally:
            await client.close()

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
            result = subprocess.run(["./run.sh"], cwd=folder, check=True, capture_output=True, text=True)
            self.assertEqual(result.stdout, (folder / "query.out").read_text())
            references = [s.removeprefix("Graph: ") for s in result.stdout.splitlines() if s.startswith("Graph: ")]
            self.assertEqual(len(references), 1)
            self.assertEqual(Path(references[0]).parent, Path("graphs"))
            self.assertTrue((folder / references[0]).is_file())
            # query.in is a file and therefore cannot be used as a graph directory.
            failed = subprocess.run(["./run.sh", "--graph-dir", "query.in"], cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((folder / "query.out").read_text(), result.stdout)

    def test_evaluation_rejects_unsupported_claims(self):
        query = Query("falls rate", 2021, 2024, "trend")
        evidence = self.table.lookup(query, annual=True)
        for altered in [replace(evidence, change=0), replace(evidence, annual_pattern="fell every year")]:
            self.assertEqual(evaluate(query, altered, can_retry=False).verdict, "insufficient")


if __name__ == "__main__":
    unittest.main()
