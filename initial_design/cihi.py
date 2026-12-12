"""Index the published CIHI rates at their original reporting levels."""
import re
from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from sys import intern
from zipfile import BadZipFile

from .name_search import NameSearch, words

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
SAMPLE_PATH = DATA_DIR / "synthetic_rates.csv"
LTC_DATASETS = {
    "with-hl": DATA_DIR / "cihi_ltc_with_hl.xlsx",
    "without-hl": DATA_DIR / "cihi_ltc_without_hl.xlsx",
}
COMPARISON_DIR = DATA_DIR.parent / "outputs" / "ltc-comparison"
FALLS = "Falls in the Last 30 Days in Long-Term Care"
ANTIPSYCHOTICS = "Potentially Inappropriate Use of Antipsychotics in Long-Term Care"
LTC_FILTERS = {
    "Measure type": "Indicator", "Main metric": "Yes", "Metric": "Risk-adjusted rate",
    "Unit of measure": "Percent", "Time scale": "Fiscal year",
}
BREAKDOWN_FILTERS = dict.fromkeys((
    "Indicator segment", "Segment value", "Breakdowns", "Breakdown value",
    "Level 2 breakdown", "Level 2 breakdown value", "Level 3 breakdown", "Level 3 breakdown value",
), "Not applicable")
NATIONAL_LTC_FILTERS = {
    "Place or organization": "Canada", "Reporting level": "National", **LTC_FILTERS, **BREAKDOWN_FILTERS,
}
METRIC_NAMES = {FALLS: "falls rate", ANTIPSYCHOTICS: "antipsychotic use rate"}


def default_data_path() -> Path:
    baseline = LTC_DATASETS["with-hl"]
    return baseline if baseline.exists() else SAMPLE_PATH


def add_data_arguments(parser: ArgumentParser) -> None:
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--dataset", choices=LTC_DATASETS, help="Use one of the two LTC comparison workbooks.")
    inputs.add_argument("--data", type=Path, help="Use a custom CIHI workbook or CSV, or a metric,year,rate CSV.")


def read_ltc_workbook(path: Path) -> tuple[list[str], list[tuple[str, ...]]]:
    """Read the headers and records from the province tabs of an LTC workbook."""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError) as error:
        raise ValueError(f"{path.name} is not a readable Excel workbook.") from error
    header = []
    records = []
    try:
        for sheet in workbook.worksheets:
            if sheet.title == "Overview":
                continue
            heading = sheet.iter_rows(min_row=6, max_row=6, min_col=2, values_only=True)
            labels = list(next(heading, ()))
            heading.close()
            if not labels or any(not isinstance(label, str) or not label for label in labels):
                raise ValueError(f"Expected CIHI column names on row 6 of {path.name}, sheet {sheet.title}.")
            if not header:
                header = labels
            if labels != header:
                raise ValueError(f"Column names differ in {path.name}, sheet {sheet.title}.")
            rows = sheet.iter_rows(min_row=7, min_col=2, max_col=len(header) + 1, values_only=True)
            records.extend(tuple(workbook_text(value) for value in row) for row in rows)
    finally:
        workbook.close()
    if not records:
        raise ValueError(f"{path.name} needs at least one CIHI observation.")
    return header, records


def workbook_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == time():
        return value.date().isoformat()
    return intern(str(value))


@dataclass(frozen=True)
class Place:
    name: str
    level: str
    province: str = ""


Series = dict[str, dict[int, Decimal]]


def read_ltc_rates(rows, header: list[str], path: Path, *, facility_workbook: bool = False):
    columns = {name: i for i, name in enumerate(header)}
    filters = LTC_FILTERS | BREAKDOWN_FILTERS
    required = {"Indicator", "Time frame", "Metric value", "Place or organization", "Reporting level", *LTC_FILTERS}
    required.update({"Province/territory"} if facility_workbook else BREAKDOWN_FILTERS)
    missing = required.difference(columns)
    if missing:
        raise ValueError(f"{path.name} is missing CIHI columns: {', '.join(sorted(missing))}.")
    locations: dict[Place, Series] = {}
    titles: dict[str, str] = {}
    comparisons: dict[tuple[Place, str, int], str] = {}
    comparison_column = columns.get("Performance comparison")
    active_filters = [(columns[name], value) for name, value in filters.items() if name in columns]
    seen = {}
    levels = {"National", "Province/territory", "Health region", "Corporation", "Facility"}
    for record, row in enumerate(rows, 1):
        if len(row) != len(header):
            raise ValueError(f"Unexpected column count in {path.name}, record {record}.")
        indicator = row[columns["Indicator"]]
        if "long-term care" not in indicator.casefold():
            continue
        if any(row[i] != value for i, value in active_filters):
            continue
        level, name = row[columns["Reporting level"]], row[columns["Place or organization"]]
        if level not in levels or (level == "National" and name != "Canada"):
            continue
        province = row[columns["Province/territory"]] if "Province/territory" in columns else ""
        place = Place(name, level, province if province != "-" else "")
        period = row[columns["Time frame"]]
        years = re.fullmatch(r"(\d{4})[–-](\d{4})", period)
        if not years or int(years[2]) != int(years[1]) + 1:
            raise ValueError(f"Invalid fiscal year {period!r} in {path.name}, record {record}.")
        year = int(years[1])
        metric = METRIC_NAMES.get(indicator, indicator.casefold())
        key = (place, metric, year)
        if key in seen:
            if tuple(row) != seen[key]:
                raise ValueError(f"Conflicting CIHI records for {name}, {indicator}, {period}.")
            continue
        # The export repeats entire records. Intern the repeated column values for large files.
        seen[key] = tuple(map(intern, row))
        titles[metric] = indicator
        rates = locations.setdefault(place, {}).setdefault(metric, {})
        raw = row[columns["Metric value"]].strip()
        if raw.casefold() in {"", "-", "suppressed", "not available", "not applicable"}:
            continue
        try:
            rate = Decimal(raw)
        except InvalidOperation:
            raise ValueError(f"Invalid percentage {raw!r} in {path.name}, record {record}.") from None
        if not rate.is_finite() or not 0 <= rate <= 100:
            raise ValueError(f"Invalid percentage {raw!r} in {path.name}, record {record}.")
        rates[year] = rate
        if comparison_column is not None and row[comparison_column].strip():
            comparisons[key] = row[comparison_column].strip()
    return locations, titles, comparisons


PROVINCES = {
    "Alberta": "AB", "British Columbia": "BC", "Manitoba": "MB", "New Brunswick": "NB",
    "Newfoundland and Labrador": "NL", "Nova Scotia": "NS", "Ontario": "ON", "Prince Edward Island": "PE",
    "Quebec": "QC", "Saskatchewan": "SK", "Yukon": "YT", "Northwest Territories": "NT", "Nunavut": "NU",
}
HOME_REFERENCE = re.compile(r"\b(for us|at our (?:ltc )?(?:home|facility)|(?:our|my|this) (?:home|facility)(?:'s)?|our residents)\b", re.I)


class Places:
    def __init__(self, places):
        self.all = tuple(places)
        self.national = next((p for p in self.all if p.level == "National"), None)
        self.aliases: dict[str, set[Place]] = {}
        for place in self.all:
            base = re.sub(r"\s*\([^()]+\)$", "", place.name).strip()
            aliases = {place.name, base}
            if place.level == "Facility" and " — " in base:
                aliases.add(base.rsplit(" — ", 1)[1])
            if place.level == "National":
                aliases.update(("national", "nationally", "nationwide", "Canadian", "Canada-wide",
                                "national average", "national rate", "national benchmark", "Canadian average"))
            for alias in aliases:
                self.aliases.setdefault(words(alias), set()).add(place)
        self.search = NameSearch(self.aliases, min_letters=6)

    def match(self, question: str) -> list[Place]:
        """Find published place names, allowing an enclosing province to qualify a facility."""
        text = f" {words(question)} "
        provinces = {name for name, code in PROVINCES.items()
                     if f" {words(name)} " in text or re.search(rf"\b{code}\b", question)}
        matches = [(alias, places) for alias, places in self.aliases.items() if f" {alias} " in text]
        # A name embedded in a longer name (e.g. an operator or zone) is not another request.
        matched = {p for alias, places in matches
                   if not any(f" {alias} " in f" {other} " for other, _ in matches if alias != other)
                   for p in places}
        for province in provinces:
            candidates = {p for p in self.all if p.level == "Province/territory" and p.name == province}
            if not candidates and not any(p.province == province for p in matched):
                raise ValueError(f"The export has no long-term care series for {province}. Which reporting area should I use?")
            matched.update(candidates)
        if provinces:
            local = {p for p in matched if p.level not in ("National", "Province/territory")}
            if local:
                in_province = {p for p in local if p.province in provinces or not p.province}
                if not in_province:
                    raise ValueError("The named organization and province do not match. Which home or reporting area do you mean?")
                matched -= local - in_province
                if not re.search(r"\b(?:versus|vs\.?|compare[ds]? (?:with|to)|comparison with)\b", question, re.I):
                    matched -= {p for p in matched if p.level == "Province/territory" and
                                any(loc.province == p.name for loc in in_province)}
        return sorted(matched, key=lambda p: (p.name, p.province, p.level))

    def select(self, question: str) -> Place:
        matches = self.match(question)
        local = any(p.level == "Facility" for p in matches)
        if not local and (HOME_REFERENCE.search(question) or re.search(r"\bat (?:the )?(?!home\b|least\b|most\b|any\b)[\w'-]+ (?:[\w'-]+ ){0,4}(?:home|lodge|manor|centre|center)\b", question, re.I)):
            raise ValueError("Which long-term care home do you mean? Its name and province will help locate its figures.")
        if len(matches) > 1:
            raise ValueError("Which reporting place should I use? I found " + ", ".join(p.name for p in matches[:5]) + ".")
        if matches:
            return matches[0]
        if self.national:
            return self.national
        raise ValueError("Which reporting place should I use? This export has no national long-term care series.")
