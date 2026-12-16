"""Render one verified peer analysis for dashboard cards and a self-contained report."""
import base64
import hashlib
import json
import re
from collections import defaultdict
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import fill

from .charts import Graph, _draw_lock, _write_figure
from .home_reports import DIRECTIONS
from .peer_analysis import label
from .questions import fiscal, fiscal_window


def save_peer_chart(directory, analysis, digest):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    import numpy as np

    target = directory / f"peers-{digest}.png"
    if target.exists():
        return target
    # Plot annual distributions across all comparable facilities. Draw the same
    # highlighted facility in every panel, without interpolating across missing years.
    gaps = defaultdict(list)
    for p in analysis.profiles:
        for year, row in p.annual.items():
            gaps[p.metric, year].append(float(row["Gap"]))
    selected = analysis.complete[0][2] if analysis.complete else []
    title = selected[0].name if selected else "Distribution of gaps across reporting homes"
    subtitle = "Orange shows this home. " if selected else ""
    subtitle += "Blue spans the middle 80% of observed gaps across all homes."
    ink = "#143345"
    with _draw_lock:
        n = len(analysis.metrics)
        cols = 1 if n == 1 else 2
        rows = (n + cols - 1) // cols
        height = 2.05 + 3.25 * rows
        fig = Figure(figsize=(10.8, height), dpi=145, facecolor="white")
        FigureCanvasAgg(fig)
        fig.text(.055, 1-.29/height, fill(title, 70), fontsize=15, weight="bold", color=ink, va="top")
        fig.text(.055, 1-.99/height, subtitle, fontsize=11, color=ink)
        axes = fig.subplots(rows, cols, squeeze=False)
        for i, ax in enumerate(axes.flat):
            if i >= n:
                ax.set_visible(False)
                continue
            m = analysis.metrics[i]
            xs = list(range(len(analysis.years)))
            for x, year in enumerate(analysis.years):
                values = gaps[m, year]
                if values:
                    low, high = np.percentile(values, [10, 90])
                    ax.vlines(x, low, high, color="#9cd3e2", linewidth=16, zorder=1)
            ax.axhline(0, color="#345c6b", linewidth=1, linestyle="--")
            if selected:
                ys = [float(selected[i].annual[y]["Gap"]) for y in analysis.years]
                consecutive = analysis.years[-1] - analysis.years[0] + 1 == len(xs)
                ax.plot(xs, ys, color="#b94718", marker="o", linestyle="-" if consecutive else "none", lw=2.3, zorder=3)
                for x, y in zip(xs, ys):
                    ax.annotate(f"{y:+g}", (x, y), xytext=(0, 8), textcoords="offset points",
                                ha="center", size=9, color="#983e1d", weight="bold")
            ax.set_title(fill(label(m), 42), color=ink, size=12, weight="bold", loc="left", pad=10)
            ax.set_xticks(xs, [f"{y}/{str(y+1)[-2:]}" for y in analysis.years])
            ax.set_xlim(-.5, len(xs)-.5)
            ax.margins(y=.22)
            ax.tick_params(length=0, pad=6, labelsize=9, colors=ink)
            ax.spines[:].set_visible(False)
            ax.grid(axis="y", color="#e6edf0", linewidth=.8)
            ax.set_axisbelow(True)
        fig.subplots_adjust(left=.07, right=.97, wspace=.18, hspace=.6, top=1-1.6/height, bottom=.86/height)
        fig.text(.055, .29/height, f"Gap from peer median in percentage points   /   Positive means {analysis.direction}"
                 "   /   Zero marks the median", color=ink, size=10)
        _write_figure(fig, target, f"CIHI · {analysis.source} · {title} · {subtitle}")
    return target


def make_artifacts(directory, analysis, text_only=False):
    """Only store a small index with the answer. Keep the full interactive table on disk."""
    directory.mkdir(parents=True, exist_ok=True)
    names = [label(m) for m in analysis.metrics]
    sites = {(h.name, h.province): float(g) for g, h, _ in analysis.complete}
    records = []
    for p in sorted(analysis.profiles, key=lambda p: (not p.flagged, -sites.get((p.name, p.province), -101),
                                                      p.name, p.metric)):
        annual = []
        for y in analysis.years:
            row = p.annual.get(y)
            annual.append(None if not row else [
                float(row["Gap"]), row["Metric value"], row["Peer median"], row["Peers"],
                row.get("Extreme"), row.get("Tail share")])
        records.append([p.name, p.province, label(p.metric), p.extreme, p.eligible, p.adjusted, annual,
                        p.p, sites.get((p.name, p.province))])
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = Path(__file__).with_name("peer_report.html").read_text(encoding="utf-8")
    digest = hashlib.sha256((analysis.source + analysis.summary + payload + template + str(text_only)).encode()).hexdigest()[:18]
    graph = None
    image = ""
    if not text_only:
        path = save_peer_chart(directory, analysis, digest)
        graph = Graph("line" if len(analysis.years) > 1 else "scatter", str(path.resolve()), "local")
        image = '<img alt="Annual gaps against peer medians" src="data:image/png;base64,' + base64.b64encode(path.read_bytes()).decode() + '">'
    title = " · ".join(names) if len(names) <= 3 else f"{len(names)} long-term care measures"
    direction = analysis.direction
    context = "within each province or territory" if analysis.scope == "province" else "across the workbook"
    heading = fiscal_window(analysis.years)
    population = len(records) // len(names)
    values = {"title": escape(title), "dates": heading, "context": context, "direction": direction,
              "tail": "worst" if direction == "worse" else "best", "image": image,
              "summary": "".join(f"<p>{escape(line)}</p>" for line in analysis.summary.split("\n\n")),
              "limits": "".join(f"<p>{escape(line)}</p>" for line in analysis.limitations),
              "source": escape(analysis.source), "count": f"{population:,}",
              "measures": " · ".join(f"{escape(label(m))} ({DIRECTIONS[m].lower()} is better)" for m in analysis.metrics),
              "periods": "".join(f"<th>{fiscal(y)}</th>" for y in analysis.years), "records": payload}
    html = re.sub(r"@@(\w+)@@", lambda match: values[match[1]], template)
    report = directory / f"peers-{digest}.html"
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as tmp:
        tmp.write(html)
    Path(tmp.name).replace(report)
    return graph, {"report": report.name, "conclusion": analysis.conclusion, "limitations": analysis.limitations}
