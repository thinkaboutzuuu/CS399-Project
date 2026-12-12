"""Query contracts and annual percentage-rate evidence for the trend agents."""
import csv
import re
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import StatisticsError, correlation
from typing import Literal

from .cihi import ANTIPSYCHOTICS, FALLS, Place, Places, Series, read_ltc_rates, read_ltc_workbook


@dataclass(frozen=True)
class Query:
    metric: str
    start: int
    end: int
    kind: Literal["trend", "net change", "proportion", "variation", "relationship", "comparison"]
    other_metric: str | None = None
    place: Place | None = None
    other_place: Place | None = None

    def labels(self) -> tuple[str, str]:
        if self.other_place:
            return self.place.name, self.other_place.name
        return (self.metric.removesuffix(" in long-term care").capitalize(),
                (self.other_metric or "").removesuffix(" in long-term care").capitalize())


@dataclass(frozen=True)
class Observation:
    year: int
    rate: Decimal
    period: str | None = None
    other_rate: Decimal | None = None


@dataclass(frozen=True)
class Evidence:
    scope: Literal["endpoints", "annual", "single"]
    points: tuple[Observation, ...]
    change: Decimal | None  # percentage points, end minus start
    annual_pattern: str | None
    source: str | None = None
    other_source: str | None = None
    benchmark_note: str = ""


class RateTable:
    def __init__(self, path: Path):
        self.path = path
        self.filename = path.name
        self.series: Series = {}
        self.locations: dict[Place, Series] = {}
        self.comparisons: dict[tuple[Place, str, int], str] = {}
        self.titles: dict[str, str] = {}
        self.places = Places(())
        self.workbook_rows = None
        if path.suffix.lower() == ".xlsx":
            self.columns, self.workbook_rows = read_ltc_workbook(path)
            self._index_cihi(self.workbook_rows, facility_workbook=True)
            return
        with path.open(encoding="utf-8-sig", newline="") as stream:
            records = csv.reader(stream)
            self.columns = next(records, [])
            if "Indicator" in self.columns:
                self._index_cihi(records)
                return
            if self.columns != ["metric", "year", "rate"]:
                raise ValueError("Supply a CIHI workbook or export, or a CSV with the header metric,year,rate.")
            rows = csv.DictReader(stream, fieldnames=self.columns)
            for row in rows:
                try:
                    metric = (row["metric"] or "").strip().casefold()
                    year = int(row["year"])
                    rate = Decimal(row["rate"])
                    if (None in row or not metric or not 1000 <= year <= 9999
                            or not rate.is_finite() or not 0 <= rate <= 100):
                        raise ValueError
                except (TypeError, InvalidOperation, ValueError):
                    raise ValueError(f"Invalid metric, year, or percentage on line {rows.line_num + 1}") from None
                series = self.series.setdefault(metric, {})
                if year in series:
                    raise ValueError(f"Duplicate observation for {metric}, {year}")
                series[year] = rate
        if not self.series:
            raise ValueError("The CSV needs at least one observation.")

    def _index_cihi(self, rows, *, facility_workbook=False):
        self.locations, self.titles, self.comparisons = read_ltc_rates(
            rows, self.columns, self.path, facility_workbook=facility_workbook)
        self.places = Places(self.locations)
        if self.places.national:
            self.series = self.locations[self.places.national]

    @contextmanager
    def open_rows(self):
        if self.workbook_rows is not None:
            yield iter(self.workbook_rows)
        else:
            with self.path.open(encoding="utf-8-sig", newline="") as stream:
                rows = csv.reader(stream)
                next(rows)
                yield rows

    def coverage(self, place: Place | None) -> dict[str, tuple[int, int]]:
        series = self.locations[place] if place else self.series
        return {name: (min(rates), max(rates)) for name, rates in series.items() if rates}

    def lookup(self, query: Query, annual: bool) -> Evidence:
        if query.kind == "proportion":
            scope, years = "single", (query.start,)
        elif annual or query.kind in ("variation", "relationship", "comparison"):
            scope, years = "annual", range(query.start, query.end + 1)
        else:
            scope, years = "endpoints", (query.start, query.end)
        place = query.place or self.places.national
        series = self.locations[place] if place else self.series
        rates = series.get(query.metric, {})
        other_series = self.locations[query.other_place] if query.other_place else series
        other = other_series.get(query.other_metric, {}) if query.other_metric else None
        fiscal = place is not None
        points = tuple(Observation(y, rates[y], f"{y}–{y + 1}" if fiscal else None,
                                   other[y] if other is not None else None)
                       for y in years if y in rates and (other is None or y in other))
        change = None
        if query.kind in ("trend", "net change") and query.start in rates and query.end in rates:
            change = rates[query.end] - rates[query.start]
        pattern = None
        if query.kind == "trend" and len(points) == query.end - query.start + 1:
            pattern = annual_pattern(points)
        def source(metric: str, location: Place | None) -> str:
            if location:
                return f"CIHI ({self.filename}), {location.name} ({location.level}), {self.titles[metric]}, risk-adjusted rate by fiscal year"
            return self.filename
        benchmark_note = ""
        national = self.places.national
        if query.kind == "comparison" and query.other_place and national in (place, query.other_place) and points:
            local = query.other_place if place == national else place
            point = points[-1]
            classification = self.comparisons.get((local, query.metric, point.year))
            if classification:
                benchmark_note = f"CIHI lists {local.name} as “{classification}” against Canada in {point.period}."
                if query.metric == "experiencing worsened pain in long-term care":
                    verdict = {"below average performance": "statistically worse",
                               "above average performance": "statistically better",
                               "same as average performance": "not statistically different"}.get(classification.casefold())
                    if verdict:
                        benchmark_note += f" CIHI interprets that category as {verdict}."
            else:
                benchmark_note = f"The export has no CIHI performance classification for {local.name} in {point.period}. The rate gap alone cannot establish statistical significance."
        return Evidence(scope, points, change, pattern, source(query.metric, place),
                        source(query.other_metric, query.other_place or place) if query.other_metric else None,
                        benchmark_note)


def make_query(metric: str, start: int | None, end: int | None, kind: str, metrics: tuple[str, ...],
               other_metric: str | None = None, coverage: Mapping[str, tuple[int, int]] | None = None,
               place: Place | None = None, other_place: Place | None = None) -> Query:
    if metric not in metrics or kind not in ("trend", "net change", "proportion", "variation", "relationship", "comparison"):
        raise ValueError("Choose an available metric and a supported analysis.")
    if kind in ("relationship", "comparison"):
        if other_metric not in metrics or (other_metric == metric and other_place == place) or (other_metric == metric and not other_place):
            raise ValueError("Choose two different indicators or reporting places for this comparison.")
    elif other_metric is not None:
        raise ValueError("Use a relationship query to examine two metrics together.")
    if start is None and end is None and coverage is not None:
        names = (metric, other_metric) if other_metric else (metric,)
        if any(name not in coverage for name in names):
            raise ValueError("The selected metric has no reported years.")
        end = min(coverage[name][1] for name in names)
        start = end if kind == "proportion" else max(coverage[name][0] for name in names)
    if type(start) is not int or type(end) is not int or not 1000 <= start <= end <= 9999:
        raise ValueError("Choose a valid year or an overlapping range of years in chronological order.")
    if (kind == "proportion" and start != end) or (start == end and kind not in ("proportion", "comparison")):
        raise ValueError("A proportion uses one year. A multi-year analysis needs two different years.")
    return Query(metric, start, end, kind, other_metric, place, other_place)


_PERIOD = r"\d{4}(?:[–-](?:\d{4}|\d{2}))?"


def fiscal_start(period: str) -> int:
    parts = re.split("[–-]", period)
    year = int(parts[0])
    if len(parts) == 2 and str(year + 1)[-len(parts[1]):] != parts[1]:
        raise ValueError("A fiscal year spans consecutive years, for example 2024–2025.")
    return year


def parse_question(question: str, metrics: tuple[str, ...],
                   coverage: Mapping[str, tuple[int, int]] | None = None) -> Query:
    names = "|".join(re.escape(metric) for metric in metrics)
    request = " ".join(question.casefold().split()).strip("“”\".?!")
    aliases = {name: name for name in metrics}
    for metric, alternatives in [
        ("falls rate", ("falls", "falls rates", "fall rate", FALLS.casefold(), "residents fell", "residents who fell")),
        ("antipsychotic use rate", ("antipsychotic use", ANTIPSYCHOTICS.casefold())),
    ]:
        if metric in metrics:
            for alias in alternatives:
                aliases.setdefault(alias, metric)
    spellings = "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
    request = re.sub(rf"(?<!\w)(?:{spellings})(?!\w)", lambda m: aliases[m[0]], request)
    request = re.sub(r"^(?:(?:can you |please )?(?:show(?: me)?|give me|plot|graph|draw|visualize|explain)|"
                     r"what is|what was) (?:the )?", "", request)
    request = re.sub(r"^(?:a |the )?(?:graph|chart|visualization) (?:of|showing) (?:the )?", "", request)
    request = re.sub(r"^what (proportion|percentage|percent) of ", "proportion of ", request)
    request = request.removeprefix("is there a ").removeprefix("annual ")
    span = re.search(rf" (?:from ({_PERIOD}) (?:to|through) ({_PERIOD})|"
                     rf"between ({_PERIOD}) and ({_PERIOD}))$", request)
    start = end = None
    if span:
        start, end = fiscal_start(span[1] or span[3]), fiscal_start(span[2] or span[4])
        request = request[:span.start()]
    over_time = request.endswith(" over time")
    request = request.removesuffix(" over time")
    if request in metrics and (span or over_time):
        return make_query(request, start, end, "trend", metrics, coverage=coverage)

    pair = re.fullmatch(rf"(?:(?:relationship|association|correlation) (?:of|between) |"
                        rf"(?:a )?scatter\s?plot (?:of )?)(?:the )?({names}) "
                        rf"(?:and|vs\.?|versus|against) (?:the )?({names})", request)
    if pair:
        return make_query(pair[1], start, end, "relationship", metrics, pair[2], coverage)
    single = re.fullmatch(rf"(?:(?:proportion|percentage) (?:in|for|of) (?:the )?)?({names}) "
                          rf"(?:in|for) (?:fiscal year )?({_PERIOD})", request)
    if single and span is None:
        year = fiscal_start(single[2])
        return make_query(single[1], year, year, "proportion", metrics)
    latest = re.fullmatch(rf"latest (?:proportion for (?:the )?)?({names})", request)
    if latest and span is None:
        return make_query(latest[1], None, None, "proportion", metrics, coverage=coverage)
    match = re.fullmatch(
        rf"(?:(?P<metric>{names}) (?P<kind>trend|net change|variation)|"
        rf"(?P<which>trend|net change|variation|variability) (?:in|for|of) (?:the )?(?P<name>{names}))", request,
    )
    if match:
        kind = match["kind"] or match["which"]
        return make_query(match["metric"] or match["name"], start, end,
                          "variation" if kind == "variability" else kind, metrics, coverage=coverage)
    change = re.fullmatch(rf"how (?:has|did) (?:the )?({names}) (?:change|changed)", request)
    if change:
        return make_query(change[1], start, end, "trend", metrics, coverage=coverage)
    random = re.fullmatch(rf"does (?:the )?({names}) (?:look|appear) random", request)
    if random:
        return make_query(random[1], start, end, "variation", metrics, coverage=coverage)
    raise ValueError(f"Try 'Show the {metrics[0]} trend from 2021 to 2024' or "
                     f"'What was the {metrics[0]} in 2024?' Available metrics: {', '.join(metrics)}.")


@dataclass(frozen=True)
class Feedback:
    verdict: Literal["accept", "request_annual", "insufficient"]
    reason: str


def annual_pattern(points: tuple[Observation, ...]) -> str:
    pairs = tuple(zip(points, points[1:]))
    rising = any(b.rate > a.rate for a, b in pairs)
    falling = any(b.rate < a.rate for a, b in pairs)
    if rising and falling:
        return "changed direction"
    if not (rising or falling):
        return "was flat"
    direction = "rose" if rising else "fell"
    if any(b.rate == a.rate for a, b in pairs):
        return f"{direction} with a flat interval"
    return f"{direction} every year"


def evaluate(query: Query, evidence: Evidence, can_retry: bool) -> Feedback:
    points = evidence.points
    def period(year: int) -> str:
        return f"{year}–{year + 1}" if query.place else str(year)

    if query.kind == "proportion":
        if evidence.scope == "single" and len(points) == 1 and points[0].year == query.start:
            return Feedback("accept", "The cited percentage covers the requested year.")
        return Feedback("insufficient", f"No reported percentage was found for {period(query.start)}.")
    if query.kind in ("relationship", "comparison", "variation"):
        if (evidence.scope != "annual"
                or tuple(p.year for p in points) != tuple(range(query.start, query.end + 1))):
            return Feedback("insufficient", "The requested metrics need reported observations for every common year.")
        if query.other_metric and any(p.other_rate is None for p in points):
            return Feedback("insufficient", "A year is missing its second metric.")
        return Feedback("accept", "The observations cover the interval and share the requested years.")
    if not points or points[0].year != query.start or points[-1].year != query.end:
        reported = {point.year for point in points}
        missing = [period(year) for year in dict.fromkeys((query.start, query.end)) if year not in reported]
        if missing:
            return Feedback("insufficient", f"No rate was reported for {' or '.join(missing)}, so I can’t calculate the requested change.")
        return Feedback("insufficient", "The observations do not span the requested interval in chronological order.")
    if evidence.change != points[-1].rate - points[0].rate:
        return Feedback("insufficient", "The reported change disagrees with the cited rates.")
    if query.kind == "trend" and tuple(p.year for p in points) != tuple(range(query.start, query.end + 1)):
        if evidence.scope == "endpoints" and can_retry:
            return Feedback("request_annual", "Endpoints establish net change. Retrieve every year to check the path.")
        if evidence.scope == "annual":
            return Feedback("insufficient", "The annual series has missing years within the requested interval.")
        return Feedback("insufficient", "The query budget ended before the annual series could be checked.")
    if query.kind == "trend" and evidence.annual_pattern != annual_pattern(points):
        return Feedback("insufficient", "The reported annual pattern disagrees with the cited rates.")
    return Feedback("accept", "The cited observations cover the request and support the endpoint change.")


def render(query: Query, evidence: Evidence) -> str:
    points = evidence.points
    interval = (str(points[0].period or points[0].year) if len(points) == 1 else
                f"{points[0].period} to {points[-1].period}" if points[0].period
                else f"{query.start}–{query.end}")
    location = f"{query.place.name} — " if query.place and not query.other_place else ""
    if query.kind in ("relationship", "comparison"):
        labels = query.labels()
        names = f"{labels[0]} and {labels[1]}"
        context = f"{query.metric.capitalize()} in {names}" if query.other_place else names
        summary = f"{context}, {interval}. "
        if query.kind == "comparison":
            if len(points) == 1:
                summary += f"{labels[0]} was {points[0].rate}% and {labels[1]} was {points[0].other_rate}%."
            else:
                summary += (f"{labels[0]} went from {points[0].rate}% to {points[-1].rate}%. "
                            f"{labels[1]} went from {points[0].other_rate}% to {points[-1].other_rate}%.")
        elif len(points) > 2:
            try:
                r = correlation([float(p.rate) for p in points], [float(p.other_rate) for p in points])
                summary += f"Across {len(points)} paired annual rates, Pearson r = {r:.2f}."
            except StatisticsError:
                summary += "At least one rate was constant, so Pearson correlation is undefined."
        else:
            summary += "Only two annual pairs are available to describe the association."
        observed = ", ".join(f"{p.period or p.year} ({p.rate}%, {p.other_rate}%)" for p in points)
        sources = "\n".join(dict.fromkeys(s for s in (evidence.source, evidence.other_source) if s))
        note = f"\n{evidence.benchmark_note}" if evidence.benchmark_note else ""
        return f"{location}{summary}{note}\nPaired evidence ({labels[0]}, {labels[1]}): {observed}\nSource: {sources}"
    if query.kind == "proportion":
        summary = f"{query.metric.capitalize()} was {points[0].rate}% in {points[0].period or query.start}."
    elif query.kind == "variation":
        rates = [p.rate for p in points]
        summary = (f"{query.metric.capitalize()}, {interval}: the annual rates ranged from {min(rates)}% "
                   f"to {max(rates)}%. Establishing randomness would require a statistical model.")
    elif query.kind == "trend" and query.place:
        direction = "fell" if evidence.change < 0 else "rose"
        if evidence.change:
            summary = (f"The risk-adjusted rate for {query.metric} {direction} from {points[0].rate}% in "
                       f"{points[0].period} to {points[-1].rate}% in {points[-1].period}, "
                       f"a change of {evidence.change:+f} percentage points.")
        else:
            summary = (f"The risk-adjusted rate for {query.metric} was {points[0].rate}% in both "
                       f"{points[0].period} and {points[-1].period}.")
        if evidence.annual_pattern:
            summary += f" The annual rate {evidence.annual_pattern}."
    else:
        summary = (f"{query.metric.capitalize()}, {interval}: "
                   f"{points[0].rate}% to {points[-1].rate}% ({evidence.change:+f} percentage points).")
        if evidence.annual_pattern:
            summary += f" The annual rate {evidence.annual_pattern}."
    observations = ", ".join(f"{p.period or p.year} {p.rate}%" for p in points)
    source = f"\nSource: {evidence.source}" if evidence.source else ""
    if query.kind == "trend" and query.place and len(points) > 2:
        low = min(points, key=lambda p: p.rate)
        if low.rate < min(points[0].rate, points[-1].rate):
            summary += f" The lowest reported rate was {low.rate}% in {low.period}."
        if points[-1].rate == points[-2].rate:
            summary += f" The last two years were unchanged at {points[-1].rate}%."
    return location + summary + "\nEvidence: " + observations + source
