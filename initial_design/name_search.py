"""Find published labels in user text, including conservative spelling corrections."""
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Generic, Iterable, Mapping, TypeVar


T = TypeVar("T")
WORD = re.compile(r"[^\W_]+")


def words(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c))))


def deletions(text: str) -> Iterable[str]:
    return (text[:i] + text[i + 1:] for i, letter in enumerate(text) if letter != " ")


def one_edit(a: str, b: str) -> bool:
    if len(a) > len(b):
        a, b = b, a
    if len(a) < len(b):
        return a in deletions(b)
    changed = [i for i, (left, right) in enumerate(zip(a, b)) if left != right]
    if len(changed) == 1:
        return " " not in (a[changed[0]], b[changed[0]])
    if len(changed) != 2:
        return False
    first, second = changed
    return second == first + 1 and a[first:second + 1] == b[first:second + 1][::-1] and a[first:second + 1].isalpha()


@dataclass(frozen=True)
class Mention(Generic[T]):
    start: int
    end: int
    candidates: frozenset[T]
    approximate: bool


class NameSearch(Generic[T]):
    def __init__(self, aliases: Mapping[str, Iterable[T]], *, min_letters: int):
        self.aliases = {alias: frozenset(values) for alias, values in aliases.items() if alias}
        self.lengths = sorted({len(alias.split()) for alias in self.aliases}, reverse=True)
        self.nearby: dict[str, set[str]] = defaultdict(set)
        for alias in self.aliases:
            if len(alias.replace(" ", "")) >= min_letters:
                for key in {alias, *deletions(alias)}:
                    self.nearby[key].add(alias)

    def candidates(self, phrase: str, *, in_text: bool = False) -> frozenset[T]:
        if phrase in self.aliases:
            return self.aliases[phrase]
        neighbors = {alias for key in {phrase, *deletions(phrase)} for alias in self.nearby.get(key, ())}
        return frozenset(value for alias in neighbors
                         if one_edit(phrase, alias) and (not in_text or len(alias) >= 6 or sorted(alias) == sorted(phrase))
                         for value in self.aliases[alias])

    def mentions(self, text: str) -> list[Mention[T]]:
        tokens = [(label, match.start(), match.end()) for match in WORD.finditer(text) if (label := words(match[0]))]
        spans = []
        for size in self.lengths:
            for first in range(len(tokens) - size + 1):
                last = first + size - 1
                phrase = " ".join(token[0] for token in tokens[first:last + 1])
                if candidates := self.candidates(phrase, in_text=True):
                    spans.append(Mention(tokens[first][1], tokens[last][2], candidates, phrase not in self.aliases))
        found: list[Mention[T]] = []
        for span in sorted(spans, key=lambda m: (m.approximate, m.start - m.end, m.start)):
            if all(span.end <= previous.start or previous.end <= span.start for previous in found):
                found.append(span)
        return sorted(found, key=lambda m: m.start)
