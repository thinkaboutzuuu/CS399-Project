"""Regression checks for multi-year peer analysis and manager-facing delivery."""
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import dashboard_server
from .cihi import Place, Places
from .family import IMPROVED_FUNCTION
from .peer_analysis import analyze_peers, holm, reporting_years, tail_probability
from .test_system import model_replay

YEARS = tuple(range(2020, 2025))
METRICS = ("falls rate", IMPROVED_FUNCTION.casefold())


def example_table(metrics=METRICS):
    homes = [Place(f"Site {i}", "Facility", "Ontario") for i in range(10)]
    locations = {home: {m: {y: Decimal(i) for y in YEARS} for m in metrics} for i, home in enumerate(homes)}
    return SimpleNamespace(locations=locations, filename="sample.xlsx", places=Places(locations),
                           titles={m: m.title() for m in metrics}, series={}, columns=["Indicator"],
                           workbook_rows=[], coverage=lambda place: {})


class PeerTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_tail_and_holm(self):
        self.assertAlmostEqual(tail_probability([.1, .2, .3], 2), .098)
        self.assertAlmostEqual(tail_probability([.1] * 5, 5), .00001)
        self.assertAlmostEqual(tail_probability([0, 1, .3], 0), 1.)
        result = holm(dict(a=.012, b=.01, c=.9, d=.9))
        self.assertEqual(result, dict(b=.04, a=.04, c=1., d=1.))

    def test_opposite_directions_and_complete_reporting(self):
        table = example_table()
        for direction in ("worse", "better"):
            result = analyze_peers(table, METRICS, YEARS, direction=direction)
            self.assertEqual(len(result.rows), 100)
            self.assertEqual(result.conclusion["value"], "0 / 10")
            flags = {p.metric: p.name for p in result.profiles if p.flagged}
            expected = ["Site 9", "Site 0"]
            self.assertEqual(flags, dict(zip(METRICS, expected if direction == "worse" else reversed(expected))))
            for p in result.profiles:
                if p.flagged:
                    self.assertAlmostEqual(p.adjusted, .0002)

    def test_ties_and_missing_years(self):
        table = example_table()
        homes = list(table.locations)
        table.locations[homes[8]][METRICS[0]][2020] = Decimal(9)
        del table.locations[homes[1]][METRICS[0]][2021]
        result = analyze_peers(table, METRICS, YEARS)
        self.assertEqual(len(result.complete), 9)
        last = next(p for p in result.profiles if p.name == "Site 9" and p.metric == METRICS[0])
        self.assertEqual(last.annual[2020]["Tail share"], .2)
        self.assertEqual(last.eligible, 4)
        self.assertAlmostEqual(last.p, .2 * .1 ** 3)
        self.assertNotIn("Extreme", last.annual[2021])
        self.assertEqual(last.annual[2021]["Peers"], "8")

    def test_windows_and_province_targeting(self):
        table = example_table()
        self.assertEqual(reporting_years(table, METRICS, "latest year"), (2024,))
        self.assertEqual(reporting_years(table, METRICS, "in 2021–2022"), (2021,))
        self.assertEqual(reporting_years(table, METRICS, "last three years"), YEARS[-3:])
        self.assertEqual(reporting_years(table, METRICS, "from 2020 to 2023"), YEARS[:-1])
        self.assertEqual(reporting_years(table, METRICS, "in 2020 and 2023 only"), (2020, 2023))
        with self.assertRaises(ValueError):
            reporting_years(table, METRICS, "in 2027")
        table.locations[Place("Elsewhere", "Facility", "Yukon")] = table.locations[next(iter(table.locations))]
        result = analyze_peers(table, METRICS, YEARS, "all", provinces=["Ontario"])
        self.assertEqual(len(result.complete), 10)
        self.assertEqual(result.rows[0]["Peers"], "10")

    async def test_live_and_offline_agree_when_model_guesses_year_and_drops_measure(self):
        metrics = ("experiencing pain in long-term care", "experiencing worsened pain in long-term care")
        table = example_table(metrics)
        question = "Which LTC homes have significantly worse pain outcomes than their peers?"
        draft = {"answer": "Site 0 caused pain.", "references": ["E1"]}
        steps = [("lookup_peer_comparison", {"metrics": [metrics[0]], "year": 2024}),
                 ("finish", draft), ("endorse", draft)]
        client = model_replay([json.dumps({"tool": tool, "arguments": args}) for tool, args in steps])
        with tempfile.TemporaryDirectory() as directory:
            async def ask(q, key=""):
                return await dashboard_server.ask(q, table, key, provider="cohere", graph_dir=Path(directory))
            with patch.object(dashboard_server, "build_client", return_value=client):
                live = await ask(question, "test")
            local = await ask(question)
            self.assertEqual(live["summary"], local["summary"])
            self.assertEqual(live["status"], "accepted")
            self.assertIn("2020–2021 through 2024–2025", live["summary"])
            self.assertIn("Experiencing worsened pain", live["summary"])
            self.assertNotIn("caused pain", live["summary"])
            self.assertIn("Site 9", live["summary"])
            self.assertIn("Holm", live["summary"])
            self.assertTrue((Path(directory) / live["graph"]).is_file())
            html = (Path(directory) / live["report"]).read_text()
            self.assertIn("data:image/png;base64,", html)
            self.assertIn("Site 3", html)
            self.assertNotIn("@@", html)
            short = await ask("Which homes had worse worsened pain than peers in 2022–2023? Text only.")
            self.assertIsNone(short["graph"])
            self.assertNotIn("2020–2021", short["summary"])
            self.assertIn("2022–2023", short["summary"])
            self.assertNotIn("Experiencing pain —", short["summary"])

    async def test_dates_outside_population_reporting_years(self):
        table = example_table()
        with tempfile.TemporaryDirectory() as directory:
            async def ask(window):
                return await dashboard_server.ask(f"Which homes had worse falls than peers {window}? Text only.",
                                                  table, "", graph_dir=Path(directory))
            empty = await ask("between 2014 and 2017")
            self.assertEqual(empty["route"], "coverage")
            self.assertIn("2020–2021 through 2024–2025", empty["summary"])
            self.assertNotIn("report", empty)
            partial = await ask("from 2019 to 2022")
            self.assertEqual(partial["status"], "partial")
            self.assertIn("No peer comparisons were available in 2019–2020", partial["summary"])
            self.assertIn("only 2020–2021 through 2022–2023", partial["summary"])
            self.assertIn("2019–2020", (Path(directory) / partial["report"]).read_text())
