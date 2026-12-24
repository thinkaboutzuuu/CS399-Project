"""Select and draw one graph of the observations approved on the blackboard."""
import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from itertools import cycle
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import fill
from threading import Lock
from typing import TYPE_CHECKING, Literal

from autogen_core import CancellationToken
from autogen_core.tools import FunctionTool

from .trends import Evidence, Query

if TYPE_CHECKING:
    from .home_reports import HomeReport


ChartType = Literal["line", "bars", "scatter", "dot_grid"]
DEFAULT_GRAPH_DIR = Path(__file__).resolve().parent / "graphs"
_draw_lock = Lock()
_blue = "#175d80"
_ink = "#172f3d"


def text_only(question: str) -> bool:
    return bool(re.search(r"\b(text only|no (?:chart|graph|plot)|without (?:a |any )?(?:chart|graph|plot))\b", question, re.I))


@dataclass(frozen=True)
class ChartRule:
    choices: tuple[ChartType, ...]  # first is the local recommendation
    guidance: str


# Research and scope of each recommendation are documented in system_design.md.
RULES = {
    "trend": ChartRule(("line", "scatter"), "Connect the ordered annual rates to show their path. "
                       "Choose unconnected marks if the question emphasizes individual observations."),
    "net change": ChartRule(("bars", "scatter"), "Compare the two endpoints separately. Zero-based bars "
                            "support magnitude comparisons. Use dots to emphasize a small difference."),
    "proportion": ChartRule(("dot_grid", "bars"), "Use a sequential 100-dot grid for a part of a whole. "
                            "A single bar on a 0–100% scale also supports a percentage lookup."),
    "variation": ChartRule(("scatter",), "Show the individual observations against year to reveal spread."),
    "relationship": ChartRule(("scatter",), "Place the two rates on separate axes with one pair per year."),
    "comparison": ChartRule(("line",), "Show the two series on the same percentage scale, distinguished by labels, color and marker."),
}


def chart_rule(query: Query) -> ChartRule:
    if query.kind == "comparison" and query.start == query.end:
        return ChartRule(("bars",), "Compare the two reported percentages for the same year on a common zero baseline.")
    return RULES[query.kind]


@dataclass(frozen=True)
class Graph:
    chart_type: ChartType
    filename: str
    selection: Literal["local", "model"]


async def generate_graph(query: Query, evidence: Evidence, directory: Path, token: CancellationToken) -> Graph:
    """Apply the local chart policy to checked evidence."""
    def draw_graph(chart_type: ChartType) -> str:
        path = save_graph(directory, query, evidence, chart_type).resolve()
        return str(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path)

    chosen = chart_rule(query).choices[0]
    tool = FunctionTool(draw_graph, "Render the checked observations as a PNG.")
    filename = await tool.run_json({"chart_type": chosen}, cancellation_token=token)
    return Graph(chosen, filename, "local")


def _limits(values: list[float]) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    padding = max((hi - lo) * 0.3, 0.5)
    return max(0, lo - padding), min(100, hi + padding)


def _dot_grid(ax, point) -> None:
    from matplotlib.patches import Circle, Wedge

    whole = int(point.rate)
    fraction = float(point.rate - whole)
    for i in range(100):
        xy = (i % 10, 9 - i // 10)
        ax.add_patch(Circle(xy, 0.34, facecolor=_blue if i < whole else "white",
                            edgecolor=_blue if i < whole or (i == whole and fraction) else "#879aa5", linewidth=1))
        if i == whole and fraction:
            ax.add_patch(Wedge(xy, 0.34, 90 - 360 * fraction, 90, color=_blue, linewidth=0))
    ax.set(aspect="equal", xlim=(-0.8, 19), ylim=(-0.7, 9.7))
    ax.set_axis_off()
    ax.text(11, 6, f"{point.rate}%", fontsize=30, weight="bold", color=_ink)
    ax.text(11, 4.7, str(point.period or point.year), fontsize=13, color=_ink)
    ax.text(11, 2, "One dot represents one\npercentage point.", fontsize=11, color=_ink, linespacing=1.5)


def _plot(ax, query: Query, evidence: Evidence, chart_type: ChartType) -> None:
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    points = evidence.points
    if chart_type == "dot_grid":
        _dot_grid(ax, points[0])
        return
    rates = [float(p.rate) for p in points]
    periods = [str(p.period or p.year) for p in points]
    percent = FuncFormatter(lambda value, _: f"{value:g}%")
    ax.yaxis.set_major_formatter(percent)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=3))
    ax.grid(axis="y", color="#dbe3e7", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color("#90a1aa")
    ax.tick_params(colors=_ink, length=3, pad=6)
    if query.kind == "comparison" and len(points) == 1:
        values = [points[0].rate, points[0].other_rate]
        bars = ax.bar([0, 1], [float(v) for v in values], width=0.55, color=[_blue, "#a44c1d"])
        ax.set_xticks([0, 1], [fill(s, 38) for s in query.labels()])
        ax.set_ylim(0, min(100, max(1, float(max(values)) * 1.25)))
        ax.bar_label(bars, [f"{v}%" for v in values], padding=3)
        ax.set_ylabel("Risk-adjusted rate" if points[0].period else "Rate")
        return
    if query.kind == "relationship":
        other = [float(p.other_rate) for p in points]
        ax.scatter(rates, other, s=62, color=_blue)
        ax.set(xlim=_limits(rates), ylim=_limits(other),
               xlabel=fill(query.labels()[0], 55), ylabel=fill(query.labels()[1], 38))
        ax.xaxis.set_major_formatter(percent)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
        grouped = defaultdict(list)
        for x, y, point in zip(rates, other, points):
            grouped[x, y].append(str(point.year))
        for (x, y), labels in grouped.items():
            if len(points) <= 8 or len(labels) > 1:
                label = ", ".join(labels) if len(points) <= 8 else f"×{len(labels)}"
                right = x >= sum(ax.get_xlim()) / 2
                ax.annotate(label, (x, y), xytext=(6 if right else -6, 7), textcoords="offset points",
                            ha="left" if right else "right", fontsize=9, color=_ink)
        return
    # Integer years preserve time spacing for scatter/line plots; the bar comparison is categorical.
    x = list(range(len(points))) if chart_type == "bars" else [p.year for p in points]
    if chart_type == "bars":
        ax.bar(x, rates, width=0.5, color=_blue)
        ax.set_xlim(-0.7, x[-1] + 0.7)
        ax.set_ylim(0, 100 if query.kind == "proportion" else min(100, max(1, max(rates) * 1.2)))
    elif query.kind == "comparison":
        other = [float(p.other_rate) for p in points]
        for values, name, color, marker, style in [(rates, query.labels()[0], _blue, "o", "-"),
                                                   (other, query.labels()[1], "#a44c1d", "s", "--")]:
            ax.plot(x, values, linestyle=style, marker=marker, color=color, linewidth=2,
                    label=name)
        ax.set_ylim(*_limits(rates + other))
        ax.margins(x=0.09)
        ax.legend(loc="best", framealpha=0.95)
    else:
        ax.plot(x, rates, linestyle="-" if chart_type == "line" else "none",
                marker="o", color=_blue, linewidth=2, markersize=6)
        ax.set_ylim(*_limits(rates))
        ax.margins(x=0.09)
    step = max(1, (len(x) + 5) // 6)
    ticks = sorted({*range(0, len(x), step), len(x) - 1})
    ax.set_xticks([x[i] for i in ticks], [periods[i] for i in ticks])
    ax.set_xlabel("Fiscal year" if points[0].period else "Year", labelpad=9)
    ax.set_ylabel("Risk-adjusted rate" if points[0].period else "Rate", labelpad=7)
    if len(points) <= 8 and query.kind != "comparison":
        for xi, y, point in zip(x, rates, points):
            ax.annotate(f"{point.rate}%", (xi, y), xytext=(0, 8), textcoords="offset points",
                        ha="center", fontsize=10, color=_ink, weight="bold")


def save_graph(directory: Path, query: Query, evidence: Evidence, chart_type: ChartType) -> Path:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    rule = chart_rule(query)
    if chart_type not in rule.choices:
        raise ValueError(rule.guidance)
    metrics = " and ".join(dict.fromkeys(m for m in (query.metric, query.other_metric) if m))
    places = " and ".join(p.name for p in (query.place, query.other_place) if p)
    title = fill((f"{places} — " if places else "") + metrics.capitalize(), 58)
    first, last = evidence.points[0], evidence.points[-1]
    period = str(first.period or first.year)
    if last.year != first.year:
        period += f" to {last.period or last.year}"
    subtitle = {"trend": "Annual trend", "net change": "Endpoint comparison",
                "relationship": "Pairs labelled by fiscal start year" if first.period else "Paired annual rates",
                "variation": "Annual variation", "comparison": "Reported rates",
                "proportion": "Reported percentage"}[query.kind]
    sources = dict.fromkeys(s for s in (evidence.source, evidence.other_source) if s)
    footer = "\n".join(fill(f"Source: {s}", 90, break_on_hyphens=False) for s in sources)
    # Keep the names of single-place graphics stable when a second place is absent.
    fields = {k: v for k, v in asdict(query).items() if k != "other_place" or v is not None}
    payload = json.dumps([chart_type, fields, asdict(evidence)], default=str, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()[:10]
    slug = re.sub(r"[^a-z0-9]+", "-", f"{places} {metrics}".lower()).strip("-")[:72].rstrip("-") or "rate"
    directory.mkdir(parents=True, exist_ok=True)
    years = str(query.start) if query.start == query.end else f"{query.start}-{query.end}"
    target = directory / f"{chart_type}-{slug}-{years}-{digest}.png"
    with _draw_lock:
        title_height = 0.30 * (title.count("\n") + 1)
        footer_height = 0.17 * (footer.count("\n") + 1)
        height = 5.25 + title_height + footer_height
        fig = Figure(figsize=(9.2, height), dpi=150, facecolor="white")
        FigureCanvasAgg(fig)
        fig.text(0.065, 1 - 0.23 / height, title, va="top", fontsize=17, weight="bold", color=_ink)
        fig.text(0.065, 1 - (0.31 + title_height) / height, f"{subtitle}  ·  {period}",
                 va="top", fontsize=11, color="#415c69")
        ax = fig.subplots()
        _plot(ax, query, evidence, chart_type)
        fig.text(0.065, 0.19 / height, footer, va="bottom", fontsize=8.5, color="#415c69")
        fig.tight_layout(rect=(0.025, (0.24 + footer_height) / height, 0.975, 1 - (0.56 + title_height) / height))
        _write_figure(fig, target, f"{title} | {subtitle} | {period} | {footer}")
    return target


def _write_figure(fig, target: Path, description: str) -> None:
    with NamedTemporaryFile(dir=target.parent, prefix=".plot-", suffix=".tmp", delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        fig.savefig(temp, format="png", metadata={"Description": description})
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def save_home_graph(directory: Path, report: "HomeReport") -> Path:
    """Draw same-year rates with one row per indicator and a bar per home."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    contents = json.dumps(asdict(report), default=str, sort_keys=True)
    digest = hashlib.sha256(contents.encode()).hexdigest()[:12]
    target = directory / f"bars-home-indicators-{digest}.png"
    directory.mkdir(parents=True, exist_ok=True)
    labels = report.labels
    width = 0.7 / len(labels)
    with _draw_lock:
        fig = Figure(figsize=(10, 2.1 + len(report.rows) * 0.48), dpi=150, layout="constrained")
        FigureCanvasAgg(fig)
        fig.suptitle(
            f"Long-term care indicators, {report.request.year}–{report.request.year + 1}",
            color=_ink, weight="bold",
        )
        ax = fig.subplots()
        for i, (name, color) in enumerate(zip(labels, cycle((_blue, "#a44c1d", "#437355", "#674782", "#766327")))):
            pairs = [(row_index, row.rates[i]) for row_index, row in enumerate(report.rows) if row.rates[i] is not None]
            positions = [j + width * (i - (len(labels) - 1) / 2) for j, _ in pairs]
            bars = ax.barh(positions, [float(rate) for _, rate in pairs], height=width * 0.9, color=color, label=name)
            ax.bar_label(bars, labels=[f"{rate}%" for _, rate in pairs], padding=3, fontsize=8)
        ax.set_yticks(range(len(report.rows)), [fill(row.title.removesuffix(" in Long-Term Care"), 31) for row in report.rows])
        ax.invert_yaxis()
        ax.set_xlim(0, 109)
        ax.set_xticks(range(0, 101, 20))
        ax.set_xlabel("Reported risk-adjusted rate (%)")
        ax.legend(loc="upper right", framealpha=0.95)
        fig.supxlabel(report.source, fontsize=8)
        _write_figure(fig, target, contents)
    return target


def save_indicator_series(directory: Path, report: "HomeReport") -> Path:
    """Draw one annual panel per indicator so gaps and direction remain visible."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    groups = defaultdict(list)
    for row in report.rows:
        if any(rate is not None for rate in row.rates):
            groups[row.title]
    for row in report.rows:
        if row.title in groups:
            groups[row.title].append(row)
    if not groups:
        raise ValueError("No numeric rates are available to draw.")
    payload = json.dumps(asdict(report), default=str, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()[:12]
    target = directory / f"line-home-indicators-{digest}.png"
    directory.mkdir(parents=True, exist_ok=True)
    with _draw_lock:
        columns = min(2, len(groups))
        rows = math.ceil(len(groups) / columns)
        single = len(groups) == 1
        fig = Figure(figsize=(7.2 if single else 5.6 * columns, 4 if single else 2.45 * rows + 0.8),
                     dpi=150, layout="constrained")
        FigureCanvasAgg(fig)
        axes = list(fig.subplots(rows, columns, squeeze=False).flat)
        for ax, (title, observations) in zip(axes, groups.items()):
            years = [item.year for item in observations]
            for i, (name, color) in enumerate(zip(report.labels, cycle((_blue, "#a44c1d", "#437355", "#674782")))):
                values = [float(item.rates[i]) if item.rates[i] is not None else math.nan for item in observations]
                # A request for separate years does not describe the path between them.
                connected = all(right == left + 1 for left, right in zip(years, years[1:]))
                ax.plot(years, values, color=color, marker="o", markersize=4, label=name,
                        linestyle="-" if connected else "none")
                if single and len(report.labels) == 1 and len(years) <= 10:
                    for item in observations:
                        if item.rates[i] is not None:
                            ax.annotate(f"{item.rates[i]}%", (item.year, float(item.rates[i])), xytext=(0, 9),
                                        textcoords="offset points", ha="center", color=_blue, weight="bold", fontsize=9)
                    ax.margins(y=.2, x=.09)
            ax.set_title(fill(title.removesuffix(" in Long-Term Care"), 34), fontsize=9)
            ax.set_xticks(years, [f"{year}–{str(year+1)[-2:]}" for year in years], fontsize=9)
            ax.set_ylabel("Rate (%)", fontsize=8)
            ax.grid(axis="y", alpha=0.2)
        for ax in axes[len(groups):]:
            ax.set_visible(False)
        if len(report.labels) > 1:
            fig.axes[0].legend(fontsize=7)
        subject = report.request.homes[0].name if len(report.request.homes) == 1 else "Long-term care indicators"
        fig.suptitle(fill(f"{subject} · Fiscal years", 55), color=_ink, weight="bold")
        fig.supxlabel(report.source, fontsize=8)
        _write_figure(fig, target, payload)
    return target


def save_record_graph(directory: Path, rows: list[dict[str, str]], x: str, y: str, chart_type: ChartType,
                      source_record: str, filename: str) -> Path:
    """Render values directly from a verified CSV projection, including measures outside the rate index."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    if x == y or x not in rows[0] or y not in rows[0] or chart_type == "dot_grid":
        raise ValueError("Choose two retrieved columns and a line, bars or scatter chart.")
    filters = json.loads(source_record)["filters"]
    for column in ("Unit of measure", "Indicator", "Metric"):
        if column != x and len({row.get(column) for row in rows}) > 1:
            raise ValueError(f"Filter the rows to a single {column} before drawing them together.")
    try:
        points = [(row[x], float(row[y])) for row in rows]
        if not all(math.isfinite(v) for _, v in points):
            raise ValueError
    except ValueError:
        raise ValueError(f"{y} must contain reported numeric observations for every point.") from None
    if chart_type == "scatter":
        try:
            xs = [float(k) for k, _ in points]
            if not all(math.isfinite(v) for v in xs):
                raise ValueError
        except ValueError:
            raise ValueError("A scatterplot requires two numeric columns.") from None
    else:
        if len({k for k, _ in points}) != len(points):
            raise ValueError("Several rows share an x label. Narrow the filters to a single series.")
        if chart_type == "line":
            def ordered(value):
                if re.fullmatch(r"\d{4}[–-]\d{2,4}", value):
                    return int(value[:4])
                return float(value)
            try:
                points.sort(key=lambda item: ordered(item[0]))
                xs = [ordered(k) for k, _ in points]
            except ValueError:
                raise ValueError("A line chart needs an ordered numeric or fiscal-year axis.") from None
        else:
            xs = list(range(len(points)))
    title = filters.get("Indicator") or rows[0].get("Indicator") or y
    place = filters.get("Place or organization", "")
    unit = filters.get("Unit of measure") or rows[0].get("Unit of measure", "")
    digest = hashlib.sha256(json.dumps([source_record, x, y, chart_type]).encode()).hexdigest()[:12]
    target = directory / f"{chart_type}-records-{digest}.png"
    directory.mkdir(parents=True, exist_ok=True)
    with _draw_lock:
        fig = Figure(figsize=(9, 5.5), dpi=150, layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        values = [v for _, v in points]
        horizontal = chart_type == "bars" and any(len(label) > 20 for label, _ in points)
        if horizontal:
            fig.set_size_inches(10, max(4, len(points) * 0.75 + 1.5))
            bars = ax.barh(xs, values, color=_blue, height=0.62)
            ax.set_yticks(xs, [fill(label, 36) for label, _ in points], fontsize=9)
            ax.invert_yaxis()
            ax.margins(x=0.18)
            ax.bar_label(bars, fmt="%.2f", padding=5)
            ax.spines[["top", "right", "left"]].set_visible(False)
        elif chart_type == "scatter":
            ax.scatter(xs, values, color=_blue)
        elif chart_type == "line":
            ax.plot(xs, values, marker="o", color=_blue)
        else:
            ax.bar(xs, values, color=_blue)
        if chart_type != "scatter" and not horizontal:
            ax.set_xticks(xs, [k for k, _ in points], rotation=35, ha="right")
        value_label = f"{y} ({unit})" if unit else y
        ax.set(xlabel=value_label if horizontal else x, ylabel="" if horizontal else value_label,
               title=fill(f"{place} — {title}" if place else title, 70))
        fig.supxlabel(f"Source: {filename}", fontsize=9)
        _write_figure(fig, target, source_record)
    return target
