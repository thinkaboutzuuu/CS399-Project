"""Replay the Ontario dashboard request with real workbooks and an independent ranking check."""
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import dashboard_server
from .cihi import LTC_DATASETS
from .home_reports import DIRECTIONS
from .test_literature import QUESTIONS
from .test_system import model_replay
from .trends import RateTable

QUESTION = QUESTIONS["improvement"]
VALUE = "Mean annual improvement (percentage points)"
SQL = f"""
WITH scores AS (
 SELECT place, avg(annual_change) AS score FROM cohort_trends
 WHERE years_reported=5 GROUP BY place HAVING count(annual_change)=9
), ranked AS (
 SELECT place, score, count(*) OVER () AS eligible, rank() OVER(ORDER BY round(score,8) DESC) AS position FROM scores
) SELECT place, round(score,4) AS "{VALUE}", eligible, position,
         'Ontario homes with the largest average improvements, 2020–21 to 2024–25' AS Indicator
  FROM ranked WHERE position<=5 ORDER BY position,place
"""


def reference(table):
    # For five equally spaced years, sum((year - mean_year)**2) = 10.
    scores = []
    for home, data in table.locations.items():
        if home.level != "Facility" or home.province != "Ontario":
            continue
        try:
            total = sum((year - 2022) * float(data[m][year]) * (-1 if DIRECTIONS[m] == "Lower" else 1)
                        for m in table.titles for year in range(2020, 2025))
        except KeyError:
            continue
        scores.append((round(total / 90, 8), home.name))
    return sorted(scores, key=lambda item: (-item[0], item[1]))


async def main():
    for variant, path in LTC_DATASETS.items():
        table = RateTable(path)
        expected = reference(table)
        leaders = [(score, name) for score, name in expected if score >= expected[4][0]]
        print(variant, len(expected), leaders, flush=True)
        method = ("Mean annual change in percentage points across nine equally weighted indicators, "
                  "oriented so positive means improvement. Only complete histories from 2020–2021 "
                  "through 2024–2025 are included. This is an illustrative score.")
        draft = {"references": ["E1"], "answer": method + " " + ", ".join(name for _, name in leaders)}
        steps = [("set_intent", {"goal": QUESTION, "criteria": method}), ("run_sql", {"sql": SQL}),
                 ("post", {"message": "E1 contains the ranking. " + method}),
                 ("draw_graph", {"reference": "E1", "chart_type": "bars", "x_column": "place", "y_column": VALUE}),
                 ("finish", draft), ("endorse", draft)]
        client = model_replay([json.dumps({"tool": t, "arguments": a}) for t, a in steps])
        out = Path("outputs/ltc-comparison") / variant / "graphs"
        out.mkdir(parents=True, exist_ok=True)
        with patch.object(dashboard_server, "build_client", return_value=client):
            result = await dashboard_server.ask(QUESTION, table, "test", provider="cohere", graph_dir=out,
                                                trace=lambda p: print(str(p)[:180]))
        print(result["status"], result["route"], result["graph"], result["evidenceText"][:500])
        assert result["status"] == "accepted" and result["route"] == "analysis"
        assert (out / result["graph"]).exists()
        rows = result["evidenceText"].split("Calculation:")[0].strip().splitlines()[1:]
        assert [row.split(" | ")[0] for row in rows] == [name for _, name in leaders]
        for score, name in leaders:
            assert f"{name} | {round(score, 4)} | {len(expected)}" in result["evidenceText"]


if __name__ == "__main__":
    asyncio.run(main())
