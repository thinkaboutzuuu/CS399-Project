"""Build same-period indicator tables from the indexed CIHI data."""
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from statistics import median
from typing import Literal

from .cihi import BREAKDOWN_FILTERS, LTC_FILTERS, Place
from .family import IMPROVED_FUNCTION
from .trends import RateTable


# CIHI indicator pages define the desirable direction for these nine home measures.
# https://www.cihi.ca/en/topics/long-term-care/indicators
DIRECTIONS = {
    "falls rate": "Lower",
    "antipsychotic use rate": "Lower",
    "experiencing pain in long-term care": "Lower",
    "experiencing worsened pain in long-term care": "Lower",
    "restraint use in long-term care": "Lower",
    "worsened depressive mood in long-term care": "Lower",
    "worsened physical functioning in long-term care": "Lower",
    "worsened pressure ulcer in long-term care": "Lower",
    IMPROVED_FUNCTION.casefold(): "Higher",
}
PeerScope = Literal["province", "all"]


@dataclass(frozen=True)
class HomeRequest:
    homes: tuple[Place, ...]
    year: int | None
    metrics: tuple[str, ...]


@dataclass(frozen=True)
class HomeIndicator:
    title: str
    direction: str | None
    rates: tuple[Decimal | None, ...]
    intervals: tuple[tuple[str, str] | None, ...]
    benchmarks: tuple[str | None, ...]
    peer_count: int | None = None
    year: int | None = None


@dataclass(frozen=True)
class HomeReport:
    request: HomeRequest
    rows: tuple[HomeIndicator, ...]
    source: str
    summary: str
    peer_comparison: bool = False
    time_series: bool = False
    peer_scope: PeerScope | None = None

    @property
    def labels(self) -> list[str]:
        return [home.name for home in self.request.homes] + (["Peer median"] if self.peer_comparison else [])

    @property
    def notes(self) -> list[str]:
        if self.peer_comparison:
            region = self.request.homes[0].province if self.peer_scope == "province" else "the active workbook"
            return [f"Each peer median uses other homes in {region} that reported that indicator in the same fiscal year."]
        return ["These are CIHI's published risk-adjusted rates."] if self.rows else []

    @property
    def limitations(self) -> list[str]:
        if len(self.labels) < 2 or not self.rows:
            return []
        items = ["Each measure is shown separately. An overall quality rating or a head-to-head significance test would need separate evidence."]
        if any(any(row.benchmarks) for row in self.rows):
            items.append("CIHI performance labels compare each home with the CIHI benchmark.")
        return items

    def evidence_text(self) -> str:
        lines = [self.summary, *self.notes]
        for row in self.rows:
            values = [f"{rate}%" if rate is not None else "unavailable" for rate in row.rates]
            rates = (f"{' vs '.join(values)} ({row.peer_count} peer homes)" if self.peer_comparison else
                     " | ".join(f"{label} {value}" for label, value in zip(self.labels, values)))
            title = f"{row.title}, {row.year}–{row.year + 1}" if row.year is not None else row.title
            lines.append(f"{title} | {rates}")
        return "\n".join([*lines, f"Source: {self.source}", *self.limitations])


def lookup_home_report(request: HomeRequest, table: RateTable) -> HomeReport:
    homes = request.homes
    year = request.year
    if year is None:
        coverage = [{year for metric in request.metrics for year in table.locations[place].get(metric, {})}
                    for place in homes]
        year = max(set.intersection(*coverage), default=None)
        request = HomeRequest(homes, year, request.metrics)
    period = f"{year}–{year + 1}" if year else None
    source = f"CIHI ({table.filename}), facility risk-adjusted rates"
    if year is None:
        summary = ("The selected homes have no shared fiscal year with reported results." if len(homes) > 1
                   else f"{homes[0].name} has no reported results in this workbook.")
        return HomeReport(request, (), source, summary)
    extra = home_metadata(table, homes, year)
    rows = []
    for metric in request.metrics:
        if metric not in table.titles:
            continue
        rates = tuple(table.locations[home].get(metric, {}).get(year) for home in homes)
        if all(rate is None for rate in rates):
            continue
        title = table.titles[metric]
        details = [extra.get((home.name, home.province, title), (None, None)) for home in homes]
        rows.append(HomeIndicator(title, DIRECTIONS.get(metric), rates, tuple(pair[0] for pair in details),
                                  tuple(pair[1] for pair in details)))
    if not rows:
        summary = f"There are no reported rates for the requested homes in {period}."
    elif len(homes) == 1:
        summary = f"{homes[0].name} has {len(rows)} reported risk-adjusted indicators in {period}."
    elif len(homes) == 2:
        summary = comparison_summary(homes, rows, period)
    else:
        summary = f"In {period}, {len(rows)} indicators had reported rates for at least one of the {len(homes)} selected homes."
    return HomeReport(request, tuple(rows), f"{source}, {period}", summary)


def lookup_peer_report(home: Place, metrics: tuple[str, ...], year: int | None, table: RateTable,
                       scope: PeerScope = "province") -> HomeReport:
    """Compare a facility with other reporting facilities in the same fiscal year."""
    series = table.locations[home]
    if year is None:
        year = max((year for metric in metrics for year in series.get(metric, {})), default=None)
    request = HomeRequest((home,), year, metrics)
    period = f"{year}–{year + 1}" if year else "No reported fiscal year"
    source = f"CIHI ({table.filename}), {period} facility-level risk-adjusted rates"
    peers = [rates for place, rates in table.locations.items()
             if place != home and place.level == "Facility" and (scope == "all" or place.province == home.province)]
    rows = []
    for metric in metrics:
        rate = series.get(metric, {}).get(year)
        available = [rates[metric][year] for rates in peers if year in rates.get(metric, {})]
        if rate is not None or available:
            rows.append(HomeIndicator(table.titles[metric], DIRECTIONS.get(metric),
                                      (rate, median(available) if available else None),
                                      (None, None), (None, None), len(available)))
    count = sum(None not in row.rates for row in rows)
    region = home.province if scope == "province" else "the active workbook"
    summary = (f"In {period}, {home.name} could be compared with other reporting homes in {region} "
               f"on {count} of {len(rows)} available indicators." if count else
               f"No comparable rates were available for {home.name} and other reporting homes in {region}.")
    return HomeReport(request, tuple(rows), source, summary, peer_comparison=True, peer_scope=scope)


def lookup_indicator_series(homes: tuple[Place, ...], metrics: tuple[str, ...],
                            start: int | None, end: int | None, table: RateTable,
                            peer_scope: PeerScope | None = None) -> HomeReport:
    """Read the available fiscal years and retain gaps across an entire indicator panel."""
    coverage = {year for home in homes for metric in metrics for year in table.locations[home].get(metric, {})}
    first = start if start is not None else min(coverage, default=None)
    last = end if end is not None else max(coverage, default=None)
    reported = sorted(year for year in coverage if first <= year <= last) if first is not None and last is not None else []
    years = range(reported[0], reported[-1] + 1) if reported else ()
    request = HomeRequest(homes, last, metrics)
    source = f"CIHI ({table.filename}), facility risk-adjusted rates by fiscal year"
    summary = (f"Retrieved {len(metrics)} indicators across fiscal years "
               f"{years[0]}–{years[0] + 1} to {years[-1]}–{years[-1] + 1}." if years else
               "No reported rates were available for the requested scope.")
    if peer_scope:
        rows = tuple(replace(row, year=year) for year in years
                     for row in lookup_peer_report(homes[0], metrics, year, table, peer_scope).rows)
        return HomeReport(request, rows, source, summary, peer_comparison=True, time_series=True, peer_scope=peer_scope)
    rows = []
    for metric in metrics:
        for year in years:
            rates = tuple(table.locations[home].get(metric, {}).get(year) for home in homes)
            rows.append(HomeIndicator(table.titles[metric], DIRECTIONS.get(metric), rates,
                                      (None,) * len(homes), (None,) * len(homes), year=year))
    return HomeReport(request, tuple(rows), source, summary, time_series=True)


def comparison_summary(homes: tuple[Place, ...], rows: list[HomeIndicator], period: str) -> str:
    first = second = tied = 0
    for row in rows:
        left, right = row.rates
        if left is None or right is None or row.direction is None:
            continue
        if left == right:
            tied += 1
        elif (left > right) == (row.direction == "Higher"):
            first += 1
        else:
            second += 1
    compared = first + second + tied
    if not compared:
        return f"In {period}, no indicators had both reported rates and a known favorable direction."
    summary = (
        f"In {period}, {homes[0].name} had a more favorable reported rate on {first} of "
        f"{compared} comparable indicators. {homes[1].name} had a more favorable rate on {second}."
    )
    return summary + (f" The rates tied on {tied}." if tied else "")


def home_metadata(table: RateTable, homes: tuple[Place, ...], year: int):
    columns = {label: i for i, label in enumerate(table.columns)}
    lo, hi = "Confidence interval lower limit", "Confidence interval upper limit"
    benchmark = "Performance comparison"
    has_interval = lo in columns and hi in columns
    if not has_interval and benchmark not in columns:
        return {}
    wanted = {(home.name, home.province) for home in homes}
    filters = LTC_FILTERS | BREAKDOWN_FILTERS | {"Reporting level": "Facility"}
    active_filters = [(columns[name], value) for name, value in filters.items() if name in columns]
    result = {}
    with table.open_rows() as rows:
        for row in rows:
            if row[columns["Time frame"]][:4] != str(year):
                continue
            province = row[columns["Province/territory"]]
            place = (row[columns["Place or organization"]], "" if province == "-" else province)
            if place not in wanted or any(row[i] != value for i, value in active_filters):
                continue
            interval = (row[columns[lo]], row[columns[hi]]) if has_interval else None
            if interval and not all(re.fullmatch(r"\d+(?:\.\d+)?", value) for value in interval):
                interval = None
            comparison = row[columns[benchmark]].strip() if benchmark in columns else ""
            result[(*place, row[columns["Indicator"]])] = (interval, comparison or None)
    return result
