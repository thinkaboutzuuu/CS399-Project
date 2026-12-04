"""Public entry point for a human or programmatic sender."""
from collections.abc import Mapping
from pathlib import Path

from ..mediator_demo.cihi_data import CIHI_PATH, matching_rows
from .records import Request, Result, Source
from .workflow import run


def cihi_sources(filters: Mapping[str, str], path: Path = CIHI_PATH) -> list[Source]:
    """Select original CIHI rows for one handoff and retain their export record numbers."""
    sources = []
    seen = set()
    for number, row in matching_rows(path, filters):
        values = tuple(row.values())
        if values in seen:
            continue
        if len(sources) == 20:
            raise ValueError("More than 20 distinct CIHI rows match. Add a filter to narrow the handoff.")
        seen.add(values)
        fields = "\n".join(f"{column}: {value}" for column, value in row.items() if value)
        sources.append(Source(id=f"CIHI-{number}", text=f"{path.name}, record {number}\n{fields}"))
    if not sources:
        raise ValueError(f"No rows in {path.name} match the supplied CIHI filters.")
    return sources


__all__ = ["Request", "Result", "Source", "cihi_sources", "run"]
