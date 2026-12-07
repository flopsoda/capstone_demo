"""Watchlists and the briefings made for them (news_watch.py): the list is the user's own, a company is watched as an
entity, a briefing numbers its sources (and says when one outlet alone reports a story) and ties the news to the company's records (KG) with refs it was given, the job
makes each user's daily / weekly briefing once. The news itself comes from a fake `brief` here, except the last test
(the real news briefing workflow over K Electronics' registered articles)."""

import json
from datetime import datetime, timedelta

import pytest

from app.library.workflows import news_watch
from app.library.workflows.meeting_store import Viewer
from app.library.workflows.news import entities
from app.library.workflows.news.entities import Entity
from app.library.workflows.news.feeds import KST

NOW = datetime(2026, 11, 17, 8, 30, tzinfo=KST)  # a Tuesday
CEO = Viewer("ceo@example.com", "김대표", frozenset({"executive"}), 4, True)


def article(aid, title, outlet="가상일보", date="2026-11-17"):
    return {"id": aid, "title": title, "outlet": outlet, "date": date, "url": f"https://t.example/{aid}"}


def fake_brief(calls=None):
    def brief(watch, days):
        if calls is not None:
            calls.append((watch["subject"], days, watch.get("entity_name")))
        if watch["subject"] == "조용한주제":
            return {"topics": [], "so_what": ""}
        return {"so_what": "공급 다변화가 과제다.", "topics": [
            {"summary": f"{watch['subject']} 최대 고객 공급계약 중단", "impact": "negative", "importance": 80,
             "key_facts": ["매출 46% 고객"], "articles": [article("a1", "공급계약 중단"), article("a2", "공급 중단 후속", "모의경제")],
             "verification": {"status": "confirmed", "label": "확인됨 (독립 보도 2곳)"}},
            {"summary": f"{watch['subject']} 신공장 착공", "impact": "positive", "importance": 50, "key_facts": [],
             "articles": [article("a1", "공급계약 중단")],  # the same source again: the same number
             "verification": {"status": "single_source", "label": "단독 보도"}},
        ], "company_risk": {"risks": [
            {"label": "고객 집중도", "level": "HIGH", "headline": "공급계약 중단", "trend": "확대",  # a topic above reports it
             "source": {"id": "a1", "date": "2026-11-17", "name": "가상일보"}},
            {"label": "핵심인력", "level": "MEDIUM", "headline": "CTO 사임", "trend": "단일 보도",
             "source": {"id": "a9", "date": "2026-11-16", "name": "모의경제"}}]}}
    return brief


class FakeKG:
    def __init__(self):
        self.asked = []

    def query(self, viewer, query, names):
        self.asked.append((viewer.email, viewer.clearance, query, names))
        return {"found": True, "decisions": [
            {"ref": "MTG-2026-11-03-01-D1", "statement": "뉴로엣지 인수 본실사 진입", "status": "active",
             "meeting": {"date": "2026-11-03", "title": "경영회의"},
             "premises": [{"ref": "P1", "statement": "알파모바일 공급계약 유지", "status": "holding"}]},
            {"ref": "MTG-2026-10-01-01-D2", "statement": "예전 결정", "status": "superseded", "meeting": {}}],
            "reported_facts": [], "assessed_impacts": []}


def test_the_list_is_each_users_own_and_a_company_is_watched_as_an_entity(news_db):
    out = news_watch.manage(news_db, CEO, "add", subject="가온반도체", kind="company", aliases=["GaOn Semi"], purpose="risk",
                            topics=["주요 고객"], now=NOW)
    assert out["added"] == "가온반도체"
    assert out["watches"] == [{"subject": "가온반도체", "kind": "company", "purpose": "risk", "cadence": "daily",
                               "names": ["가온반도체", "GaOn Semi"], "risk_topics": ["주요 고객"]}]
    news_watch.manage(news_db, CEO, "add", subject="HBM 시장", cadence="weekly", now=NOW)
    assert [w["subject"] for w in news_watch.manage(news_db, CEO, "list")["watches"]] == ["가온반도체", "HBM 시장"]
    other = Viewer("cfo@example.com", "", frozenset(), 2, True)
    assert news_watch.manage(news_db, other, "list")["watches"] == []  # someone else's list
    removed = news_watch.manage(news_db, CEO, "remove", subject="hbm 시장")
    assert removed["removed"] == "hbm 시장" and [w["subject"] for w in removed["watches"]] == ["가온반도체"]
    with news_db.connect() as conn:
        entity = conn.execute("SELECT * FROM news_entities WHERE id = 'org:가온반도체'").fetchone()
    assert entity["aliases"] == ["가온반도체", "GaOn Semi"] and entity["source"] == "watchlist" and entity["tagged_until"] is not None


def test_who_may_change_a_list(news_db):
    anonymous = Viewer(None, "", frozenset(), 0, True)
    assert "로그인" in news_watch.manage(news_db, anonymous, "add", subject="가온반도체")["error"]
    peer = Viewer("ceo@example.com", "", frozenset(), 4, False)  # over A2A or a look-up-only delegation
    assert "바꿀 수 없습니다" in news_watch.manage(news_db, peer, "add", subject="가온반도체")["error"]
    assert news_watch.manage(news_db, peer, "list")["watches"] == []  # reading is fine
    assert "action" in news_watch.manage(news_db, CEO, "delete")["error"]


def test_a_briefing_numbers_its_sources_and_names_the_records_it_relates_to(news_db):
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", purpose="risk", now=NOW)
    news_watch.manage(news_db, CEO, "add", subject="조용한주제", now=NOW)
    kg, calls = FakeKG(), []
    row = news_watch.build(news_db, news_watch.Watcher("ceo@example.com", "김대표", ("executive",), 4), "daily",
                           brief=fake_brief(calls), kg=kg, llm=None, now=NOW)
    assert calls == [("뉴로엣지", 1, "뉴로엣지"), ("조용한주제", 1, None)]  # a company by its entity
    assert kg.asked[0] == ("ceo@example.com", 4, "뉴로엣지", ["뉴로엣지"])  # the records the user may read
    content = row["content"]
    assert [c["n"] for c in content["citations"]] == [1, 2, 3] and content["citations"][0]["url"] == "https://t.example/a1"
    first = content["subjects"][0]
    assert [t["cites"] for t in first["topics"]] == [[1, 2], [1]]
    assert [(r["headline"], r["cites"]) for r in first["risks"]] == [("CTO 사임", [3])]  # only a risk no topic reports
    assert first["so_what_method"] == "rule" and first["so_what_refs"] == ["MTG-2026-11-03-01-D1"]  # active decisions only
    assert "관련 회사 기록(영향 판정 아님): MTG-2026-11-03-01-D1" in first["so_what"]
    text = row["text"]
    assert "[뉴로엣지]" in text and "- 리스크 핵심인력 중간: CTO 사임 — 단일 보도 [3]" in text
    assert "뉴로엣지 최대 고객 공급계약 중단 (부정) [1][2]" in text and "[조용한주제]\n- 이 기간에 새 소식이 없습니다." in text
    assert "뉴로엣지 신공장 착공 (긍정, 단독 보도) [1]" in text  # one outlet only: said so (news_briefing.verification)
    assert "[1] 가상일보 2026-11-17 「공급계약 중단」 https://t.example/a1" in text
    assert "**" not in text and "#" not in text  # plain text for the chat and mail


def test_the_models_so_what_keeps_only_given_sources_and_refs(news_db):
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", now=NOW)

    def llm(system, user):
        assert "MTG-2026-11-03-01-D1" in user and "전제 P1" in user and "[1][2]" in user
        return json.dumps({"so_what": "공급 중단[1]은 MTG-2026-11-03-01-D1의 전제 P1을 흔든다[7].",
                           "refs": ["MTG-2026-11-03-01-D1", "MTG-9999"]}, ensure_ascii=False)

    row = news_watch.build(news_db, news_watch.Watcher("ceo@example.com"), "daily", brief=fake_brief(), kg=FakeKG(), llm=llm, now=NOW)
    s = row["content"]["subjects"][0]
    assert s["so_what"] == "공급 중단[1]은 MTG-2026-11-03-01-D1의 전제 P1을 흔든다." and s["so_what_refs"] == ["MTG-2026-11-03-01-D1"]
    assert s["so_what_method"] == "llm"


def test_briefing_action_reuses_the_latest_and_makes_one_when_stale(news_db):
    assert news_watch.manage(news_db, CEO, "briefing", brief=fake_brief(), now=NOW)["briefing"] is None  # nothing watched
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", now=NOW)
    calls = []
    first = news_watch.manage(news_db, CEO, "briefing", brief=fake_brief(calls), now=NOW)["briefing"]
    again = news_watch.manage(news_db, CEO, "briefing", brief=fake_brief(calls), now=NOW + timedelta(hours=1))["briefing"]
    assert first["id"] == again["id"] and len(calls) == 1 and first["cadence"] == "now"
    fresh = news_watch.manage(news_db, CEO, "briefing", brief=fake_brief(calls), refresh=True, now=NOW + timedelta(hours=2))["briefing"]
    assert fresh["id"] != first["id"] and len(calls) == 2


def test_a_briefing_is_shown_only_with_the_access_it_was_made_with(news_db, monkeypatch):
    """A briefing quotes decisions the user's clearance allowed when it was made: lowered since, the user gets a new one,
    and the scheduled briefings use the new access from then on."""
    monkeypatch.setenv("NEWS_BRIEFING_HOUR", "7")
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", now=NOW)
    kg = FakeKG()
    news_watch.run_due(news_db, brief=fake_brief(), kg=kg, now=NOW)  # made with clearance 4
    lowered = Viewer("ceo@example.com", "김대표", frozenset({"executive"}), 2, True)
    shown = news_watch.manage(news_db, lowered, "briefing", brief=fake_brief(), kg=kg, now=NOW + timedelta(minutes=30))["briefing"]
    assert shown["cadence"] == "now" and [a[1] for a in kg.asked] == [4, 2]  # made again, with clearance 2
    same = news_watch.manage(news_db, lowered, "briefing", brief=fake_brief(), kg=kg, now=NOW + timedelta(hours=1))["briefing"]
    assert same["id"] == shown["id"] and len(kg.asked) == 2  # the same access: the stored one
    with news_db.connect() as conn:
        assert conn.execute("SELECT owner_clearance FROM news_watches").fetchone()["owner_clearance"] == 2


def test_a_users_aliases_do_not_change_the_company_datas_entity(news_db):
    with news_db.connect() as conn:
        entities.upsert(conn, Entity.make("뉴로엣지", ["NeuroEdge"]), source="company_data")
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", aliases=["엣지"], now=NOW)
    with news_db.connect() as conn:
        assert conn.execute("SELECT aliases FROM news_entities WHERE id = 'org:뉴로엣지'").fetchone()["aliases"] == ["뉴로엣지", "NeuroEdge"]


def test_the_job_makes_each_users_briefing_once_when_due(news_db, monkeypatch):
    monkeypatch.setenv("NEWS_BRIEFING_HOUR", "7")
    monkeypatch.setenv("NEWS_BRIEFING_WEEKDAY", "1")  # Tuesday, like NOW
    news_watch.manage(news_db, CEO, "add", subject="뉴로엣지", kind="company", now=NOW)
    news_watch.manage(news_db, Viewer("cfo@example.com", "", frozenset(), 2, True), "add", subject="HBM 시장", cadence="weekly", now=NOW)
    calls = []
    assert news_watch.run_due(news_db, brief=fake_brief(calls), now=NOW.replace(hour=6)) == {}  # before the hour
    assert news_watch.run_due(news_db, brief=fake_brief(calls), now=NOW) == {"daily": 1, "weekly": 1}
    assert news_watch.run_due(news_db, brief=fake_brief(calls), now=NOW + timedelta(hours=3)) == {"daily": 0, "weekly": 0}
    assert sorted(calls) == [("HBM 시장", 7, None), ("뉴로엣지", 1, "뉴로엣지")]
    with news_db.connect() as conn:
        rows = conn.execute("SELECT owner, cadence, period_from, period_to FROM news_briefings ORDER BY owner").fetchall()
    assert [(r["owner"], r["cadence"]) for r in rows] == [("ceo@example.com", "daily"), ("cfo@example.com", "weekly")]
    assert rows[1]["period_to"] == NOW.replace(hour=7, minute=0) and rows[1]["period_to"] - rows[1]["period_from"] == timedelta(days=7)


def test_a_watched_companys_briefing_over_the_registered_news(news_db, monkeypatch):
    """The real news briefing workflow (no model): K Electronics' 11/17 supply cut is the day's news about 뉴로엣지."""
    from app.library.tools import run_news_briefing as briefing_tool
    from app.library.workflows.news.fetch import Fetcher
    from app.library.workflows.news_briefing import run_news_briefing
    from app.systems.k_electronics import NEWS_STORE

    def brief(watch, days):
        return run_news_briefing(watch["subject"], store=NEWS_STORE, feeds=[], fetcher=Fetcher(), purpose=watch["purpose"], days=days,
                                 limit=3, company=watch.get("entity_name"), risk_topics=list(watch["risk_topics"]),
                                 now=datetime(2026, 11, 17, 18, 0, tzinfo=KST))

    monkeypatch.setattr(briefing_tool, "_llm", lambda: None)
    out = news_watch.manage(NEWS_STORE, CEO, "add", subject="NeuroEdge", kind="company", purpose="risk", now=NOW)
    assert out["watches"][0]["names"] == ["뉴로엣지", "NeuroEdge"]  # the company data's entity, found by its English name
    row = news_watch.build(NEWS_STORE, news_watch.Watcher("ceo@example.com"), "daily", brief=brief, now=NOW)
    s = row["content"]["subjects"][0]
    assert [c["id"] for c in row["content"]["citations"]] == ["NEWS-2026-11-17-01"]
    assert [t["cites"] for t in s["topics"]] == [[1]] and s["risks"] == []  # the risk's story is the topic: told once
    assert "공급계약 중단" in row["text"]
    assert "NEWS" not in row["text"] and "[1]" in row["text"]  # sources by number, not by internal id


def test_the_tool_acts_for_the_runs_user_only(news_db):
    from app.systems.k_electronics.tools.manage_news_watchlist import manage_news_watchlist

    assert "로그인" in manage_news_watchlist.invoke({"action": "add", "subject": "뉴로엣지", "kind": "company"})["error"]
    assert not {"owner", "email", "viewer", "principal"} & set(manage_news_watchlist.args)
