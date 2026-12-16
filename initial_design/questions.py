"""Interpret common questions without a model, using the export's own place and indicator catalog."""
import re
from collections.abc import Mapping

from .cihi import PROVINCES, Place, Places, words
from .family import FUNCTION_PAIR, ExplanationRequest, explanation_request
from .trends import Query, fiscal_start, make_query


# Everyday terms for the published indicators. Match the longest overlapping term first.
_TERMS = {
    "experiencing pain": ("pain", "pain prevalence", "residents in pain"),
    "experiencing worsened pain": ("worsened pain", "worsening pain", "pain got worse", "pain worsened"),
    "falls rate": ("falls", "fall rate", "residents fell", "residents who fell", "falls in the last 30 days"),
    "antipsychotic use rate": ("antipsychotics", "antipsychotic use", "antipsychotic medication"),
    "improved physical functioning": ("improved function", "improved mobility"),
    "worsened physical functioning": ("worsened function", "worsened mobility"),
    "restraint use": ("restraints", "physical restraints"),
    "worsened depressive mood": ("depressive mood", "worsening mood"),
    "worsened pressure ulcer": ("pressure ulcers", "pressure sores", "pressure ulcer"),
    "new long-term care residents who potentially could have been cared for at home": ("cared for at home",),
}


def metric_terms(metrics: tuple[str, ...]) -> dict[str, str]:
    aliases = {}
    for metric in metrics:
        short = metric.removesuffix(" in long-term care")
        for term in (metric, short, *_TERMS.get(short, ())):
            aliases[words(term)] = metric
    return aliases


def match_metrics(question: str, metrics: tuple[str, ...]) -> list[str]:
    if not metrics:
        return []
    text = words(question)
    text = re.sub(r"\b(improved|worsened) and (improved|worsened) (physical functioning|mobility|function)\b",
                  r"\1 \3 and \2 \3", text)
    aliases = metric_terms(metrics)
    pattern = r"\b(?:" + "|".join(re.escape(key) for key in sorted(aliases, key=len, reverse=True)) + r")\b"
    return list(dict.fromkeys(aliases[m[0]] for m in re.finditer(pattern, text)))


def check_place_phrasing(question: str, places: Places, metrics: tuple[str, ...]) -> None:
    """Keep an unmatched place in the question from silently becoming a Canada-wide lookup."""
    text = f" {words(question)} "
    aliases = set(places.aliases) | set(metric_terms(metrics))
    aliases.update(abbr.lower() for abbr in PROVINCES.values() if re.search(rf"\b{abbr}\b", question))
    for alias in sorted(aliases, key=len, reverse=True):
        if f" {alias} " in text:
            text = text.replace(f" {alias} ", " matched ")
    text = re.sub(r"\b(?:in|at) the (?:city|region|province|territory) of ", "in ", text)
    qualifiers = {"matched", "long", "ltc", "the", "a", "an", "any", "all", "our", "this", "that", "each",
                  "every", "recent", "fiscal", "calendar", "care", "canadian", "rates", "rate", "least", "most"}
    for m in re.finditer(r"\b(?:in|at|across|within|residents of)\s+([a-z]+)\b", text):
        if m[1] not in qualifiers:
            raise ValueError(f"Which reporting place do you mean by “{m[1]}”? Please give the published name of the province, region or home.")


_YEAR = re.compile(r"\b((?:19|20)\d{2})(?:\s*[-–—/]\s*(\d{4}|\d{2})\b)?")
_LATEST = re.compile(r"\b(latest|currently|current|right now|today|most recent|(?:this|last) (?:fiscal )?year|newest)\b", re.I)
_HISTORY = re.compile(r"\b(over time|histor\w*|trend\w*|years|since|each year|every year|year.by.year|year.over.year|change\w*|compared? (?:with|to) last year)\b", re.I)
NATIONAL_BENCHMARK = re.compile(r"\b(?:national|Canadian) (?:average|rate|benchmark)\b", re.I)


def periods(question: str, bounds: tuple[int, int], kind: str) -> tuple[int, int]:
    first, last = bounds
    years = []
    for m in _YEAR.finditer(question):
        year = int(m[1])
        years.append(year)
        if m[2] and str(year + 1)[-len(m[2]):] != m[2]:
            if len(m[2]) != 4:
                fiscal_start(f"{year}-{m[2]}")
            years.append(int(m[2]))
    if len(years) > 2:
        raise ValueError("Which range of fiscal years should I use?")
    if len(years) == 2:
        return tuple(years)
    if years:
        if re.search(r"\b(since|starting (?:in|from)|onwards|onward)\b", question, re.I):
            return years[0], last
        if re.search(r"\b(until|through|up to)\b", question, re.I):
            return first, years[0]
        return years[0], years[0]
    recent = re.search(r"\b(?:past|last|latest|most recent)\s+(\d+|two|three|four|five)\s+(?:fiscal\s+)?years\b", question, re.I)
    if recent:
        n = {"two": 2, "three": 3, "four": 4, "five": 5}.get(recent[1].lower())
        return last - (n if n is not None else int(recent[1])) + 1, last
    if kind == "proportion":
        return last, last
    if re.search(r"\b(?:last|latest|most recent|this) (?:fiscal )?year\b|\byear.over.year\b", question, re.I):
        return last - 1, last
    return first, last


def fiscal(year):
    return f"{year}–{year + 1}"


def fiscal_window(years):
    """List a discontinuous selection exactly, including any reporting gaps."""
    if len(years) == 1 or years[-1] - years[0] + 1 != len(years):
        return ", ".join(map(fiscal, years))
    return f"{fiscal(years[0])} through {fiscal(years[-1])}"


def selected_years(question, available, shared=()):
    """A fiscal label is one year. A list selects discrete years. A range includes its interior."""
    explicit = list(_YEAR.finditer(question))
    if len(explicit) > 1 and not re.search(r"\b(between|from|through|until|since|trend|over time)\b|\d\s+to\s+\d", question, re.I):
        return tuple(sorted({int(m[1]) for m in explicit}))
    if not explicit and _LATEST.search(question) and not _HISTORY.search(question):
        return (max(shared or available),)
    if not explicit and re.search(r"\bcompared? (?:with|to) last year\b", question, re.I):
        return tuple(range(min(available), max(available)+1))
    start, end = periods(question, (min(available), max(available)), "trend")
    # "Since" after the last report and "through" before the first report
    # have no overlap. Preserve the stated boundary for the coverage check.
    if start > end and len(explicit) == 1 and not explicit[0][2]:
        return (int(explicit[0][1]),)
    if not 1000 <= start <= end <= 9998:
        raise ValueError("Choose a chronological reporting range.")
    return tuple(range(start, end + 1))


def local_cihi_request(question: str, metrics: tuple[str, ...], places: Places,
                       coverage: Mapping[Place, dict[str, tuple[int, int]]]) -> Query | ExplanationRequest:
    text = words(question)
    matched = match_metrics(question, metrics)
    if not matched and re.search(r"\bphysical functioning\b", text):
        matched = [metric for metric in FUNCTION_PAIR if metric in metrics]
    function_pair = set(matched) == set(FUNCTION_PAIR)
    conceptual = bool(re.search(r"\b(why|how can|how could|how is it possible|same time|data wrong|both (?:go|went) up)\b", text))
    quantitative = re.search(r"\b(chart|graph|plot|trend|over time|changed|rate in|how (?:many|much)|percentage|percent|compare)\b|\b\d{4}\b", text)
    if re.search(r"\b(my|her|his|their) (mother|father|mom|dad|relative|family member)\b", text):
        return explanation_request(question, metrics) or ExplanationRequest(matched[0] if len(matched) == 1 else None, False)
    if not (function_pair or quantitative):
        explanation = explanation_request(question, metrics)
        if explanation:
            return explanation
        if len(matched) == 1 and re.search(r"\b(meaning|means?|explain|definition|defined)\b", text):
            return ExplanationRequest(matched[0], False)
    other_place = None
    try:
        selected = places.match(question)
        comparing_places = (len(selected) == 2 and len(matched) == 1 and
                            re.search(r"\b(compare\w*|comparison|versus|vs|and|side by side|different|higher|lower|above|below|better|worse|outperform\w*)\b", text))
        if comparing_places:
            place, other_place = selected
        else:
            place = places.select(question)
    except ValueError as error:
        if function_pair and conceptual:
            return ExplanationRequest(matched[0], False, matched[1], str(error))
        raise
    if function_pair and conceptual and not selected and not quantitative:
        return ExplanationRequest(matched[0], False, matched[1])
    if not matched:
        raise ValueError("Which long-term care indicator should I look up? For example, you can ask about pain, falls or physical functioning.")
    if len(matched) > 2:
        raise ValueError("Which one or two indicators should I show together?")
    if re.search(r"\b(forecast|predict|prediction|next year|by sex|by gender|women|men|aged|ages|under age|over age|by age|age group)\b", text):
        raise ValueError("This lookup covers the reported years and all assessed residents at each place. Which published rate and period would help?")
    if not function_pair and re.search(r"\b(cause[ds]?|causal|why did|why has|responsible for)\b", text):
        raise ValueError("The published rates can show when a change occurred. What place and period would you like to examine?")
    check_place_phrasing(question, places, metrics)
    available = coverage.get(place, {})
    for metric in matched:
        if metric not in available:
            raise ValueError(f"There is no reported {metric} rate for {place.name} in this export.")
    intervals = [available[m] for m in matched]
    if other_place:
        other_coverage = coverage.get(other_place, {})
        if matched[0] not in other_coverage:
            raise ValueError(f"There is no reported {matched[0]} rate for {other_place.name} in this export.")
        intervals.append(other_coverage[matched[0]])
    bounds = (max(i[0] for i in intervals), min(i[1] for i in intervals))
    if len(matched) == 2 or other_place:
        kind = "relationship" if re.search(r"\b(relationship|association|correlation|correlate\w*|scatter ?plot)\b", text) else "comparison"
    elif re.search(r"\b(net change|endpoint\w*|difference between)\b", text):
        kind = "net change"
    elif re.search(r"\b(variability|variation|random\w*|spread|scatter ?plot)\b", text):
        kind = "variation"
    elif re.search(r"\b(trend\w*|over time|histor\w*|changed?|changing|increase\w*|decrease\w*|rise|falling|chart|graph|plot|annual|each year|since|from|between|past|last \d+|highest|lowest|year by year)\b", text):
        kind = "trend"
    else:
        kind = "proportion"
    start, end = periods(question, bounds, kind)
    if other_place and NATIONAL_BENCHMARK.search(question) and not _YEAR.search(question) and not re.search(
        r"\b(over time|trend|histor\w*|changed?|since|years)\b", text
    ):
        start = end
    if len(matched) == 1 and not other_place:
        if start == end:
            kind = "proportion"
        elif kind == "proportion":
            kind = "trend"
    secondary = matched[0] if other_place else (matched[1] if len(matched) == 2 else None)
    return make_query(matched[0], start, end, kind, metrics, secondary, available, place, other_place)
