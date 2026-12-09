"""Query expansion: what else counts as each word of a request, so that "K바이오 핵심인력 이탈" finds the article
that says "K바이오 … 연구책임자 2명이 경쟁사로 이직" — the keyword search (store.search) then needs only most of
the words (text.required), each matched by any of its forms.

    entity     a word, or a run of words ("SK 하이닉스", "Samsung Electronics"), that names a known entity (entities.py:
               company data, watched subjects) → that entity's group: only the articles tagged with it count, so a
               namesake or a longer name never does
    category   a word of a risk category's request vocabulary (labels.RISK_CATEGORY_KEYWORDS: 핵심인력, 이탈, 소송 …)
               → the words articles of that kind use (labels.ARTICLE_CUES: 이직, 퇴사, 사임 …); the words of one
               category make one group ("핵심인력 이탈" is one thing to find, not two)
    model      every other word → other spellings and words of the same meaning the chat model gives (영문 · 한글
               표기, 약칭, 띄어쓰기, 같은 뜻의 말 — never a broader word), asked once per query and kept
               (news_query_expansions); no model, or no answer within TIMEOUT: the word stands for itself (asked
               again a day later)

focus_groups(): the words of a request about one company that narrow its articles ("삼성전자 HBM" → HBM) — not the
company itself, not a kind of risk (the risk view sorts those), not a word any news may say (GENERIC: 최근, 이슈 …).

Not agent-visible, no LangChain dependency: the model comes in as ask(system, user) -> text.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from . import entities
from .labels import ARTICLE_CUES, RISK_CATEGORY_KEYWORDS
from .store import NewsStore, squeeze
from .text import Group, target, terms as query_terms

Ask = Callable[[str, str], str]

MAX_WORDS = 4  # other words per query word from the model
TIMEOUT = 15.0  # seconds the model may take; then the request goes on with the query's own words
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="news-expand")
RETRY_AFTER = timedelta(days=1)  # a query the model did not answer is asked again after this

SYSTEM = "너는 뉴스 검색어를 넓히는 도우미다. 설명 없이 JSON 객체 하나만 출력한다."
# Words a request uses about any news: they never narrow a company's articles.
GENERIC = frozenset({"최근", "요즘", "오늘", "이번", "관련", "관련된", "이슈", "소식", "뉴스", "기사", "동향", "현황", "정리", "알려줘", "알려", "줘",
                     "영향", "전망", "리스크", "위험", "악재", "호재", "논란", "주요", "최신", "변화", "상황", "문제", "내용", "보도", "판단",
                     "외부", "요인", "가능성", "있는", "있을", "어떤", "무엇", "대한", "대해"})


def prompt(query: str, words: list[str]) -> str:
    return (f"검색 질의: {query}\n"
            f"아래 낱말마다, 기사가 같은 것을 가리킬 때 쓰는 다른 표기를 {MAX_WORDS}개까지 적어라: 영문 · 한글 표기, 약칭, "
            "띄어쓰기 변형, 같은 뜻의 말. 더 넓은 말(상위어)이나 관련만 있는 말, 다른 회사 · 제품 이름은 넣지 않는다. "
            "없으면 빈 목록.\n"
            f"낱말: {json.dumps(words, ensure_ascii=False)}\n"
            '형식: {"낱말": ["다른 표기", ...]}')


def parse(text: str, words: list[str]) -> dict[str, list[str]]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object")
    data = json.loads(text[start:end + 1])
    out: dict[str, list[str]] = {}
    for w in words:
        found = data.get(w) if isinstance(data, dict) else None
        keep = []
        for x in found if isinstance(found, list) else []:
            x = str(x).strip()
            # a part of the word itself ("반도체" for "가온반도체") is a broader word, whatever the model says
            if 2 <= len(squeeze(x)) <= 20 and squeeze(x) not in squeeze(w) and squeeze(x) not in {squeeze(k) for k in keep}:
                keep.append(x)
        out[w] = keep[:MAX_WORDS]
    return out


def categories(term: str) -> list[str]:
    """Risk categories whose request vocabulary has exactly this word."""
    key = squeeze(term)
    return [c for c, words in RISK_CATEGORY_KEYWORDS.items() if any(squeeze(w) == key for w in words)]


def model_words(store: NewsStore, query: str, words: list[str], ask: Ask | None, *, now: datetime | None = None) -> dict[str, list[str]]:
    """{word: other words} from the model, kept per query."""
    if not words:
        return {}
    now = now or datetime.now(timezone.utc)
    key = target(query)
    with store.connect() as conn:
        row = conn.execute("SELECT expansions, method, created_at FROM news_query_expansions WHERE query = %s", (key,)).fetchone()
    if row and (row["method"] == "llm" or now - row["created_at"] < RETRY_AFTER) and set(words) <= set(row["expansions"]):
        return {w: row["expansions"][w] for w in words}
    if ask is None:
        return {}
    try:
        found, method = parse(_POOL.submit(ask, SYSTEM, prompt(query, words)).result(timeout=TIMEOUT), words), "llm"
    except Exception:  # no answer or no JSON: the words stand for themselves
        found, method = {w: [] for w in words}, "none"
    with store.connect() as conn:
        conn.execute("""INSERT INTO news_query_expansions (query, expansions, method, created_at) VALUES (%s, %s, %s, %s)
                        ON CONFLICT (query) DO UPDATE SET expansions = EXCLUDED.expansions, method = EXCLUDED.method,
                            created_at = EXCLUDED.created_at""", (key, Jsonb(found), method, now))
    return found


def query_groups(store: NewsStore, query: str, ask: Ask | None = None, *, now: datetime | None = None) -> list[Group]:
    """The request's word groups, in the query's order (see the module docstring)."""
    out: list[Group] = []
    by_category: dict[str, int] = {}
    plain: list[str] = []
    with store.connect() as conn:
        index = {squeeze(a): e for e in entities.load(conn) for a in e.aliases}
    words = query_terms(query)
    known: dict[str, entities.Entity | None] = {}
    i = 0
    while i < len(words):  # the longest run of words from here that names an entity, else the word alone
        for j in range(len(words), i, -1):
            entity = index.get(squeeze("".join(words[i:j])))
            if entity is not None or j == i + 1:
                known.setdefault(" ".join(words[i:j]), entity)
                i = j
                break
    for t, entity in known.items():
        if entity is not None:
            if all(g.entity != entity.id for g in out):  # "뉴로엣지(NeuroEdge)" names one company once
                out.append(Group(t, entity.aliases, entity.id))
            continue
        cats = categories(t)
        if cats:
            if cats[0] in by_category:  # another word of the same kind of news
                g = out[by_category[cats[0]]]
                out[by_category[cats[0]]] = Group(g.term, tuple(dict.fromkeys((*g.words, t))))
            else:
                by_category[cats[0]] = len(out)
                out.append(Group(t, tuple(dict.fromkeys((t, *(w for c in cats for w in ARTICLE_CUES[c]))))))
            continue
        plain.append(t)
        out.append(Group(t, (t,)))
    extra = model_words(store, query, plain, ask, now=now)
    return [Group(g.term, tuple(dict.fromkeys((*g.words, *extra.get(g.term, ())))), g.entity) if g.term in extra else g
            for g in out]


def focus_groups(store: NewsStore, request: str, company: list[Group], ask: Ask | None = None, *,
                 now: datetime | None = None) -> list[Group]:
    """The groups of `request` that narrow the articles of `company` (its own groups): see the module docstring."""
    mine = {g.entity or squeeze(g.term) for g in company} | {squeeze(w) for g in company for w in g.words}
    out = []
    for g in query_groups(store, request, ask, now=now):
        if g.entity in mine or squeeze(g.term) in mine or categories(g.term) or squeeze(g.term) in GENERIC:
            continue
        out.append(g)
    return out
