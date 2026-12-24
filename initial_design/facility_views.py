"""Choose the axes of a rate table from the reader's constraints and the active workbook."""
import re
from dataclasses import dataclass

from .cihi import HOME_REFERENCE, Place, words
from .home_reports import PeerScope, lookup_indicator_series, shared_years
from .questions import _HISTORY, _LATEST, _YEAR, fiscal_window, match_metrics, metric_terms, selected_years

# The question can pin an axis, or leave it open. Unknown facility names never
# default to every facility. The model handles requests outside a reported rate table.
_FOLLOW = re.compile(r"^(?:and\b|what about\b|how about\b|same\b|instead\b|now (?:show|for)\b|(?:in )?\d{4}|just\b|only\b)|\b(it|those|that home|that rate|this home|that period|same period)\b", re.I)
_PEERS = re.compile(r"\b(?:peers?|other (?:reporting |ltc )?(?:homes|facilities|sites)|others)\b", re.I)
_ALL_METRICS = re.compile(r"\b(?:all (?:the )?|every )(?:measures?|indicators?|rates?)\b", re.I)
_OVERVIEW = re.compile(r"\b(overview|profile|(?:out)?perform\w*|doing|quality of care|overall|dashboard|compare[ds]?|versus|vs)\b", re.I)
_SPECIAL = re.compile(
    r"\b(defin\w*|meaning|explain|how is .* calculated|why|caus\w*|correlat\w*|relationship|association|"
    r"forecast\w*|predict\w*|rank\w*|significan\w*|benchmark|confidence|average|mean|median|pooled|total|"
    r"standard deviation|variation|net change|endpoints?|data quality|by (?:age|sex|gender)|which year|"
    r"highest|lowest|how many residents|number of residents|raw (?:rows|data))\b", re.I)


@dataclass(frozen=True)
class FacilityView:
    homes: tuple[Place, ...]
    metrics: tuple[str, ...]
    years: tuple[int, ...]
    peer_scope: PeerScope | None = None

    def read(self, table):
        return lookup_indicator_series(self.homes, self.metrics, None, None, table, self.peer_scope,
                                       selected_years=self.years)

    def selectors(self):
        return {"places": [h.name for h in self.homes], "metrics": self.metrics,
                "fiscal_start_years": self.years, "peer_scope": self.peer_scope}

    def recap(self):
        """Keep the resolved axes available after a short follow-up such as 'And in 2022?'."""
        targets = " and ".join(h.name for h in self.homes)
        cohort = {"all": " against peers across Canada", "province": " against provincial peers", None: ""}
        if len(self.years) > 1 and self.years[-1] - self.years[0] + 1 == len(self.years):
            dates = f"from {self.years[0]} to {self.years[-1]}"
        else:
            dates = "in " + ", ".join(map(str, self.years))
        return f"Show {', '.join(self.metrics)} at {targets}{cohort[self.peer_scope]} {dates}"


def coverage_gap(table, homes, metrics, years, *, provinces=()):
    """Confirm an empty selection from indexed values, independent of model-proposed filters."""
    targets = homes or tuple(h for h in table.locations if h.level == "Facility"
                             and (not provinces or h.province in provinces))
    available = {y for h in targets for m in metrics for y in table.locations[h].get(m, {})}
    if available.intersection(years):
        return None  # Even a single observation is useful. Keep partial tables and their gaps.

    subject = " and ".join(h.name for h in homes) if homes else "reporting homes"
    if provinces:
        subject += " in " + " and ".join(provinces)
    labels = [m.removesuffix(" in long-term care") for m in metrics]
    measures = " or ".join(labels) if len(labels) <= 2 else f"the {len(labels)} selected indicators"
    summary = f"This workbook has no reported rates for {measures} at {subject} in {fiscal_window(years)}."
    if len(years) > 1:
        summary += " The data cannot show whether outcomes improved over that period."
    evidence = [f"Source: {table.filename}", f"Checked {subject} for {', '.join(labels)}."]
    if available:
        windows = {tuple(sorted(table.locations[h].get(m, {}))) for h in targets for m in metrics}
        qualifier = "Available fiscal years" if len(windows) == 1 else "Fiscal years with at least one selected rate"
        summary += f"\n\n{qualifier} · {fiscal_window(sorted(available))}."
        if homes and len(windows) > 1:
            for h in homes:
                for m, name in zip(metrics, labels):
                    dates = sorted(table.locations[h].get(m, {}))
                    evidence.append(f"{h.name} · {name} · {fiscal_window(dates) if dates else 'No reported rates'}")
    else:
        summary += "\n\nThis workbook has no reported values for that selection in any fiscal year."
    return summary, "\n".join(evidence)


def resolve_view(question, table, history=(), context=None, *, suggested_metrics=()):
    """Return a facility panel for ordinary rate questions. Leave specialized analyses to their tools."""
    if table.workbook_rows is None or not table.locations or _SPECIAL.search(question):
        return None
    metrics = tuple(table.titles)
    try:
        homes = tuple(p for p in table.places.match(question) if p.level == "Facility")
    except ValueError:
        return None
    names = tuple(match_metrics(question, metrics))
    period_text = question
    peer_text = question
    if (_FOLLOW.search(question.strip()) or HOME_REFERENCE.search(question)
            or (not homes and (_LATEST.search(question) or _HISTORY.search(question)) and not names)):
        previous = (context or {}).get("question") or next((
            turn.get("resolvedQuestion") or turn.get("question") for turn in reversed(history)
            if (turn.get("status", "accepted") in {"accepted", "partial"} or turn.get("route") == "coverage")
            and turn.get("question")), None)
        if previous:
            try:
                prior = tuple(p for p in table.places.match(previous) if p.level == "Facility")
            except ValueError:
                return None
            homes = homes or prior
            names = names or tuple(match_metrics(previous, metrics))
            if not (_YEAR.search(question) or _LATEST.search(question) or _HISTORY.search(question)):
                period_text = previous
            if not _PEERS.search(question) and _PEERS.search(previous):
                peer_text = previous
    if not homes:
        return None
    # More than one match for a single alias needs disambiguation.
    if len({words(h.name.split(" (")[0]) for h in homes}) < len(homes):
        return None
    if _ALL_METRICS.search(question) or (not names and _OVERVIEW.search(question)):
        names = metrics
    elif not names:
        # A model can map a paraphrase to a catalog measure. Its choice of a
        # single default year still cannot narrow an undated question.
        names = tuple(dict.fromkeys(suggested_metrics))
        if not names:
            return None
    elif re.search(r"\b(outcomes?|management|overview|related|indicators|measures)\b", question, re.I):
        # Expand a short topic such as "pain outcomes", preserving "worsened pain" as a specific measure.
        topic = words(question)
        aliases = metric_terms(metrics)
        pattern = r"\b(?:" + "|".join(map(re.escape, sorted(aliases, key=len, reverse=True))) + r")\b"
        terms = re.findall(pattern, topic)
        related = {m for m in metrics for term in terms if f" {term} " in f" {words(m)} "}
        names = tuple(dict.fromkeys((*names, *(m for m in metrics if m in related))))
    peer_scope = None
    if _PEERS.search(peer_text):
        if len(homes) != 1:
            return None
        peer_scope = "all" if re.search(r"\b(all reporting homes|nationally|across canada)\b", peer_text, re.I) else "province"
    # Use the workbook's reporting span, including fiscal years in which this home is missing.
    available = {y for h, data in table.locations.items() if h.level == "Facility"
                 for m in names for y in data.get(m, {})}
    if not available:
        # A published measure may have no numeric values, even though its rows
        # exist. Keep the requested measure so the gap can be reported.
        available = {year for data in table.locations.values() for series in data.values() for year in series}
        if not available:
            return None
    try:
        years = selected_years(period_text, available, shared_years(table, homes, names))
    except ValueError:
        return None
    return FacilityView(homes, names, years, peer_scope)
