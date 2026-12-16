"""Compare reported facility trajectories. No inference about individual residents."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import mean

from .analysis_tools import peer_population
from .home_reports import DIRECTIONS
from .questions import fiscal, fiscal_window, selected_years


def label(metric):
    return metric.removesuffix(" in long-term care").capitalize()


def reporting_years(table, metrics, question, year=None, start=None, end=None):
    available = sorted({y for home, series in table.locations.items() if home.level == "Facility"
                        for metric in metrics for y in series.get(metric, {})})
    if not available:
        raise ValueError("No reported years for those indicators.")
    if year is not None and (start is not None or end is not None):
        raise ValueError("Choose year or start and end, not both.")
    if year is not None:
        start = end = year
    selected = None
    if start is None and end is None:
        selected = selected_years(question, available)
        start, end = selected[0], selected[-1]
    start = available[0] if start is None else start
    end = available[-1] if end is None else end
    if not 1000 <= start <= end <= 9998:
        raise ValueError("Choose a chronological range of fiscal start years.")
    years = selected or tuple(range(start, end + 1))
    if not set(available).intersection(years):
        raise ValueError(f"Choose fiscal start years within {available[0]}–{available[-1]}. "
                         "If the reader specified an unavailable period, explain that gap.")
    return years


def tail_probability(probabilities, observed):
    """Exact probability of at least observed extreme years under independent reassignment."""
    mass = [1.]
    for chance in probabilities:
        # Append a year. Each old count can stay put or increase by one.
        updated = [0.] * (len(mass) + 1)
        for count, weight in enumerate(mass):
            updated[count] += weight * (1 - chance)
            updated[count + 1] += weight * chance
        mass = updated
    return min(1., sum(mass[observed:]))


def holm(p_values):
    """Step-down family-wise adjustment across all tested facility/measure pairs."""
    adjusted = {}
    bound = 0.
    for index, key in enumerate(sorted(p_values, key=p_values.get)):
        bound = max(bound, (len(p_values) - index) * p_values[key])
        adjusted[key] = min(1., bound)
    return adjusted


@dataclass
class Profile:
    name: str
    province: str
    metric: str
    annual: dict
    gaps: list
    extreme: int
    eligible: int
    p: float | None = None
    adjusted: float | None = None

    @property
    def flagged(self):
        return self.adjusted is not None and self.adjusted <= .05


@dataclass
class PeerAnalysis:
    years: tuple
    metrics: tuple
    scope: str
    direction: str
    source: str
    rows: list
    profiles: list
    complete: list
    summary: str
    evidence: str
    limitations: list
    conclusion: dict
    unavailable_years: tuple = ()

    def brief(self):
        return {"peer_population": True, "source": self.source, "scope": self.scope,
                "years": self.years, "unavailable_years": self.unavailable_years,
                "metrics": self.metrics, "direction": self.direction,
                "summary": self.summary, "limitations": self.limitations,
                "tested_pairs": sum(p.p is not None for p in self.profiles),
                "flagged_pairs": sum(p.flagged for p in self.profiles),
                "comparisons": len(self.rows), "complete_sites": len(self.complete)}


def analyze_peers(table, metrics, years, scope="province", direction="worse", provinces=()):
    """Build annual comparisons first. Screen each measure separately before ranking sites."""
    if direction not in ("worse", "better") or scope not in ("province", "all"):
        raise ValueError("Select worse or better and province or all.")
    targets = [h for h in table.locations if h.level == "Facility" and (not provinces or h.province in provinces)]
    if set(provinces) - {h.province for h in targets}:
        raise ValueError("Some selected provinces have no reporting facilities. Check the available jurisdictions.")
    rows, series = [], defaultdict(dict)
    requested = years
    covered = []
    for year in requested:
        if not any(year in table.locations[h].get(m, {}) for h in targets for m in metrics):
            continue
        _, annual, _, _ = peer_population(table.locations, metrics, year, scope, allow_empty=True)
        groups = defaultdict(list)
        for row in annual:
            groups[row["Cohort"], row["Indicator"]].append(row)
            series[row["Place or organization"], row["Province"], row["Indicator"]][year] = row
        for (_, metric), cohort in groups.items():
            # Signed gap is positive in the requested direction. Keep the raw difference too.
            sign = 1 if (DIRECTIONS[metric] == "Lower") == (direction == "worse") else -1
            for row in cohort:
                row["Gap"] = str(sign * Decimal(row["Difference (pp)"]))
            if len(cohort) < 10:
                continue
            rates = sorted((sign * Decimal(row["Metric value"]) for row in cohort), reverse=True)
            cutoff = rates[len(cohort) // 10 - 1]
            # Include the entire tie at the threshold. Use the actual fraction, never a fixed .10.
            hits = [sign * Decimal(row["Metric value"]) >= cutoff and Decimal(row["Gap"]) > 0
                    for row in cohort]
            chance = sum(hits) / len(cohort)
            for row, hit in zip(cohort, hits):
                row["Extreme"] = hit
                row["Tail share"] = chance
        # Filtering the target sites must not shrink a workbook-wide reference cohort.
        selected = [row for row in annual if not provinces or row["Province"] in provinces]
        if selected:
            rows.extend(selected)
            covered.append(year)
    if not rows:
        raise ValueError("No home had another reporting peer for those indicators and years.")

    years = tuple(covered)
    profiles, raw, by_site = [], {}, defaultdict(list)
    for home in targets:
        for metric in metrics:
            key = home.name, home.province, metric
            annual = series.get(key, {})
            gaps = [Decimal(row["Gap"]) for row in annual.values()]
            chances = [row["Tail share"] for row in annual.values() if "Tail share" in row]
            count = sum(row.get("Extreme", False) for row in annual.values())
            profile = Profile(*key, annual, gaps, count, len(chances))
            if len(chances) >= 3:
                profile.p = raw[key] = tail_probability(chances, count)
            profiles.append(profile)
            by_site[home].append(profile)
    adjusted = holm(raw)
    for profile in profiles:
        profile.adjusted = adjusted.get((profile.name, profile.province, profile.metric))

    # The smallest gap is the one the home sustained on EVERY measure in EVERY year.
    # This criterion cannot hide one good outcome behind a poor one on another measure.
    complete = [(min(gap for p in items for gap in p.gaps), home, items)
                for home, items in by_site.items() if all(len(p.gaps) == len(years) for p in items)]
    complete.sort(key=lambda item: (-item[0], item[1].name, item[1].province))
    analysis = describe_results(table, metrics, years, scope, direction, profiles, by_site, complete, rows, len(raw), provinces)
    analysis.unavailable_years = tuple(y for y in requested if y not in years)
    if analysis.unavailable_years:
        note = (f"No peer comparisons were available in {fiscal_window(analysis.unavailable_years)}. "
                f"The analysis covers only {fiscal_window(years)}.")
        analysis.summary = note + "\n\n" + analysis.summary
        analysis.limitations.insert(0, note)
    return analysis


def describe_results(table, metrics, years, scope, direction, profiles, by_site, complete, rows, tests, provinces):
    """Keep the managerial interpretation tied to the same rows used by the chart and report."""
    scope_label = "same province or territory" if scope == "province" else "whole workbook"
    window = fiscal_window(years)
    flagged = sorted((p for p in profiles if p.flagged), key=lambda p: (p.adjusted, -mean(p.gaps), p.name))
    flagged_sites = {k for k, items in by_site.items() if any(p.flagged for p in items)}
    joint = sorted(k.name for k, items in by_site.items() if all(p.flagged for p in items))
    persistent = sum(gap > 0 for gap, _, _ in complete)
    qualifier = "all measures" if len(metrics) > 1 else "the measure"
    test_note = ("This screen tests repeated extreme ranks. It assumes homes could exchange ranks within each "
                 "cohort and that years are independent under the null. Overlapping residents, site size and "
                 "reporting practices can affect ranks. It does not establish a difference in underlying resident risk.")
    limits = [test_note, "A comparison needs another reporting home. Missing or suppressed rates stay missing. "
              "The joint ranking requires complete history and can exclude homes with sparse reporting."]
    lines = []
    tail = "worst" if direction == "worse" else "best"
    tested_sites = sum(any(p.p is not None for p in items) for items in by_site.values())
    if flagged:
        names = joint or list(dict.fromkeys(p.name for p in flagged))
        lines.append(f"{len(flagged_sites):,} of {tested_sites:,} tested homes were flagged for repeatedly ranking "
                     f"in the {tail} 10% of their peers on at least one measure from {window}. "
                     "These patterns warrant review. The screen cannot establish care quality.")
        if len(metrics) > 1 and joint:
            lines.append(f"{len(joint)} met the screening threshold on every measure — "
                         + ", ".join(joint[:5]) + (" and others." if len(joint) > 5 else "."))
        else:
            lines.append("Homes flagged include " + ", ".join(names[:3]) + ".")
    elif tests:
        lines.append(f"No home met the adjusted threshold for repeatedly ranking in the {tail} 10% in {window}.")
    else:
        lines.append(f"For {window}, there are too few eligible years or peers to test repeated extremes. "
                     "This does not establish that homes perform equally.")
    targets = " for homes in " + ", ".join(provinces) if provinces else ""
    lines.append(f"Each rate{targets} is compared with other reporting homes in the {scope_label} in the same year.")
    if complete:
        gap = complete[0][0]
        lines.append(f"{persistent:,} of {len(complete):,} homes with complete comparisons were {direction} than "
                     f"their peer median on {qualifier} in every selected year.")
        if gap > 0:
            tied = [home.name for value, home, _ in complete if value == gap]
            leaders = ", ".join(tied[:3]) + (f" and {len(tied)-3} tied homes" if len(tied) > 3 else "")
            criterion = "largest sustained gap" if len(years) > 1 else "largest minimum gap"
            lines.append(f"{leaders} had the {criterion}. Every comparison was at least "
                         f"{gap:g} percentage points {direction} than the peer median.")
            if len(years) > 1 and len(metrics) <= 3:
                _, site, items = complete[0]
                latest = [f"{label(p.metric).lower()} {p.annual[years[-1]]['Metric value']}% vs "
                          f"{p.annual[years[-1]]['Peer median']}%" for p in items]
                lines.append(f"In {fiscal(years[-1])}, {site.name} reported " + " and ".join(latest)
                             + " against its peer medians.")
    else:
        lines.append("No home had comparisons across every selected measure and year. Review measures separately.")
    details = []
    for metric in metrics:
        full = [p for p in profiles if p.metric == metric and len(p.gaps) == len(years)]
        candidates = full or [p for p in profiles if p.metric == metric and p.gaps]
        if not candidates:
            details.append(f"{label(metric)} had no comparable rates.")
            continue
        leader = max(candidates, key=lambda p: (mean(p.gaps), len(p.gaps)))
        change = mean(leader.gaps)
        flagged_metric = [p for p in flagged if p.metric == metric]
        sign = "above" if (DIRECTIONS[metric] == "Lower") == (direction == "worse") else "below"
        headline = f"{label(metric)} — "
        if change > 0:
            headline += (f"{leader.name} averaged {change:.2f} percentage points {sign} "
                         f"the peer median over {len(leader.gaps)} year{'s' if len(leader.gaps) != 1 else ''}"
                         + (", the largest mean gap among complete histories. " if full else " (incomplete history). "))
        if flagged_metric:
            example = flagged_metric[0]
            headline += (f"{len(flagged_metric)} homes were flagged, including {example.name} "
                         f"({example.extreme}/{example.eligible} extreme years, adjusted p = {example.adjusted:.4g}).")
        elif tests:
            headline += "No flags for this measure."
        elif change <= 0:
            headline += "No mean gap in the requested direction."
        details.append(headline.strip())
    lines.extend(details[:3])
    if tests:
        lines.append(f"The screen tested {tests:,} home and measure pairs for repeated appearances in the "
                     f"{tail} 10% (Holm-adjusted p ≤ 0.05). "
                     "It assumes independent annual rankings under the null. Treat flags as leads for review.")
    if len(years) >= 2 and complete:
        reversals = [home for _, home, items in complete if all(p.gaps[0] > 0 and p.gaps[-1] <= 0 for p in items)]
        if reversals:
            lines.append(f"{len(reversals):,} homes, including {reversals[0].name}, started {direction} than peers "
                         "on every measure but ended at or on the other side of the median on every measure.")
    lines.append("Review the flagged histories alongside changes in assessment coverage and reporting "
                 "before attributing a gap to care." if flagged else
                 "Review assessment coverage and reporting changes before attributing a gap to care.")
    evidence = [f"CIHI risk-adjusted rates from {table.filename}. Each comparison uses other reporting homes "
                f"in the {scope_label} for that measure and year. A positive oriented gap means {direction}."]
    if complete:
        _, home, items = complete[0]
        evidence.append(f"{home.name} · rate vs peer median")
        for p in items:
            evidence.append(label(p.metric) + " — " + " · ".join(
                f"{fiscal(y)}  {r['Metric value']}% vs {r['Peer median']}% ({r['Peers']} peer{'s' if r['Peers'] != '1' else ''})"
                for y, r in p.annual.items()))
    evidence.extend(details[3:])
    evidence.append(f"{len(by_site)-len(complete):,} of {len(by_site):,} facility records lacked a complete comparison.")
    conclusion = {"value": f"{persistent:,} / {len(complete):,}" if complete else "—",
                  "caption": f"Homes consistently {direction} than the peer median on {qualifier} across {window}. "
                             f"Peers come from the {scope_label}. This count is descriptive."}
    return PeerAnalysis(years, metrics, scope, direction, table.filename, rows, profiles, complete,
                        "\n\n".join(lines), "\n".join(evidence), limits, conclusion)
