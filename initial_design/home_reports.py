"""Build same-period indicator tables from the indexed CIHI data."""
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from statistics import median
from typing import Literal

from .cihi import BREAKDOWN_FILTERS, LTC_FILTERS, METRIC_NAMES, Place
from .family import IMPROVED_FUNCTION
from .questions import fiscal_window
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
PEER_LIMIT = "Peer medians alone cannot establish statistical significance."


def compare_rates(rate: Decimal | None, reference: Decimal | None, direction: str | None) -> tuple[Decimal | None, str]:
    """Keep numeric order separate from the interpretation of that indicator."""
    if rate is None or reference is None:
        return None, "unavailable"
    difference = rate - reference
    if difference == 0:
        return difference, "equal"
    if direction not in ("Higher", "Lower"):
        return difference, "direction unknown"
    favorable = (difference > 0) == (direction == "Higher")
    return difference, "more favorable" if favorable else "less favorable"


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

    def peer_facts(self):
        """Bind both values and their interpretation to the same home, measure and period."""
        if not self.peer_comparison:
            return
        home = self.request.homes[0]
        for row in self.rows:
            rate, reference = row.rates
            gap, outcome = compare_rates(rate, reference, row.direction)
            yield {"home": home.name, "year": row.year or self.request.year,
                   "cohort": home.province if self.peer_scope == "province" else "all reporting homes",
                   "indicator": row.title, "home_rate": rate, "peer_median": reference,
                   "peer_count": row.peer_count, "difference_pp": gap, "direction": row.direction, "outcome": outcome}

    def peer_conclusion(self) -> str:
        """Render comparisons from source decimals, including ties and missing values."""
        lines = []
        for fact in self.peer_facts():
            year = fact["year"]
            metric = METRIC_NAMES.get(fact["indicator"], fact["indicator"].casefold())
            metric = metric.removesuffix(" in long-term care").capitalize()
            region = fact["cohort"] if self.peer_scope == "province" else "the active workbook"
            label = f"{fact['home']} compared with peers in {region}, {year}–{year+1}"
            if not lines or lines[-1][0] != label:
                lines.append((label, []))
            gap = fact["difference_pp"]
            if gap is None:
                detail = "comparison unavailable"
            elif gap == 0:
                detail = f"{fact['home_rate']}%, equal to the peer median"
            else:
                order = "above" if gap > 0 else "below"
                points = "point" if abs(gap) == 1 else "points"
                detail = (f"{fact['home_rate']}% vs {fact['peer_median']}% peer median, "
                          f"{abs(gap)} percentage {points} {order} ({fact['outcome']})")
            lines[-1][1].append(f"{metric} — {detail}.")
        return "\n\n".join(label + "\n" + "\n".join(details) for label, details in lines)

    @property
    def notes(self) -> list[str]:
        if self.peer_comparison:
            region = self.request.homes[0].province if self.peer_scope == "province" else "the active workbook"
            return [f"Each peer median uses other homes in {region} that reported that indicator in the same fiscal year."]
        return ["These are CIHI's published risk-adjusted rates."] if self.rows else []

    @property
    def limitations(self) -> list[str]:
        items = []
        if self.time_series:
            items.append("Each fiscal year has a separate risk-adjusted rate. The resident counts needed to "
                         "calculate a pooled percentage are unavailable.")
        if any(None in row.rates for row in self.rows):
            items.append("Missing or suppressed rates are unavailable. A blank does not mean 0%.")
        if len(self.labels) >= 2 and self.rows:
            items.append("Each measure is shown separately. An overall quality rating or a head-to-head significance test would need separate evidence.")
        if self.peer_comparison:
            items.append(PEER_LIMIT)
        if any(any(row.benchmarks) for row in self.rows):
            items.append("CIHI performance labels compare each home with the CIHI benchmark.")
        return items

    def evidence_text(self) -> str:
        lines = [*self.notes] if self.time_series else [self.summary, *self.notes]
        for row in self.rows:
            values = [f"{rate}%" if rate is not None else "unavailable" for rate in row.rates]
            rates = (f"{' vs '.join(values)} ({row.peer_count} peer homes)" if self.peer_comparison else
                     " | ".join(f"{label} {value}" for label, value in zip(self.labels, values)))
            title = f"{row.title}, {row.year}–{row.year + 1}" if row.year is not None else row.title
            lines.append(f"{title} | {rates}")
        return "\n".join([*lines, f"Source: {self.source}", *self.limitations])


def peer_answer(reports: list[HomeReport]) -> str:
    """Summarize only the cited comparisons. Significance is never inferred from a median."""
    reports = list(dict.fromkeys(reports))
    facts = [fact for report in reports for fact in report.peer_facts()]
    outcomes = {fact["outcome"] for fact in facts if fact["difference_pp"] is not None}
    homes = list(dict.fromkeys(fact["home"] for fact in facts))
    subject = " and ".join(homes) if len(homes) <= 2 else f"All {len(homes)} selected homes"
    if not outcomes:
        opening = "No paired home rate and peer median were available."
    elif any(fact["difference_pp"] is None for fact in facts):
        opening = "Some rates or peer medians were unavailable. Only reported pairs can be compared."
    elif outcomes == {"more favorable"} or outcomes == {"less favorable"}:
        opening = f"{subject} had {next(iter(outcomes))} rates than the respective peer medians on every selected measure."
    elif outcomes == {"equal"}:
        opening = "The reported rates matched their peer medians."
    elif "more favorable" in outcomes and "less favorable" in outcomes:
        opening = "The results were mixed across the selected comparisons."
    else:
        opening = "The reported comparisons are shown separately."
    return "\n\n".join([opening + " " + PEER_LIMIT, *(r.peer_conclusion() for r in reports)])


def shared_years(table: RateTable, homes, metrics) -> list[int]:
    """Fiscal start years with at least one common reported measure across the homes."""
    if not homes:
        return []
    years = set()
    for metric in metrics:
        periods = [set(table.locations[home].get(metric, {})) for home in homes]
        years.update(set.intersection(*periods))
    return sorted(years)


def lookup_home_report(request: HomeRequest, table: RateTable) -> HomeReport:
    homes = request.homes
    year = request.year
    if year is None:
        year = max(shared_years(table, homes, request.metrics), default=None)
        request = HomeRequest(homes, year, request.metrics)
    period = f"{year}–{year + 1}" if year else None
    source = f"CIHI ({table.filename}), facility risk-adjusted rates"
    if year is None:
        summary = ("The selected homes have no shared fiscal year with reported results." if len(homes) > 1
                   else f"{homes[0].name} has no reported results in this workbook.")
        return HomeReport(request, (), source, summary)
    extra = home_metadata(table, homes, (year,))
    rows = []
    for metric in request.metrics:
        if metric not in table.titles:
            continue
        rates = tuple(table.locations[home].get(metric, {}).get(year) for home in homes)
        if all(rate is None for rate in rates):
            continue
        title = table.titles[metric]
        details = [extra.get((home.name, home.province, title, year), (None, None)) for home in homes]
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
                            peer_scope: PeerScope | None = None, *, selected_years=None) -> HomeReport:
    """Use an explicit grid so that a missing observation cannot shift any neighboring rate."""
    coverage = {year for home in homes for metric in metrics for year in table.locations[home].get(metric, {})}
    first = start if start is not None else min(coverage, default=None)
    last = end if end is not None else max(coverage, default=None)
    if any(year is not None and not 1000 <= year <= 9998 for year in (first, last)):
        raise ValueError("Use four-digit fiscal start years.")
    years = selected_years if selected_years is not None else (
        tuple(range(first, last + 1)) if first is not None and last is not None else ())
    request = HomeRequest(homes, years[-1] if years else None, metrics)
    source = f"CIHI ({table.filename}), facility risk-adjusted rates by fiscal year"
    if not coverage.intersection(years):
        period = ", ".join(f"{y}–{y+1}" for y in years)
        return HomeReport(request, (), source, f"No rates were reported for the selected indicators in {period or 'this selection'}.")
    extra = home_metadata(table, homes, years)
    rows = []
    for year in years:
        peer_rows = {}
        if peer_scope:
            peer_rows = {r.title: r for r in lookup_peer_report(homes[0], metrics, year, table, peer_scope).rows}
        for metric in metrics:
            title = table.titles[metric]
            rates = tuple(table.locations[h].get(metric, {}).get(year) for h in homes)
            details = [extra.get((h.name, h.province, title, year), (None, None)) for h in homes]
            peers = peer_rows.get(title)
            if peer_scope:
                rates += (peers.rates[1] if peers else None,)
                details.append((None, None))
            rows.append(HomeIndicator(title, DIRECTIONS.get(metric), rates, tuple(pair[0] for pair in details),
                                      tuple(pair[1] for pair in details), peers.peer_count if peers else None, year))
    report = HomeReport(request, tuple(rows), source, "", peer_scope is not None, len(years) > 1, peer_scope)
    return replace(report, summary=annual_summary(report))


def annual_summary(report: HomeReport) -> str:
    """Describe the latest reading alongside its history without pooling annual percentages."""
    homes = report.request.homes
    years = sorted({r.year for r in report.rows})
    period = f"{years[-1]}–{years[-1]+1}"
    if len(years) > 1 and years[-1] - years[0] + 1 == len(years):
        period = f"{years[0]}–{years[0]+1} to " + period
    elif len(years) > 1:
        period = ", ".join(f"{y}–{y+1}" for y in years)
    title = " and ".join(h.name for h in homes)
    lines = [f"{title} · CIHI risk-adjusted rates · {period}"]
    # A peer median alone cannot fill a gap in the selected home's history.
    observed_years = {r.year for r in report.rows if any(v is not None for v in r.rates[:len(homes)])}
    missing_years = sorted(set(years) - observed_years)
    if missing_years:
        lines.append(f"The workbook has no rates for this selection in {fiscal_window(missing_years)}.")
        if len(observed_years) == 1:
            lines.append("Only one fiscal year has a reported value. A change cannot be assessed.")
        elif years[0] not in observed_years or years[-1] not in observed_years:
            lines.append("The full period cannot be compared. Changes below cover only the reported years.")
    for metric in report.request.metrics:
        rows = [r for r in report.rows if METRIC_NAMES.get(r.title, r.title.casefold()) == metric]
        if not rows:
            continue
        name = metric.removesuffix(" in long-term care").capitalize()
        if len(report.request.metrics) <= 3:
            lines.append(name)
            for row in rows:
                rates = [f"{v}%" if v is not None else "unavailable" for v in row.rates]
                if len(rates) > 1:
                    rates = [f"{label} {v}" for label, v in zip(report.labels, rates)]
                lines.append(f"{row.year}–{row.year+1}   " + "   ·   ".join(rates))
        if len(years) > 1 and len(report.request.metrics) <= 3:
            for i, home in enumerate(homes):
                observed = [(r.year, r.rates[i]) for r in rows if r.rates[i] is not None]
                if len(observed) < 2:
                    continue
                first, last = observed[0], observed[-1]
                change = last[1] - first[1]
                movement = ("rose" if change > 0 else "fell") + f" by {abs(change)} percentage points"
                if not change:
                    movement = "had no net change"
                sentence = f"The rate at {home.name} {movement} from {first[0]}–{first[0]+1} to {last[0]}–{last[0]+1}."
                if len(observed) > 2 and observed[-2][0] == last[0] - 1:
                    delta = last[1] - observed[-2][1]
                    sentence += (f" In the last reported year alone it {'rose' if delta > 0 else 'fell'} by "
                                 f"{abs(delta)} percentage points." if delta else " The last two rates were equal.")
                lines.append(sentence)
    if len(report.request.metrics) > 3:
        lines.append(f"The table covers {len(report.request.metrics)} indicators.")
        if report.peer_comparison:
            for year in dict.fromkeys((years[0], years[-1])):
                outcomes = [fact["outcome"] for fact in report.peer_facts() if fact["year"] == year]
                lines.append(f"{year}–{year+1} compared with peer medians · "
                             f"{outcomes.count('more favorable')} more favorable, "
                             f"{outcomes.count('less favorable')} less favorable, "
                             f"{outcomes.count('equal')} tied and {outcomes.count('unavailable')} unavailable.")
        elif len(homes) == 2:
            lines.append(comparison_summary(homes, [r for r in report.rows if r.year == years[-1]],
                                            f"{years[-1]}–{years[-1]+1}"))
        elif len(homes) == 1 and len(years) == 1:
            for row in report.rows:
                rate = f"{row.rates[0]}%" if row.rates[0] is not None else "unavailable"
                lines.append(f"{row.title.removesuffix(' in Long-Term Care')} · {rate}")
        if len(years) > 1:
            latest = [r for r in report.rows if r.year == years[-1]]
            for i, home in enumerate(homes):
                for base in dict.fromkeys((years[0], years[-2])):
                    earlier = {r.title: r.rates[i] for r in report.rows if r.year == base}
                    outcomes = [compare_rates(r.rates[i], earlier[r.title], r.direction)[1] for r in latest]
                    if all(outcome == "unavailable" for outcome in outcomes):
                        continue
                    lines.append(f"{home.name} · {base}–{base+1} to {years[-1]}–{years[-1]+1} · "
                                 f"{outcomes.count('more favorable')} measures moved in a favorable direction, "
                                 f"{outcomes.count('less favorable')} in an unfavorable direction and "
                                 f"{outcomes.count('equal')} stayed equal.")
    missing = sum(value is None for row in report.rows for value in row.rates)
    if missing:
        lines.append(f"{missing} {'value was' if missing == 1 else 'values were'} unavailable.")
    return "\n".join(lines)


def comparison_summary(homes: tuple[Place, ...], rows: list[HomeIndicator], period: str) -> str:
    first = second = tied = 0
    for row in rows:
        left, right = row.rates
        _, outcome = compare_rates(left, right, row.direction)
        if outcome == "equal":
            tied += 1
        elif outcome == "more favorable":
            first += 1
        elif outcome == "less favorable":
            second += 1
    compared = first + second + tied
    if not compared:
        return f"In {period}, no indicators had both reported rates and a known favorable direction."
    summary = (
        f"In {period}, {homes[0].name} had a more favorable reported rate on {first} of "
        f"{compared} comparable indicators. {homes[1].name} had a more favorable rate on {second}."
    )
    return summary + (f" The rates tied on {tied}." if tied else "")


def home_metadata(table: RateTable, homes: tuple[Place, ...], years):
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
    selected = {str(y) for y in years}
    with table.open_rows() as rows:
        for row in rows:
            year = row[columns["Time frame"]][:4]
            if year not in selected:
                continue
            province = row[columns["Province/territory"]]
            place = (row[columns["Place or organization"]], "" if province == "-" else province)
            if place not in wanted or any(row[i] != value for i, value in active_filters):
                continue
            interval = (row[columns[lo]], row[columns[hi]]) if has_interval else None
            if interval and not all(re.fullmatch(r"\d+(?:\.\d+)?", value) for value in interval):
                interval = None
            comparison = row[columns[benchmark]].strip() if benchmark in columns else ""
            result[(*place, row[columns["Indicator"]], int(year))] = (interval, comparison or None)
    return result
