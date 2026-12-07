"""News watch — what each user watches, and the briefings made for them every morning (or every Monday).

    manage(store, viewer, action, …)   the Tool's body: list | add | remove | briefing. A watch is one user's (the run's
                                       principal); a company is watched as an entity (news/entities.py: its names as
                                       names of their own, so no namesake or longer name), anything else as a topic.
    build(store, watcher, cadence, …)  one briefing: every watched subject over the period → the news briefing workflow
                                       (`brief`: a company by its entity; purpose risk adds its risks) → its top topics,
                                       each source numbered → So-What: what the news means for the company's own
                                       records — the Enterprise KG's decisions about the subject, their premises,
                                       the relations the news reported, judged impacts — every claim cited ([n] a
                                       source, a decision ref); the model writes it, rules when there is none →
                                       plain text and content, stored (news_briefings)
    run_due(store, …)                  the background job: each user's daily briefing from NEWS_BRIEFING_HOUR KST (7),
                                       the weekly one on NEWS_BRIEFING_WEEKDAY (0 = Monday); one per user and period

A briefing carries what the system says (summaries, facts, so-what) and each source's outlet, date, headline and link
— never an article's own text. Delivery is reading it in chat (action "briefing"); sending it on (mail, messenger) and
alerts between briefings are not part of this module. Not agent-visible, no LangChain dependency.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from .meeting_store import KST, Viewer
from .news import entities
from .news.entities import Entity
from .news.pipeline import lookback_days
from .news.store import NewsStore

LLM = Callable[[str, str], str]
Brief = Callable[[dict[str, Any], int], dict[str, Any]]  # (watch, days) → the news briefing workflow's result

ACTIONS = ("list", "add", "remove", "briefing")
KINDS = ("company", "topic")
PURPOSES = ("general", "risk")
CADENCES = ("daily", "weekly")
WINDOW_DAYS = {"daily": 1, "weekly": 7, "now": 1}
CADENCE_LABEL = {"daily": "일간", "weekly": "주간", "now": "요청"}
WEEKDAYS = "월화수목금토일"
MAX_WATCHES = 10  # subjects per user (each one is a briefing run of its own)
MAX_TOPICS = 3  # topics per subject in a briefing
SOURCES_PER_TOPIC = 3
MAX_RISKS = 3
STALE_AFTER = timedelta(hours=24)  # "briefing" makes a new one when the latest is older


def briefing_hour() -> int:
    try:
        return min(23, max(0, int(os.environ.get("NEWS_BRIEFING_HOUR", "7"))))
    except ValueError:
        return 7


def briefing_weekday() -> int:
    try:
        return min(6, max(0, int(os.environ.get("NEWS_BRIEFING_WEEKDAY", "0"))))
    except ValueError:
        return 0


@dataclass(frozen=True)
class Watcher:
    """Whom a briefing is for, with the access they had when they last changed their list."""
    email: str
    name: str = ""
    groups: tuple[str, ...] = ()
    clearance: int = 0

    def viewer(self) -> Viewer:
        return Viewer(self.email, self.name, frozenset(self.groups), self.clearance, False)


# ── the list ─────────────────────────────────────────────────────────────────

def watches(conn, owner: str) -> list[dict[str, Any]]:
    return list(conn.execute(
        """SELECT w.*, e.name AS entity_name, e.aliases AS entity_aliases FROM news_watches w
           LEFT JOIN news_entities e ON e.id = w.entity_id WHERE w.owner = %s ORDER BY w.created_at, w.id""", (owner,)))


def _watch_out(w: dict[str, Any]) -> dict[str, Any]:
    out = {"subject": w["subject"], "kind": "company" if w["entity_id"] else "topic", "purpose": w["purpose"], "cadence": w["cadence"]}
    if w["entity_id"]:
        out["names"] = list(w["entity_aliases"] or [])
    if w["risk_topics"]:
        out["risk_topics"] = list(w["risk_topics"])
    return out


def schedule() -> str:
    return f"일간 브리핑은 매일 {briefing_hour():02d}:00, 주간 브리핑은 매주 {WEEKDAYS[briefing_weekday()]}요일 {briefing_hour():02d}:00 (한국 시간)"


def _listing(conn, owner: str) -> dict[str, Any]:
    return {"watches": [_watch_out(w) for w in watches(conn, owner)], "schedule": schedule()}


def manage(store: NewsStore, viewer: Viewer, action: str, *, subject: str | None = None, kind: str = "topic",
           aliases: list[str] | None = None, purpose: str = "general", topics: list[str] | None = None,
           cadence: str = "daily", refresh: bool = False, brief: Brief | None = None, kg: Any = None,
           llm: LLM | None = None, now: datetime | None = None) -> dict[str, Any]:
    if action not in ACTIONS:
        return {"error": f"action은 {', '.join(ACTIONS)} 중 하나입니다."}
    if not viewer.email:
        return {"error": "관심 목록은 로그인한 사용자마다 따로 있습니다. 로그인한 사용자로 요청해 주세요."}
    now = now or datetime.now(KST)
    subject = (subject or "").strip()
    if action in ("add", "remove"):
        if not viewer.can_write:
            return {"error": "이 요청 경로(다른 system이나 다른 Agent를 거친 조회)에서는 관심 목록을 바꿀 수 없습니다."}
        if not subject:
            return {"error": "지켜볼 대상(subject)이 필요합니다."}
    if action == "list":
        with store.connect() as conn:
            return _listing(conn, viewer.email)
    if action == "remove":
        with store.connect() as conn:
            gone = conn.execute("DELETE FROM news_watches WHERE owner = %s AND lower(subject) = lower(%s) RETURNING id",
                                (viewer.email, subject)).fetchall()
            return {"removed": subject if gone else None, **({} if gone else {"note": f"'{subject}'는 관심 목록에 없습니다."}),
                    **_listing(conn, viewer.email)}
    if action == "add":
        return _add(store, viewer, subject, kind=kind, aliases=aliases or [], purpose=purpose, topics=topics or [],
                    cadence=cadence, now=now)
    # briefing: the latest one, or a new one when there is none from the last day (or the user asks for a fresh one)
    with store.connect() as conn:
        if not watches(conn, viewer.email):
            return {"briefing": None, "note": "관심 목록이 비어 있습니다. 지켜볼 기업이나 주제를 먼저 추가해 주세요.", **_listing(conn, viewer.email)}
        latest = conn.execute("SELECT * FROM news_briefings WHERE owner = %s ORDER BY created_at DESC, id DESC LIMIT 1",
                              (viewer.email,)).fetchone()
    watcher = Watcher(viewer.email, viewer.name, tuple(sorted(viewer.groups)), viewer.clearance)
    if viewer.can_write:  # the user's access as of now, for the scheduled briefings too
        with store.connect() as conn:
            conn.execute("UPDATE news_watches SET owner_name = %s, owner_groups = %s, owner_clearance = %s WHERE owner = %s",
                         (viewer.name, list(watcher.groups), viewer.clearance, viewer.email))
    # A briefing quotes the company's records the access it was made with allowed: another access (lowered since,
    # or none recorded) gets a new one.
    other_access = latest is not None and latest["content"].get("access") != _access(watcher)
    if latest is None or refresh or other_access or now - latest["created_at"] > STALE_AFTER:
        if brief is None:
            return {"error": "브리핑을 만들 수 없습니다 (뉴스 파이프라인이 연결되지 않음)."}
        latest = build(store, watcher, "now", brief=brief, kg=kg, llm=llm, now=now)
    return {"briefing": _briefing_out(latest)}


def _access(watcher: Watcher) -> dict[str, Any]:
    return {"groups": sorted(watcher.groups), "clearance": watcher.clearance}


def _add(store: NewsStore, viewer: Viewer, subject: str, *, kind: str, aliases: list[str], purpose: str, topics: list[str],
         cadence: str, now: datetime) -> dict[str, Any]:
    kind = kind if kind in KINDS else "topic"
    purpose = purpose if purpose in PURPOSES else "general"
    cadence = cadence if cadence in CADENCES else "daily"
    with store.connect() as conn:
        mine = watches(conn, viewer.email)
        if len(mine) >= MAX_WATCHES and all(w["subject"].lower() != subject.lower() for w in mine):
            return {"error": f"관심 대상은 {MAX_WATCHES}개까지입니다. 하나를 지운 뒤 추가해 주세요.", **_listing(conn, viewer.email)}
        entity_id = None
        if kind == "company":
            known = entities.resolve(conn, subject)
            base = known or Entity.make(subject, aliases)
            source = conn.execute("SELECT source FROM news_entities WHERE id = %s", (base.id,)).fetchone()
            if source is not None and source["source"] == "company_data":
                # The company data's names are the system's: a user's (the model's) aliases do not change them for
                # every other user, and a restart would only put the data's names back (and tag everything again).
                merged = base
            else:
                merged = Entity.make(base.name, [*base.aliases, *aliases], exclude=base.exclude, context=base.context,
                                     ambiguous=base.ambiguous, id=base.id)
                entities.upsert(conn, merged, source="watchlist")
            entity_id = merged.id
        conn.execute(
            """INSERT INTO news_watches (owner, owner_name, owner_groups, owner_clearance, subject, entity_id, purpose, risk_topics, cadence)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (owner, subject) DO UPDATE SET owner_name = EXCLUDED.owner_name, owner_groups = EXCLUDED.owner_groups,
                   owner_clearance = EXCLUDED.owner_clearance, entity_id = EXCLUDED.entity_id, purpose = EXCLUDED.purpose,
                   risk_topics = EXCLUDED.risk_topics, cadence = EXCLUDED.cadence""",
            (viewer.email, viewer.name, sorted(viewer.groups), viewer.clearance, subject, entity_id, purpose, topics, cadence))
        # The user's access as of now, for every one of their watches (a scheduled briefing reads the KG with it).
        conn.execute("UPDATE news_watches SET owner_name = %s, owner_groups = %s, owner_clearance = %s WHERE owner = %s",
                     (viewer.name, sorted(viewer.groups), viewer.clearance, viewer.email))
    if entity_id:  # its articles so far, so the first briefing already has them
        entities.tag(store, ids=[entity_id], window_days=lookback_days(), now=now)
    with store.connect() as conn:
        return {"added": subject, **_listing(conn, viewer.email)}


# ── one briefing ─────────────────────────────────────────────────────────────

SO_WHAT_SYSTEM = ("너는 경영진의 아침 뉴스 브리핑에서 '우리에게 어떤 의미인가'를 쓰는 분석가다. 주어진 새 소식과 회사 기록에 있는 것만 "
                  "근거로 쓰고, 단독 보도인 소식은 단정하지 않으며(\"~라고 보도됐다\"), 설명 없이 JSON 객체 하나만 출력한다.")


def kg_context(kg: Any, viewer: Viewer, subject: str, name: str | None) -> dict[str, list[dict[str, Any]]]:
    """The company's own records about the subject, as the user may read them: decisions in force (with premises),
    relations the news reported, impacts the decision watch judged."""
    empty: dict[str, list[dict[str, Any]]] = {"decisions": [], "relations": [], "impacts": []}
    if kg is None:
        return empty
    try:
        graph = kg.query(viewer, subject, [name] if name else None)
    except Exception:  # no graph yet, or its store is down: the briefing goes on without it
        return empty
    if not graph.get("found"):
        return empty
    decisions = [{"ref": d["ref"], "statement": d["statement"], "date": (d.get("meeting") or {}).get("date"),
                  "meeting": (d.get("meeting") or {}).get("title"),
                  "premises": [{"ref": p.get("ref"), "statement": p.get("statement"), "status": p.get("status")}
                               for p in d.get("premises") or []][:3]}
                 for d in graph.get("decisions") or [] if d.get("status") == "active" and d.get("ref")][:4]
    relations = [{"text": f"{f['subject']} {f['predicate']} {f['object']}", "state": f.get("state")}
                 for f in graph.get("reported_facts") or []][:4]
    impacts = [{"news": (a.get("news") or {}).get("title"), "decision": (a.get("decision") or {}).get("ref"),
                "effect": a.get("effect"), "reason": a.get("reason")} for a in graph.get("assessed_impacts") or []][:3]
    return {"decisions": decisions, "relations": relations, "impacts": impacts}


def _context_lines(ctx: dict[str, list[dict[str, Any]]]) -> list[str]:
    lines = []
    for d in ctx["decisions"]:
        lines.append(f"- 결정 {d['ref']} ({d.get('date') or ''} {d.get('meeting') or ''}): {d['statement']}")
        lines += [f"  전제 {p.get('ref') or ''}: {p.get('statement')} (상태 {p.get('status')})" for p in d["premises"]]
    lines += [f"- 보도된 관계: {r['text']} ({r.get('state') or ''})" for r in ctx["relations"]]
    lines += [f"- 판정된 영향: '{i['news']}' → 결정 {i['decision']} 전제 {i['effect']} ({i.get('reason') or ''})" for i in ctx["impacts"]]
    return lines


def _cites(ns: list[int]) -> str:
    return "".join(f"[{n}]" for n in ns)


_CITE = re.compile(r"\[(\d+)\]")


def so_what(subject: str, topics: list[dict[str, Any]], ctx: dict[str, list[dict[str, Any]]], fallback: str,
            llm: LLM | None) -> tuple[str, list[str], str]:
    """(text, decision refs it uses, method). The model's answer keeps only sources of this subject and refs of
    the given records; without a model (or a usable answer): the briefing's own so-what, and the decisions in force
    named as related records — an association, not a judged influence."""
    refs = {d["ref"] for d in ctx["decisions"]}
    allowed = {n for t in topics for n in t["cites"]}
    if llm and topics:
        news = [f"{_cites(t['cites'])} {t['summary']} (영향: {t['impact']}{', 단독 보도' if t.get('single_source') else ''})"
                + (f" 사실: {'; '.join(t['facts'])}" if t["facts"] else "") for t in topics]
        user = (f"관심 대상: {subject}\n새 소식:\n" + "\n".join(news) + "\n\n회사 기록 (지식 그래프):\n"
                + ("\n".join(_context_lines(ctx)) or "- (없음)") + "\n\n"
                '답 형식: {"so_what": "1~2문장. 새 소식이 회사 기록의 어느 결정 · 전제 · 관계에 닿는지 쓰고 근거 [번호]와 결정 ref를 문장 안에 단다. '
                '닿는 기록이 없으면 새 소식만으로 경영진이 볼 점.", "refs": ["쓴 결정 ref"]}')
        try:
            text = llm(SO_WHAT_SYSTEM, user)
            data = json.loads(text[text.find("{"): text.rfind("}") + 1])
            said = str(data.get("so_what") or "").strip()
            if said:
                said = _CITE.sub(lambda m: m.group(0) if int(m.group(1)) in allowed else "", said)
                used = [r for r in data.get("refs") or [] if r in refs]
                used += [r for r in refs if r in said and r not in used]
                return said, used, "llm"
        except Exception:  # no answer, no JSON: the rules below
            pass
    text = fallback
    if ctx["decisions"]:
        related = "; ".join(f"{d['ref']} {d['statement']}" for d in ctx["decisions"][:2])
        text = (text + " " if text else "") + f"관련 회사 기록(영향 판정 아님): {related}"
    return text, [d["ref"] for d in ctx["decisions"][:2]], "rule"


def build(store: NewsStore, watcher: Watcher, cadence: str, *, brief: Brief, kg: Any = None, llm: LLM | None = None,
          now: datetime | None = None, period_to: datetime | None = None) -> dict[str, Any]:
    """Makes, stores and returns one briefing (the news_briefings row) for the watcher's subjects of `cadence`
    ("now": all of them, over the last day)."""
    now = now or datetime.now(KST)
    period_to = period_to or now
    days = WINDOW_DAYS[cadence]
    period_from = period_to - timedelta(days=days)
    with store.connect() as conn:
        mine = [w for w in watches(conn, watcher.email) if cadence == "now" or w["cadence"] == cadence]
    citations: list[dict[str, Any]] = []
    number: dict[str, int] = {}

    def cite(a: dict[str, Any]) -> int:
        if a["id"] not in number:
            number[a["id"]] = len(citations) + 1
            citations.append({"n": number[a["id"]], "id": a["id"], "outlet": a.get("outlet") or a.get("name"), "date": a.get("date"),
                              "title": a.get("title") or a.get("headline"), **({"url": a["url"]} if a.get("url") else {})})
        return number[a["id"]]

    subjects = []
    for w in mine:
        try:
            result = brief(w, days)
        except Exception as e:  # one subject failing (its store, the pipeline) leaves the others in the briefing
            result = {"error": f"{type(e).__name__}: {e}", "topics": []}
        topics = []
        for t in (result.get("topics") or [])[:MAX_TOPICS]:
            topics.append({"summary": t.get("summary", ""), "impact": t.get("impact") or t.get("sentiment") or "neutral",
                           "importance": t.get("importance"), "facts": (t.get("key_facts") or [])[:2],
                           **({"risk": f"{t['risk']['label']} {LEVEL_LABEL.get(t['risk']['level'], t['risk']['level'])}"} if t.get("risk") else {}),
                           # One independent outlet only (news_briefing.verification): the briefing says so, as the Skill does.
                           **({"single_source": True} if (t.get("verification") or {}).get("status") == "single_source" else {}),
                           "cites": [cite(a) for a in (t.get("articles") or [])[:SOURCES_PER_TOPIC]]})
        # The company's risks that no topic above already reports (a topic carries the story, with its risk label).
        shown = {n for t in topics for n in t["cites"]}
        risks = []
        for r in ((result.get("company_risk") or {}).get("risks") or []):
            ids = {(r.get("source") or {}).get("id"), *(x.get("id") for x in r.get("timeline") or [])}
            if any(number.get(i) in shown for i in ids if i) or len(risks) >= MAX_RISKS:
                continue
            src = {**(r.get("source") or {}), "headline": r.get("headline")}
            risks.append({"label": r["label"], "level": r["level"], "headline": r["headline"], "trend": r.get("trend"),
                          "cites": [cite(src)] if src.get("id") else []})
        ctx = kg_context(kg, watcher.viewer(), w["subject"], w.get("entity_name"))
        said, refs, method = so_what(w["subject"], topics, ctx, result.get("so_what") or "", llm) if topics else ("", [], "none")
        subjects.append({"subject": w["subject"], "kind": "company" if w["entity_id"] else "topic", "purpose": w["purpose"],
                         "topics": topics, "risks": risks, "so_what": said, "so_what_refs": refs, "so_what_method": method,
                         "records": ctx, **({"error": result["error"]} if result.get("error") else {})})
    content = {"owner_name": watcher.name, "cadence": cadence, "subjects": subjects, "citations": citations,
               "access": _access(watcher)}
    text = render(content, period_from, period_to)
    with store.connect() as conn:
        row = conn.execute(
            """INSERT INTO news_briefings (owner, cadence, period_from, period_to, content, text) VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (owner, cadence, period_to) DO UPDATE SET content = EXCLUDED.content, text = EXCLUDED.text,
                   created_at = now()
               RETURNING *""", (watcher.email, cadence, period_from, period_to, Jsonb(content), text)).fetchone()
    return row


IMPACT_LABEL = {"positive": "긍정", "negative": "부정", "mixed": "엇갈림", "neutral": "중립", "unknown": "판단 보류"}
LEVEL_LABEL = {"HIGH": "높음", "MEDIUM": "중간", "LOW": "낮음"}


def render(content: dict[str, Any], period_from: datetime, period_to: datetime) -> str:
    """Plain text (chat and mail): no markup, "- " lists, numbered sources at the end."""
    f, t = period_from.astimezone(KST), period_to.astimezone(KST)
    lines = [f"뉴스 브리핑 ({CADENCE_LABEL[content['cadence']]}) {t:%Y-%m-%d %H:%M} 기준",
             f"기간: {f:%m-%d %H:%M} ~ {t:%m-%d %H:%M} · 관심 대상 {len(content['subjects'])}개"]
    for s in content["subjects"]:
        lines += ["", f"[{s['subject']}]"]
        if s.get("error"):
            lines.append(f"- 가져오지 못함: {s['error']}")
            continue
        if not s["topics"] and not s["risks"]:
            lines.append("- 이 기간에 새 소식이 없습니다.")
            continue
        for tp in s["topics"]:
            risk = f", 리스크 {tp['risk']}" if tp.get("risk") else ""
            sole = ", 단독 보도" if tp.get("single_source") else ""
            lines.append(f"- {tp['summary']} ({IMPACT_LABEL.get(tp['impact'], tp['impact'])}{risk}{sole}) {_cites(tp['cites'])}")
        for r in s["risks"]:
            lines.append(f"- 리스크 {r['label']} {LEVEL_LABEL.get(r['level'], r['level'])}: {r['headline']}"
                         + (f" — {r['trend']}" if r.get("trend") else "") + f" {_cites(r['cites'])}")
        if s["so_what"]:
            lines.append(f"- 우리에게: {s['so_what']}")
    if content["citations"]:
        lines += ["", "출처"]
        lines += [f"[{c['n']}] {c.get('outlet') or ''} {c.get('date') or ''} 「{c.get('title') or ''}」" + (f" {c['url']}" if c.get("url") else "")
                  for c in content["citations"]]
    return "\n".join(lines)


def _briefing_out(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "cadence": row["cadence"], "period_from": row["period_from"].astimezone(KST).isoformat(timespec="minutes"),
            "period_to": row["period_to"].astimezone(KST).isoformat(timespec="minutes"),
            "made_at": row["created_at"].astimezone(KST).isoformat(timespec="minutes"), "text": row["text"],
            "subjects": row["content"]["subjects"], "citations": row["content"]["citations"]}


# ── the background job ───────────────────────────────────────────────────────

def run_due(store: NewsStore, *, brief: Brief, kg: Any = None, llm: LLM | None = None, now: datetime | None = None) -> dict[str, int]:
    """Every user's briefing that is due now and not made yet: daily from the briefing hour, weekly on its weekday.
    Skipped (returns {}) while another process of this system is making them."""
    now = (now or datetime.now(KST)).astimezone(KST)
    hour = briefing_hour()
    if now.hour < hour:
        return {}
    period_to = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    due = ["daily"] + (["weekly"] if now.weekday() == briefing_weekday() else [])
    out = {"daily": 0, "weekly": 0}
    with store.connect() as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok", (f"{store.schema}:briefings",)).fetchone()["ok"]:
            return {}
        try:
            for cadence in due:
                with store.connect() as conn:
                    owners = conn.execute(
                        """SELECT owner, max(owner_name) AS name, max(owner_groups) AS groups, max(owner_clearance) AS clearance
                           FROM news_watches w WHERE cadence = %s
                             AND NOT EXISTS (SELECT 1 FROM news_briefings b WHERE b.owner = w.owner AND b.cadence = %s AND b.period_to = %s)
                           GROUP BY owner ORDER BY owner""", (cadence, cadence, period_to)).fetchall()
                for o in owners:
                    build(store, Watcher(o["owner"], o["name"] or "", tuple(o["groups"] or ()), o["clearance"] or 0), cadence,
                          brief=brief, kg=kg, llm=llm, now=now, period_to=period_to)
                    out[cadence] += 1
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"{store.schema}:briefings",))
    return out
