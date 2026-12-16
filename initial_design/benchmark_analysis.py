"""Run a repeatable full-cohort check locally, optionally timing a real dashboard request."""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .deliberation import Workspace
from .providers import api_key
from .trends import RateTable

QUESTION = "Which LTC homes have the best pain management outcomes?"
DATA = Path(__file__).resolve().parents[1] / "data"


async def benchmark(variant, provider):
    table = RateTable(DATA / f"cihi_ltc_{variant}.xlsx")
    metrics = [m for m in table.titles if "pain" in m]
    if len(metrics) != 2:
        raise ValueError(f"Expected two pain measures, found {metrics}.")
    with TemporaryDirectory() as folder:
        work = Workspace(QUESTION, table, Path(folder), 6, (), None, None)
        start = perf_counter()
        try:
            work.analyze_rates(metrics=metrics, order="favorable", year=2024)
            elapsed = perf_counter() - start
            ranking = work.findings["E1"]
            # Independent window calculation. Rank each full cohort before intersecting.
            work.run_sql("""WITH ranked AS (
                SELECT place, metric, rank() OVER (PARTITION BY metric ORDER BY rate) AS position
                FROM rates WHERE year=2024 AND metric LIKE '%pain%'
            ) SELECT place FROM ranked WHERE position=1 GROUP BY place
              HAVING count(DISTINCT metric)=2 ORDER BY place""")
            expected = [row["place"] for row in work.findings["E2"].rows]
            if not expected or expected != ranking.data["overlap"]["first_on_every_measure"]:
                raise AssertionError("Independent SQL calculation and grouped ranking disagree.")
        finally:
            work.database.close()
        result = {"dataset": variant, "ranking_seconds_after_load": round(elapsed, 4),
                  "overlap": ranking.data["overlap"], "coverage": ranking.data["coverage"]}
        if provider:
            import dashboard_server

            key = api_key(provider)
            if not key:
                raise ValueError(f"Missing credentials for {provider}.")
            events = []
            start = perf_counter()
            answer = await dashboard_server.ask(QUESTION, table, key, provider=provider,
                                                graph_dir=Path(folder), trace=events.append)
            summary = answer["summary"]
            result["live"] = {
                "provider": provider, "seconds": round(perf_counter() - start, 2),
                "requests": sum(p.tool == "model_request" for p in events),
                "mode": answer["mode"], "status": answer["status"], "summary": summary,
                "names_missing_from_summary": [n for n in expected if n.split(" (")[0] not in summary],
            }
        print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=["cohere", "gemini"], help="Send one model-assisted query per dataset.")
    parser.add_argument("--dataset", choices=["with-hl", "without-hl", "both"], default="both")
    args = parser.parse_args()
    variants = ("without_hl", "with_hl") if args.dataset == "both" else [args.dataset.replace("-", "_")]
    for variant in variants:
        asyncio.run(benchmark(variant, args.live))
