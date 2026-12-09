"""Read selected observations from the CIHI export in data/."""
import csv
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path


CIHI_PATH = Path(__file__).resolve().parents[2] / "data" / "cihi.csv"
FALLS = "Falls in the Last 30 Days in Long-Term Care"
ANTIPSYCHOTICS = "Potentially Inappropriate Use of Antipsychotics in Long-Term Care"
NATIONAL_LTC_FILTERS = {
    "Place or organization": "Canada", "Reporting level": "National",
    "Measure type": "Indicator", "Main metric": "Yes",
    "Metric": "Risk-adjusted rate", "Unit of measure": "Percent", "Time scale": "Fiscal year",
    "Indicator segment": "Not applicable", "Segment value": "Not applicable",
    "Breakdowns": "Not applicable", "Breakdown value": "Not applicable",
    "Level 2 breakdown": "Not applicable", "Level 2 breakdown value": "Not applicable",
    "Level 3 breakdown": "Not applicable", "Level 3 breakdown value": "Not applicable",
}


def matching_rows(path: Path, filters: Mapping[str, str]) -> Iterator[tuple[int, dict[str, str]]]:
    """Yield matching source records with their one-based data record number."""
    if not filters:
        raise ValueError("Choose at least one CIHI column to filter.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, [])
        required = {"Indicator", "Time frame", "Metric", "Metric value", *filters}
        missing = required.difference(header)
        if missing:
            raise ValueError(f"{path.name} is missing CIHI columns: {', '.join(sorted(missing))}.")
        first, *others = [(header.index(name), value) for name, value in filters.items()]
        index, value = first
        for number, fields in enumerate(reader, 1):
            if len(fields) != len(header):
                raise ValueError(f"Unexpected column count in {path.name}, record {number}.")
            if fields[index] == value and all(fields[i] == v for i, v in others):
                yield number, dict(zip(header, fields))


def national_ltc_rates(path: Path) -> dict[str, dict[int, Decimal]]:
    """National LTC risk-adjusted percentages, indexed by fiscal start year."""
    series: dict[str, dict[int, Decimal]] = {}
    seen = {}
    for number, row in matching_rows(path, NATIONAL_LTC_FILTERS):
        indicator = row["Indicator"]
        if "long-term care" not in indicator.casefold():
            continue
        period = row["Time frame"]
        years = re.fullmatch(r"(\d{4})[–-](\d{4})", period)
        if not years or int(years[2]) != int(years[1]) + 1:
            raise ValueError(f"Invalid fiscal year {period!r} in {path.name}, record {number}.")
        year = int(years[1])
        key = (indicator, year)
        if key in seen:
            if row != seen[key]:
                raise ValueError(f"Conflicting CIHI records for {indicator}, {period}.")
            continue
        seen[key] = row
        rates = series.setdefault(indicator, {})
        raw = row["Metric value"].strip()
        if raw.casefold() in {"", "-", "suppressed", "not available", "not applicable"}:
            continue
        try:
            rate = Decimal(raw)
        except InvalidOperation:
            raise ValueError(f"Invalid percentage {raw!r} in {path.name}, record {number}.") from None
        if not rate.is_finite() or not 0 <= rate <= 100:
            raise ValueError(f"Invalid percentage {raw!r} in {path.name}, record {number}.")
        rates[year] = rate
    return series
