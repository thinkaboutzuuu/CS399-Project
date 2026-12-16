"""Group and rank indexed facility observations before limiting the displayed rows."""
from collections import defaultdict
from decimal import Decimal
from statistics import mean, median
from typing import Literal

from .home_reports import DIRECTIONS, compare_rates

Grouping = Literal["place", "province", "all"]
Statistic = Literal["mean", "median", "min", "max", "count"]
Order = Literal["ascending", "descending", "favorable"]


def summarize_rates(locations, homes, metrics, year, group_by, statistic, order, limit, minimum, maximum):
    if not homes or not metrics:
        raise ValueError("Select at least one reporting facility and indicator.")
    if not 1 <= limit <= 100:
        raise ValueError("Choose a display limit from 1 to 100 groups per indicator.")
    if order == "favorable" and (statistic == "count" or any(m not in DIRECTIONS for m in metrics)):
        raise ValueError("Use ascending or descending when there is no favorable direction.")
    if any(bound is not None and not 0 <= bound <= 100 for bound in (minimum, maximum)):
        raise ValueError("Rate filters must be percentages from 0 to 100.")
    # Match the decimal precision used by the indexed workbook, including at inclusive bounds.
    minimum = Decimal(str(minimum)) if minimum is not None else None
    maximum = Decimal(str(maximum)) if maximum is not None else None
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("Minimum cannot exceed maximum.")
    if year is None:
        # Use one period across indicators. Never substitute an older rate for a missing home.
        years = [{y for home in homes for y in locations[home].get(metric, {})} for metric in metrics]
        common = set.intersection(*years)
        if not common:
            raise ValueError("No shared reporting year. Narrow the indicators or specify a year.")
        year = max(common)

    rows, coverage = [], {}
    common_groups = leaders = None
    for metric in metrics:
        groups = defaultdict(list)
        reported = 0
        for home in homes:
            value = locations[home].get(metric, {}).get(year)
            if value is None:
                continue
            reported += 1
            if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
                continue
            key = {"place": home.name, "province": home.province or "Unknown", "all": "All selected facilities"}[group_by]
            groups[key].append(value)

        # Sort the unrounded statistic. Use the group label as a stable tie breaker.
        aggregate = {"mean": mean, "median": median, "min": min, "max": max, "count": len}[statistic]
        scores = {label: aggregate(values) for label, values in groups.items()}
        descending = order == "descending" or (order == "favorable" and DIRECTIONS[metric] == "Higher")
        ordered = sorted(sorted(scores), key=scores.get, reverse=descending)
        # Intersect full sets before slicing. Otherwise alphabetical tie breaking changes the answer.
        first = {label for label in ordered if scores[label] == scores[ordered[0]]}
        leaders = first if leaders is None else leaders & first
        common_groups = set(scores) if common_groups is None else common_groups & scores.keys()
        selected = ordered[:limit]
        tied = sum(scores[label] == scores[selected[-1]] for label in ordered[limit:])
        coverage[metric] = {"reported": reported, "missing": len(homes) - reported,
                            "included": sum(map(len, groups.values())), "groups": len(groups),
                            "shown": len(selected), "additional_ties_at_cutoff": tied,
                            "order": "descending" if descending else "ascending"}
        coverage[metric].update(first_count=len(first), first_value=str(scores[ordered[0]]) if ordered else None)
        rank = 0
        for index, label in enumerate(selected):
            score = scores[label]
            if not index or score != scores[selected[index - 1]]:
                rank = index + 1
            group_column = {"place": "Place or organization", "province": "Province/territory", "all": "Group"}[group_by]
            value = str(round(score, 4)) if isinstance(score, Decimal) else str(score)
            rows.append({"Indicator": metric, "Time frame": f"{year}–{year + 1}", group_column: label,
                         "Rank": str(rank), statistic: value, "Homes": str(len(groups[label]))})
    if not rows:
        raise ValueError(f"No reported rates matched in {year}. Check the year, cohort and numeric bounds.")
    overlap = {"groups_with_all_measures": len(common_groups), "first_on_every_measure": sorted(leaders),
               "first_count": len(leaders)}
    return year, rows, coverage, overlap


def peer_population(locations, metrics, year, scope, *, allow_empty=False):
    """Compare each reporting facility with all other reporters in its cohort."""
    homes = [home for home in locations if home.level == "Facility"]
    if not metrics or not homes:
        raise ValueError("Select at least one indicator with reporting facilities.")
    if year is None:
        periods = [{y for home in homes for y in locations[home].get(m, {})} for m in metrics]
        year = max(set.intersection(*periods), default=None)
    if year is None:
        raise ValueError("No shared reporting year. Narrow the measures or select a fiscal start year.")

    coverage, rows = {}, []
    comparable, worse, better = [], [], []
    for metric in metrics:
        direction = DIRECTIONS.get(metric)
        if not direction:
            raise ValueError(f"No favorable direction is available for {metric}. Use analyze_rates for raw rates.")
        groups = defaultdict(list)
        for home in homes:
            value = locations[home].get(metric, {}).get(year)
            if value is not None and (scope == "all" or home.province):
                groups[home.province if scope == "province" else "all"].append((value, home))

        paired, less, more = set(), set(), set()
        for group, members in groups.items():
            if len(members) < 2:
                continue
            members.sort(key=lambda pair: (pair[0], pair[1].name))
            n = len(members) - 1
            for i, (value, home) in enumerate(members):
                # Index the remaining middle value(s) as if row i had been removed.
                lo, hi = (n - 1) // 2, n // 2
                reference = (members[lo + (lo >= i)][0] + members[hi + (hi >= i)][0]) / 2
                gap, outcome = compare_rates(value, reference, direction)
                paired.add(home)
                if outcome == "less favorable":
                    less.add(home)
                elif outcome == "more favorable":
                    more.add(home)
                rows.append({"Place or organization": home.name, "Province": home.province, "Indicator": metric,
                             "Time frame": f"{year}–{year + 1}", "Cohort": group, "Peers": str(n),
                             "Metric value": str(value), "Peer median": str(reference),
                             "Difference (pp)": str(gap), "Outcome": outcome})
        comparable.append(paired)
        worse.append(less)
        better.append(more)
        coverage[metric] = {"comparable": len(paired), "unavailable": len(homes) - len(paired),
                            "less_favorable": len(less), "more_favorable": len(more),
                            "equal": len(paired) - len(less) - len(more)}
    if not rows and not allow_empty:
        raise ValueError(f"No paired facility rates and peer medians for {year}. Check coverage and peer scope.")
    joint = {"comparable": len(set.intersection(*comparable)),
             "less_favorable": len(set.intersection(*worse)), "more_favorable": len(set.intersection(*better))}
    return year, rows, coverage, joint
