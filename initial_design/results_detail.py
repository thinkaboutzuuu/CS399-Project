"""Extra plain-language detail for offline answers, computed only from the reported rates.

It adds no new facts: every figure comes from the same observations that are
cited under "Evidence:". Wire it in with one line in agents.py (see below).
"""
from .trends import Evidence, Query


def _when(point) -> str:
    return point.period or str(point.year)


def _signed(value) -> str:
    return f"{value:+f}"


def describe(query: Query, evidence: Evidence) -> str:
    points = evidence.points
    if not points:
        return ""
    parts: list[str] = []
    if query.kind == "comparison":
        first, second = query.labels()
        last = points[-1]
        gap = last.rate - last.other_rate
        if gap == 0:
            parts.append(f"{first} and {second} were equal in {_when(last)}.")
        else:
            higher = "higher" if gap > 0 else "lower"
            parts.append(f"In {_when(last)}, {first} was {abs(gap)} percentage points {higher} than {second}.")
    elif query.kind in ("trend", "net change") and len(points) > 1 and evidence.change is not None:
        start, end = points[0], points[-1]
        if evidence.change == 0:
            parts.append(f"The rate was unchanged between {_when(start)} and {_when(end)}.")
        elif start.rate:
            relative = abs(evidence.change) / start.rate * 100
            move = "decrease" if evidence.change < 0 else "increase"
            parts.append(f"Relative to the starting rate of {start.rate}%, that is a {move} of {relative:.1f}%.")
        if len(points) > 2:
            if not query.place:  # place answers already state their lowest rate
                high = max(points, key=lambda p: p.rate)
                low = min(points, key=lambda p: p.rate)
                if high.rate != low.rate:
                    parts.append(f"The highest reported rate was {high.rate}% in {_when(high)} "
                                 f"and the lowest was {low.rate}% in {_when(low)}.")
            steps = [(a, b, b.rate - a.rate) for a, b in zip(points, points[1:])]
            a, b, step = max(steps, key=lambda s: abs(s[2]))
            if step:
                parts.append(f"The largest one-year move was {_signed(step)} percentage points, "
                             f"from {_when(a)} to {_when(b)}.")
    elif query.kind == "variation" and len(points) > 1:
        rates = [p.rate for p in points]
        parts.append(f"The average across the {len(points)} years was {sum(rates) / len(rates):.1f}%.")
    return " ".join(parts)


def with_detail(text: str, query: Query, evidence: Evidence) -> str:
    """Put the detail on its own line right after the headline of a rendered answer."""
    detail = describe(query, evidence)
    if not detail:
        return text
    headline, _, rest = text.partition("\n")
    return f"{headline}\n{detail}\n{rest}" if rest else f"{headline}\n{detail}"
