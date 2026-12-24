"""Annual facility-level association tests on matched, reported indicators."""
from itertools import permutations
from math import factorial

import numpy as np

from .peer_analysis import holm


def permutation_test(pairs):
    """Two-sided Pearson permutation test. Count ties and include the observed pairing."""
    n = len(pairs)
    if n < 3:
        return None, None
    x, y = np.asarray(pairs, dtype=float).T
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return None, None
    x, y = x - x.mean(), y - y.mean()
    x, y = x / np.linalg.norm(x), y / np.linalg.norm(y)
    r = float(np.clip(x @ y, -1, 1))
    threshold = abs(r) - 1e-12
    if n <= 7:
        hits = sum(abs(x @ order) >= threshold for order in permutations(y))
        return r, float(hits / factorial(n))
    # Shuffle only one measure within a year. Batches bound memory on large cohorts.
    rng = np.random.default_rng(42)
    hits = 1
    for start in range(0, 19999, 256):
        batch = np.broadcast_to(y, (min(256, 19999 - start), n))
        simulated = np.einsum("ij,j->i", rng.permuted(batch, axis=1), x)
        hits += int(np.count_nonzero(abs(simulated) >= threshold))
    return r, hits / 20000


def annual_association(table, metrics, cohort):
    a, b = metrics
    sites = [series for home, series in sorted(table.locations.items(), key=lambda item: item[0].name)
             if home.level == "Facility" and home.province in cohort.provinces]
    stats = {}
    for year in cohort.years:
        pairs = [(s[a][year], s[b][year]) for s in sites if year in s.get(a, {}) and year in s.get(b, {})]
        stats[year] = (len(pairs), *permutation_test(pairs))
    adjusted = holm({year: p for year, (_, _, p) in stats.items() if p is not None})
    rows, lines = [], []
    for year, (n, r, p) in stats.items():
        period = f"{year}–{year + 1}"
        row = {"year": str(year), "homes": str(n), "pearson_r": "", "p": "", "holm_p": ""}
        if p is None:
            detail = "too few pairs" if n < 3 else "a rate was constant"
            lines.append(f"{period} ({n} homes) — unable to test ({detail}).")
        else:
            row.update(pearson_r=f"{r:.4f}", p=f"{p:.6g}", holm_p=f"{adjusted[year]:.6g}")
            lines.append(f"{period} ({n} homes) — r = {r:.3f}, p = {p:.5f}, adjusted p = {adjusted[year]:.5f}.")
        rows.append(row)
    significant = [year for year, p in adjusted.items() if p <= 0.05]
    scope = ", ".join(cohort.provinces)
    if adjusted:
        direction = {np.sign(stats[y][1]) for y in significant}
        sign = "positive " if direction == {1} else "negative " if direction == {-1} else ""
        result = (f"A statistically significant {sign}association was detected in {len(significant)} of "
                  f"{len(adjusted)} tested years." if significant else
                  "No statistically significant linear association was detected in the tested years.")
    else:
        result = "No year had enough paired homes with varying rates to test the association."
    method = ("Each year includes only homes reporting both rates. Each home counts once within that year. "
              "Two-sided Pearson permutation tests use all pairings for up to seven homes and 19,999 random "
              "shuffles otherwise (seed 42, smallest possible simulated p = 0.00005). Holm adjustment across tested years controls the family error rate "
              "at 5%. The test assumes homes are exchangeable under independence. Facility-level associations "
              "cannot establish causation or individual resident risk.")
    summary = f"{scope} — {a} and {b}. {result}\n\n" + "\n".join(lines) + "\n\n" + method
    return rows, summary
