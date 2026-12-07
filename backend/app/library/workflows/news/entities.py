"""Entities the news is tagged with — the companies a system knows (its company data, data/companies.json) and the
subjects its users watch (watchlist.py) — so that a request about 삼성전자 does not count an article about
삼성전자서비스, and one about SK does not count every SK하이닉스 article.

    Entity       id (org:<normalized name>: the Enterprise KG's id for the same company), name, aliases,
                 exclude (other names that contain an alias), context (words that confirm an ambiguous alias),
                 ambiguous (an alias alone is not enough)
    count(e, t)  how often the text names the entity: an alias standing as a word of its own — at most a Korean
                 particle after it (삼성전자가 · 삼성전자의), nothing glued before it — not inside an excluded name,
                 and for an ambiguous entity only when a context word appears too. Rules, no model: cheap and explainable.
    tag(store)   news_mentions rows (entity_ref) for the articles discovered or fetched since each entity was last
                 tagged; an entity whose names change is tagged again over the whole lookback window

The collector tags after every run (collect.py) and a request tags what it just collected before searching, so
search by entity (store.search with an entity group) only sees articles the rules accepted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from .store import NewsStore, _like, _squeezed, squeeze

# The same key as the Enterprise KG's resolve.normalize (legal-form words, spacing and joining marks removed,
# lower case); tests/test_news_entities.py keeps the two in step.
_LEGAL_FORM = re.compile(r"주식회사|\(주\)|㈜|\b(?:inc|corp|corporation|co|ltd|llc|plc)\b\.?", re.IGNORECASE)
_WORD = "0-9a-z가-힣"
# What may follow a name and still leave it a name of its own (삼성전자가 · 삼성전자에서는 · 삼성전자측).
PARTICLES = ("에서는", "에게는", "으로는", "에서도", "이라는", "으로서", "이었다", "이라고", "에서", "에게", "으로", "까지", "부터",
             "보다", "처럼", "마저", "조차", "이나", "이며", "이다", "였다", "이란", "라는", "에는", "에도", "과는", "와는", "과의",
             "와의", "이고", "측은", "측이", "측의", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "로", "만",
             "엔", "측", "께", "며", "란")


def entity_id(name: str) -> str:
    return "org:" + squeeze(_LEGAL_FORM.sub(" ", name or ""))


def _pattern(alias: str) -> re.Pattern[str]:
    """The alias as a word of its own: spacing inside it optional (SK하이닉스 = SK 하이닉스), no letter glued before
    it, and after it only a particle (or nothing) before the next non-letter."""
    parts = [re.escape(ch) for ch in alias.lower() if not ch.isspace()]
    body = ""
    for i, part in enumerate(parts):
        body += part
        if i < len(parts) - 1:
            body += r"\s?"
    particles = "|".join(PARTICLES)
    return re.compile(rf"(?<![{_WORD}]){body}(?=(?:{particles})?(?![{_WORD}]))")


@dataclass(frozen=True)
class Entity:
    id: str
    name: str
    aliases: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    context: tuple[str, ...] = ()
    ambiguous: bool = False
    patterns: tuple[re.Pattern[str], ...] = field(default=(), compare=False, repr=False)

    @classmethod
    def make(cls, name: str, aliases: list[str] | tuple[str, ...] = (), *, exclude: list[str] | tuple[str, ...] = (),
             context: list[str] | tuple[str, ...] = (), ambiguous: bool = False, id: str | None = None) -> Entity:
        names = []
        for a in (name, *aliases):
            a = (a or "").strip()
            if a and a.lower() not in {n.lower() for n in names}:
                names.append(a)
        return cls(id or entity_id(name), name.strip(), tuple(names), tuple(x.strip() for x in exclude if x.strip()),
                   tuple(x.strip() for x in context if x.strip()), ambiguous, tuple(_pattern(a) for a in names))

    def surface(self) -> str:
        return self.name.lower()


def named(entity: Entity, text: str) -> bool:
    """Whether `text` uses one of the entity's names as a name of its own (context not checked: a headline)."""
    low = (text or "").lower()
    return any(p.search(low) for p in entity.patterns)


def count(entity: Entity, text: str) -> int:
    """How many times `text` names the entity (0 when an ambiguous entity's context is missing)."""
    low = (text or "").lower()
    excluded = [m.span() for x in entity.exclude for m in re.finditer(re.escape(x.lower()), low)]
    n = 0
    for p in entity.patterns:
        for m in p.finditer(low):
            if not any(s <= m.start() and m.end() <= e for s, e in excluded):
                n += 1
    if n and entity.ambiguous and not any(c.lower() in low for c in entity.context):
        return 0
    return n


# ── the store ────────────────────────────────────────────────────────────────

def _entity(row: dict[str, Any]) -> Entity:
    return Entity.make(row["name"], row["aliases"], exclude=row["exclude"], context=row["context"], ambiguous=row["ambiguous"],
                       id=row["id"])


def load(conn: psycopg.Connection, ids: list[str] | None = None) -> list[Entity]:
    rows = conn.execute("SELECT * FROM news_entities WHERE %s::text[] IS NULL OR id = ANY(%s) ORDER BY id", (ids, ids))
    return [_entity(r) for r in rows]


def upsert(conn: psycopg.Connection, e: Entity, *, source: str) -> bool:
    """Adds or updates an entity. Changed names mean every article must be looked at again: True then."""
    old = conn.execute("SELECT aliases, exclude, context, ambiguous FROM news_entities WHERE id = %s", (e.id,)).fetchone()
    same = old is not None and (list(old["aliases"]), list(old["exclude"]), list(old["context"]), old["ambiguous"]) == (
        list(e.aliases), list(e.exclude), list(e.context), e.ambiguous)
    if same:
        return False
    conn.execute(
        """INSERT INTO news_entities (id, name, aliases, exclude, context, ambiguous, source)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, aliases = EXCLUDED.aliases, exclude = EXCLUDED.exclude,
               context = EXCLUDED.context, ambiguous = EXCLUDED.ambiguous, tagged_until = NULL, updated_at = now()""",
        (e.id, e.name, list(e.aliases), list(e.exclude), list(e.context), e.ambiguous, source))
    return True


def from_company_data(path: Path) -> list[Entity]:
    """data/companies.json → entities: name and aliases, and the optional exclude / context / ambiguous."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Entity.make(c["name"], c.get("aliases") or [], exclude=c.get("exclude") or [], context=c.get("context") or [],
                        ambiguous=bool(c.get("ambiguous"))) for c in data.get("companies", [])]


def resolve(conn: psycopg.Connection, term: str) -> Entity | None:
    """The entity a query word names (any of its aliases, spacing ignored)."""
    key = squeeze(term)
    if not key:
        return None
    for e in load(conn):
        if any(squeeze(a) == key for a in e.aliases):
            return e
    return None


TAG_BATCH = 5000
# A collection run stamps what it saves with its start time and may run SCHEDULED_BUDGET (600 s) or so: a tagger that
# finished meanwhile (a request, the other system's...) must not have moved this entity's mark past those articles.
TAG_OVERLAP = timedelta(minutes=20)


def tag(store: NewsStore, *, ids: list[str] | None = None, window_days: int, now: datetime) -> dict[str, int]:
    """news_mentions for each entity (all, or `ids`) over the articles discovered or fetched since it was last
    tagged (less TAG_OVERLAP) — the whole window for one never tagged. Articles a data file registered with the company
    (their mention rows) are linked as they are. One tagger at a time per entity (its row is locked until the end).
    Returns {entity id: articles newly linked to it}."""
    out: dict[str, int] = {}
    since = now - timedelta(days=window_days)
    with store.connect() as conn:
        for e in load(conn, ids):
            mark = conn.execute("SELECT tagged_until FROM news_entities WHERE id = %s FOR UPDATE", (e.id,)).fetchone()["tagged_until"]
            keys = [squeeze(a) for a in e.aliases]
            if mark is None:  # new names (or never tagged): the old links go, every article is looked at again
                conn.execute("""DELETE FROM news_mentions m USING news_articles a
                                WHERE a.id = m.article_id AND m.entity_ref = %s AND a.fetch_status <> 'imported'""", (e.id,))
            conn.execute(
                f"""UPDATE news_mentions m SET entity_ref = %s FROM news_articles a
                    WHERE a.id = m.article_id AND a.fetch_status = 'imported' AND m.entity_ref IS NULL
                      AND {_squeezed('m.surface')} = ANY(%s)""", (e.id, keys))
            likes = " OR ".join(f"{_squeezed('a.title', 'a.summary', 'a.body')} LIKE %s" for _ in keys)
            seen = "greatest(a.discovered_at, coalesce(a.fetched_at, a.discovered_at))"
            after = (mark - TAG_OVERLAP, "") if mark is not None else None
            found, last = 0, None
            while True:  # in (seen, id) order, batch after batch: articles of one run share one `seen`
                rows = conn.execute(
                    f"""SELECT a.id, a.title, a.summary, a.body, a.fetch_status, {seen} AS seen
                        FROM news_articles a
                        WHERE a.published_at >= %s AND (%s::timestamptz IS NULL OR ({seen}, a.id) > (%s, %s))
                          AND ({likes})
                        ORDER BY seen, a.id LIMIT %s""",
                    (since, *((None, None, None) if after is None else (after[0], after[0], after[1])),
                     *[f"%{_like(k)}%" for k in keys], TAG_BATCH)).fetchall()
                linked = {x["article_id"] for x in conn.execute(
                    "SELECT article_id FROM news_mentions WHERE entity_ref = %s AND article_id = ANY(%s)",
                    (e.id, [r["id"] for r in rows])).fetchall()}
                for r in rows:
                    n = count(e, f"{r['title']}\n{r['summary']}\n{r['body']}")
                    if n:
                        found += r["id"] not in linked
                        conn.execute(
                            """INSERT INTO news_mentions (article_id, surface, mentions, in_title, entity_ref) VALUES (%s, %s, %s, %s, %s)
                               ON CONFLICT (article_id, surface) DO UPDATE SET mentions = EXCLUDED.mentions,
                                   in_title = EXCLUDED.in_title, entity_ref = EXCLUDED.entity_ref""",
                            (r["id"], e.surface(), n, named(e, r["title"]), e.id))
                    elif r["fetch_status"] != "imported":  # only a namesake (or no longer the entity): not this entity's article
                        conn.execute("DELETE FROM news_mentions WHERE article_id = %s AND entity_ref = %s", (r["id"], e.id))
                if rows:
                    last = rows[-1]["seen"]
                    after = (last, rows[-1]["id"])
                if len(rows) < TAG_BATCH:
                    break
            # Every article seen up to now is done; a later one is stamped later, or within TAG_OVERLAP of this mark.
            done = max(now, last) if last is not None else now
            conn.execute("UPDATE news_entities SET tagged_until = %s WHERE id = %s", (done, e.id))
            out[e.id] = found
    return out
