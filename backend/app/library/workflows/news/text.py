"""Text helpers shared by every news stage: query terms and headline similarity.

Similarity is the Jaccard overlap of character bigrams: it needs no Korean morphological
analyzer, survives particles and spacing ("삼성전자가" ~ "삼성전자는"), and is explainable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WORD = re.compile(r"[0-9A-Za-z가-힣]+")
_NON_WORD = re.compile(r"[^0-9a-z가-힣]")


def terms(query: str) -> list[str]:
    """Search terms of a query: words of two or more characters, lower-cased."""
    return [t.lower() for t in _WORD.findall(query or "") if len(t) >= 2]


@dataclass(frozen=True)
class Group:
    """One word of a request and what counts as it in an article (news/expand.py): the word itself and its other
    words, or a known entity — then only the articles tagged with it (news/entities.py) count."""
    term: str
    words: tuple[str, ...]
    entity: str | None = None


def groups_of(words: list[str]) -> list[Group]:
    """Plain query words, each standing for itself."""
    return [Group(t, (t,)) for t in words]


def required(n: int) -> int:
    """How many of a request's n word groups an article must match: all of one or two, one fewer from three on
    ("K바이오 핵심인력 이탈" finds an article that says "K바이오 … 이탈" in other words). A group that names an entity is
    not one to drop: store.search keeps only articles of a named entity."""
    return n if n <= 2 else n - 1


def target(query: str) -> str:
    """The normalized subject an analysis is about ("삼성전자  HBM" → "삼성전자 hbm")."""
    return " ".join(terms(query))


def bigrams(text: str) -> set[str]:
    t = _NON_WORD.sub("", text.lower())
    return {t[i : i + 2] for i in range(len(t) - 1)}


def similarity(a: str, b: str, remove: list[str] | tuple[str, ...] = ()) -> float:
    """Bigram Jaccard of two texts after removing `remove` (every result shares the query words)."""
    a, b = a.lower(), b.lower()
    for word in sorted(remove, key=len, reverse=True):
        a, b = a.replace(word.lower(), " "), b.replace(word.lower(), " ")
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0
