"""Manager questions supplied for LTC evaluation. Keep these out of production prompts."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import dashboard_server
from .cihi import LTC_DATASETS
from .providers import api_key
from .trends import RateTable

QUESTIONS = {
    "pain": "What is the percentage of residents experiencing worsening pain at Baycrest?",
    "falls": "Is Baycrest's fall rate higher than the Ontario average?",
    "comparison": "Compare Baycrest and York Care Centre across all available quality indicators.",
    "improvement": "Which five LTC homes in Ontario have improved the most over the past five years?",
    "association": "Is there a statistically significant relationship between antipsychotic use and falls across Ontario LTC homes?",
    "benchmark": "Is Baycrest consistently outperforming the provincial benchmark, or is its performance dependent on the quality indicator selected?",
    "priorities": "Identify underperforming quality indicators at Baycrest and recommend areas for further investigation.",
}

LIVE = os.getenv("RUN_LIVE_INITIAL_DESIGN_TESTS") == "1"
PROVIDER = os.getenv("INITIAL_DESIGN_TEST_PROVIDER", "cohere")


def offline_gap(test):
    """Track current offline limitations. A new success prompts removal of this marker."""
    return test if LIVE else unittest.expectedFailure(test)


class LiteratureCases:
    @classmethod
    def setUpClass(cls):
        cls.key = api_key(PROVIDER) if LIVE else ""
        if LIVE and not cls.key:
            raise RuntimeError(f"Live evaluation requires credentials for {PROVIDER}.")
        cls.table = RateTable(LTC_DATASETS[cls.variant])

    async def asyncSetUp(self):
        # Run outside expectedFailure so crashes and missing artifacts always fail the suite.
        case = self._testMethodName.removeprefix("test_")
        question = QUESTIONS[case]
        if LIVE:
            from datetime import datetime, timezone
            folder = Path("outputs/ltc-comparison") / self.variant / "literature" / PROVIDER
            folder.mkdir(parents=True, exist_ok=True)
        else:
            folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.result = await dashboard_server.ask(question, self.table, self.key, provider=PROVIDER, graph_dir=folder)
        if LIVE:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            record = {"question": question, "dataset": self.variant, "result": self.result}
            (folder / f"{stamp}-{case}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                                         encoding="utf-8")
            self.assertEqual(self.result["mode"], "model", self.result["summary"])
        if self.result["graph"]:
            self.assertTrue((folder / self.result["graph"]).is_file())
        self.summary = self.result["summary"].lower()
        self.assertTrue(self.summary.strip())
        self.text = self.summary + " " + (self.result["answer"] or "").lower()

    def check_answer(self):
        self.assertEqual(self.result["status"], "accepted", self.summary)
        self.assertTrue(self.result["evidence"] or self.result["evidenceText"], self.summary)

    def test_pain(self):
        self.check_answer()
        self.assertIn("baycrest", self.text)
        self.assertRegex(self.text, "worsen.*pain")
        home = next(h for h in self.table.locations if h.name == "Baycrest (Ont.)")
        history = self.table.locations[home]["experiencing worsened pain in long-term care"]
        rows = (self.result["evidence"] or {}).get("rows", [])
        for year, rate in history.items():
            self.assertTrue(any(str(year) in row["period"] and str(rate) in row["values"] for row in rows)
                            or any(str(year) in line and str(rate) in line for line in self.text.splitlines()),
                            f"Missing Baycrest rate for {year}")

    @offline_gap
    def test_falls(self):
        self.check_answer()
        self.assertIn("baycrest", self.text)
        self.assertRegex(self.summary, "ontario|provinc")
        self.assertRegex(self.summary, "average|mean")
        self.assertRegex(self.summary, "higher|lower|above|below|equal|same as")

    def test_comparison(self):
        self.check_answer()
        self.assertIn("baycrest", self.text)
        self.assertIn("york care centre", self.text)
        evidence = self.result["evidence"] or {}
        for title in self.table.titles.values():
            rows = [row for row in evidence.get("rows", []) if title.lower() in row["period"].lower()]
            self.assertTrue(any(len(row["values"]) >= 2 for row in rows) or
                            (not rows and title.lower() in self.text), title)

    @offline_gap
    def test_improvement(self):
        self.check_answer()
        sites = {h.name.removesuffix(" (Ont.)").lower() for h in self.table.locations
                 if h.level == "Facility" and h.province == "Ontario"}
        self.assertGreaterEqual(sum(name in self.text for name in sites), 5)
        self.assertRegex(self.text, "slope|trend|annual|change|percentage point")
        self.assertIn("2020", self.text)
        self.assertIn("2024", self.text)

    def test_association(self):
        self.check_answer()
        self.assertIn("antipsychotic", self.text)
        self.assertIn("fall", self.text)
        self.assertRegex(self.summary, "correlat|regression|association|relationship")
        # Independent annual counts and correlations from R cor.test on the two workbook releases.
        if not LIVE:
            for year, n, r in [(2020, 576, 0.178), (2021, 576, 0.207), (2022, 576, 0.180),
                               (2023, 588, 0.161), (2024, 587, 0.174)]:
                self.assertIn(f"{year}–{year + 1} ({n} homes) — r = {r:.3f}", self.summary)
            self.assertIn("significant positive association", self.summary)
            self.assertIn("holm", self.summary)
        self.assertRegex(self.text, r"\bp\s*[- ]?(?:value)?\s*(?:[=<>≤≥:]|of|is)?\s*\.?\d|confidence interval|95% ci")

    @offline_gap
    def test_benchmark(self):
        self.check_answer()
        self.assertIn("baycrest", self.text)
        self.assertRegex(self.text, "ontario|provinc")
        self.assertRegex(self.summary, "better|outperform|favorable|favourable|above")
        self.assertRegex(self.summary, "worse|underperform|less favou?rable|below|mixed|varies|depends")

    @offline_gap
    def test_priorities(self):
        self.check_answer()
        self.assertIn("baycrest", self.text)
        self.assertRegex(self.summary, "antipsychotic|physical function|mobility")
        self.assertRegex(self.summary, "investigat|review|audit|examine|assess|explore|check")


class WithHL(LiteratureCases, unittest.IsolatedAsyncioTestCase):
    variant = "with-hl"


class WithoutHL(LiteratureCases, unittest.IsolatedAsyncioTestCase):
    variant = "without-hl"
