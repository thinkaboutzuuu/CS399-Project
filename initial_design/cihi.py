"""Index the published CIHI rates at their original reporting levels."""
import csv
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from sys import intern

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CIHI_PATH = DATA_DIR / "cihi.csv"
SAMPLE_PATH = DATA_DIR / "synthetic_rates.csv"
FALLS = "Falls in the Last 30 Days in Long-Term Care"
ANTIPSYCHOTICS = "Potentially Inappropriate Use of Antipsychotics in Long-Term Care"
LTC_FILTERS = {
    "Measure type": "Indicator", "Main metric": "Yes", "Metric": "Risk-adjusted rate",
    "Unit of measure": "Percent", "Time scale": "Fiscal year",
    "Indicator segment": "Not applicable", "Segment value": "Not applicable",
    "Breakdowns": "Not applicable", "Breakdown value": "Not applicable",
    "Level 2 breakdown": "Not applicable", "Level 2 breakdown value": "Not applicable",
    "Level 3 breakdown": "Not applicable", "Level 3 breakdown value": "Not applicable",
}
NATIONAL_LTC_FILTERS = {"Place or organization": "Canada", "Reporting level": "National", **LTC_FILTERS}
METRIC_NAMES = {FALLS: "falls rate", ANTIPSYCHOTICS: "antipsychotic use rate"}


def default_data_path() -> Path:
    return CIHI_PATH if CIHI_PATH.exists() else SAMPLE_PATH


@dataclass(frozen=True)
class Place:
    name: str
    level: str
    province: str = ""


Series = dict[str, dict[int, Decimal]]


def read_ltc_rates(rows, header: list[str], path: Path) -> tuple[dict[Place, Series], dict[str, str]]:
    columns = {name: i for i, name in enumerate(header)}
    missing = {"Indicator", "Time frame", "Metric value", *NATIONAL_LTC_FILTERS}.difference(columns)
    if missing:
        raise ValueError(f"{path.name} is missing CIHI columns: {', '.join(sorted(missing))}.")
    locations: dict[Place, Series] = {}
    titles: dict[str, str] = {}
    filters = [(columns[name], value) for name, value in LTC_FILTERS.items()]
    seen = {}
    levels = {"National", "Province/territory", "Health region", "Corporation", "Facility"}
    for row in rows:
        if len(row) != len(header):
            raise ValueError(f"Unexpected column count in {path.name} on line {rows.line_num}.")
        indicator = row[columns["Indicator"]]
        if "long-term care" not in indicator.casefold():
            continue
        if any(row[i] != value for i, value in filters):
            continue
        level, name = row[columns["Reporting level"]], row[columns["Place or organization"]]
        if level not in levels or (level == "National" and name != "Canada"):
            continue
        province = row[columns["Province/territory"]] if "Province/territory" in columns else ""
        place = Place(name, level, province if province != "-" else "")
        period = row[columns["Time frame"]]
        years = re.fullmatch(r"(\d{4})[–-](\d{4})", period)
        if not years or int(years[2]) != int(years[1]) + 1:
            raise ValueError(f"Invalid fiscal year {period!r} in {path.name} on line {rows.line_num}.")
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
            raise ValueError(f"Invalid percentage {raw!r} in {path.name} on line {rows.line_num}.") from None
        if not rate.is_finite() or not 0 <= rate <= 100:
            raise ValueError(f"Invalid percentage {raw!r} in {path.name} on line {rows.line_num}.")
        rates[year] = rate
    return locations, titles


def words(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c))))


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
                aliases.update(("national", "nationally", "nationwide", "Canadian", "Canada-wide"))
            for alias in aliases:
                self.aliases.setdefault(words(alias), set()).add(place)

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
