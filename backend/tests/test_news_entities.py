"""Entities and the request's word groups (news/entities.py, news/expand.py, store.search): a company is found by its
names as names of their own, never by a longer name or a namesake; a request's words are matched by their other
forms and most of them are enough. The articles are written for these tests (fictional or plainly made up)."""

import json
from datetime import datetime, timedelta

from app.library.workflows.kg.resolve import normalize
from app.library.workflows.news import entities, expand
from app.library.workflows.news.entities import Entity, count, entity_id
from app.library.workflows.news.feeds import KST
from app.library.workflows.news.text import Group, required

NOW = datetime(2026, 11, 20, 9, 0, tzinfo=KST)


def test_an_entity_has_the_knowledge_graphs_id():
    for name in ("삼성전자", "삼성전자(주)", "Neuro Edge Inc.", "㈜가온 반도체"):
        assert entity_id(name) == "org:" + normalize(name)


def test_a_name_counts_only_as_a_name_of_its_own():
    samsung = Entity.make("삼성전자", ["Samsung Electronics"], exclude=["삼성전자 서비스"])
    assert count(samsung, "삼성전자가 HBM 공급을 늘린다. 삼성전자의 점유율은…") == 2
    assert count(samsung, "Samsung Electronics said on Monday") == 1
    assert count(samsung, "삼성전자서비스 노조가 파업에 들어갔다") == 0  # a longer name
    assert count(samsung, "삼성전자 서비스센터 노조") == 0  # an excluded name, spelled with a space
    sk = Entity.make("SK", [])
    assert count(sk, "SK하이닉스가 실적을 냈다") == 0 and count(sk, "SK는 지주사다") == 1 and count(sk, "SKT 요금") == 0
    lg = Entity.make("LG", [])
    assert count(lg, "LG에너지솔루션 공장") == 0 and count(lg, "LG에서 밝혔다") == 1
    hynix = Entity.make("SK하이닉스", [])
    assert count(hynix, "SK 하이닉스, HBM4 양산") == 1  # spacing inside a name


def test_an_ambiguous_name_needs_its_context():
    edge = Entity.make("뉴로엣지", ["NeuroEdge"], context=["NPU", "반도체"], ambiguous=True)
    assert count(edge, "카페 뉴로엣지가 2호점을 열었다") == 0  # a namesake
    assert count(edge, "뉴로엣지가 NPU 신제품을 공개했다") == 1


def _article(conn, aid, title, summary="", days_ago=1):
    conn.execute("INSERT INTO news_outlets (domain, name) VALUES ('t.example', '가상일보') ON CONFLICT DO NOTHING")
    conn.execute("""INSERT INTO news_articles (id, url, outlet_domain, title, summary, content_level, published_at, discovered_at)
                    VALUES (%s, %s, 't.example', %s, %s, 'snippet', %s, %s)""",
                 (aid, f"https://t.example/{aid}", title, summary, NOW - timedelta(days=days_ago), NOW - timedelta(days=days_ago)))


def test_tagging_links_the_entitys_articles_and_search_finds_only_those(news_db):
    with news_db.connect() as conn:
        _article(conn, "a1", "삼성전자, HBM4 공급 확대", "삼성전자가 공급을 늘린다.")
        _article(conn, "a2", "삼성전자서비스 노조 파업", "삼성전자서비스 노조가 파업에 들어갔다.")
        _article(conn, "a3", "반도체 수출 증가", "Samsung Electronics 등 수출이 늘었다.")
        entities.upsert(conn, Entity.make("삼성전자", ["Samsung Electronics"]), source="watchlist")
    assert entities.tag(news_db, window_days=30, now=NOW) == {"org:삼성전자": 2}
    groups = expand.query_groups(news_db, "삼성전자")
    assert groups == [Group("삼성전자", ("삼성전자", "Samsung Electronics"), "org:삼성전자")]
    hits = news_db.search(groups, since=NOW - timedelta(days=7))
    assert [h["id"] for h in hits] == ["a1", "a3"]  # the headline match first; never 삼성전자서비스
    assert news_db.search(["삼성전자"], since=NOW - timedelta(days=7))[0]["id"] == "a1"  # plain words still work
    # Tagging again only looks at what is new; changed names look at everything again.
    with news_db.connect() as conn:
        _article(conn, "a4", "삼성전자 노조 협상", "삼성전자 노사가 협상한다.", days_ago=0)
        conn.execute("UPDATE news_articles SET discovered_at = %s WHERE id = 'a4'", (NOW + timedelta(minutes=5),))
    assert entities.tag(news_db, window_days=30, now=NOW + timedelta(minutes=10)) == {"org:삼성전자": 1}
    with news_db.connect() as conn:
        assert entities.upsert(conn, Entity.make("삼성전자", ["Samsung Electronics"]), source="watchlist") is False
        assert entities.upsert(conn, Entity.make("삼성전자", []), source="watchlist") is True
    assert entities.tag(news_db, window_days=30, now=NOW + timedelta(minutes=20)) == {"org:삼성전자": 2}  # a3 dropped
    assert {h["id"] for h in news_db.search(expand.query_groups(news_db, "삼성전자"), since=NOW - timedelta(days=7))} == {"a1", "a4"}


def test_tagging_misses_no_article_a_longer_run_saved_meanwhile(news_db, monkeypatch):
    """A collection run stamps its articles with its start time; a request that tagged after it started must not have
    moved the mark past them. And a batch boundary inside one run's articles (one `seen`) loses none of them."""
    with news_db.connect() as conn:
        entities.upsert(conn, Entity.make("가온반도체", []), source="watchlist")
    assert entities.tag(news_db, window_days=30, now=NOW) == {"org:가온반도체": 0}  # a request at NOW: mark NOW
    with news_db.connect() as conn:  # saved now by a run that started 5 minutes before the request
        _article(conn, "late", "가온반도체 증설", days_ago=0)
        conn.execute("UPDATE news_articles SET discovered_at = %s WHERE id = 'late'", (NOW - timedelta(minutes=5),))
    assert entities.tag(news_db, window_days=30, now=NOW - timedelta(minutes=5)) == {"org:가온반도체": 1}
    assert entities.tag(news_db, window_days=30, now=NOW + timedelta(minutes=1)) == {"org:가온반도체": 0}  # linked once
    monkeypatch.setattr(entities, "TAG_BATCH", 2)
    with news_db.connect() as conn:
        for i in range(5):
            _article(conn, f"run{i}", f"가온반도체 소식 {i}", days_ago=0)
        conn.execute("UPDATE news_articles SET discovered_at = %s WHERE id LIKE 'run%%'", (NOW + timedelta(minutes=2),))
    assert entities.tag(news_db, window_days=30, now=NOW + timedelta(minutes=3)) == {"org:가온반도체": 5}


def test_a_company_named_in_several_words_is_its_entity_and_must_be_in_the_article(news_db):
    with news_db.connect() as conn:
        _article(conn, "g1", "가온반도체 청주 공장 증설", "")
        _article(conn, "g2", "나래전자 청주 공장 증설", "")  # most of the words, another company
        entities.upsert(conn, Entity.make("가온반도체", ["GaOn Semi"]), source="watchlist")
    entities.tag(news_db, window_days=30, now=NOW)
    assert expand.query_groups(news_db, "GaOn Semi 증설")[0].entity == "org:가온반도체"  # two words, one company
    groups = expand.query_groups(news_db, "가온반도체 청주 증설")
    hits = news_db.search(groups, since=NOW - timedelta(days=7), min_match=required(len(groups)))
    assert [h["id"] for h in hits] == ["g1"]


def test_most_of_the_words_are_enough_and_the_best_match_comes_first(news_db):
    with news_db.connect() as conn:
        _article(conn, "b1", "가온반도체 청주 공장 증설", "")
        _article(conn, "b2", "가온반도체 청주 이전", "")
        _article(conn, "b3", "가온반도체 실적", "")
    words = [Group("가온반도체", ("가온반도체",)), Group("청주", ("청주",)), Group("증설", ("증설",))]
    assert required(len(words)) == 2
    hits = news_db.search(words, since=NOW - timedelta(days=7), min_match=required(len(words)))
    assert [h["id"] for h in hits] == ["b1", "b2"] and [h["matched"] for h in hits] == [3, 2]
    assert [h["id"] for h in news_db.search(words, since=NOW - timedelta(days=7))] == ["b1"]  # default: every group


def test_risk_words_and_the_models_words_widen_a_query(news_db):
    groups = expand.query_groups(news_db, "가온반도체 핵심인력 이탈")
    assert [g.term for g in groups] == ["가온반도체", "핵심인력"]  # 핵심인력 · 이탈: one kind of news, one group
    assert {"이직", "퇴사", "이탈"} <= set(groups[1].words)

    asked = []

    def ask(system, user):
        asked.append(user)
        return json.dumps({"가온반도체": ["GaOn Semi", "가온 반도체", "반도체"]}, ensure_ascii=False)

    # "가온 반도체" is the word itself, "반도체" a part of it (a broader word): neither is another form of it
    assert expand.query_groups(news_db, "가온반도체 증설", ask, now=NOW)[0].words == ("가온반도체", "GaOn Semi")
    assert len(asked) == 1  # kept: the same query never asks twice

    def broken(system, user):
        raise TimeoutError

    assert expand.query_groups(news_db, "나래전자", broken, now=NOW)[0].words == ("나래전자",)
    assert expand.query_groups(news_db, "나래전자", ask, now=NOW + timedelta(hours=1))[0].words == ("나래전자",)  # not yet
    assert len(asked) == 1
    assert expand.query_groups(news_db, "나래전자", ask, now=NOW + timedelta(days=2))  # asked again a day later
    assert len(asked) == 2


def test_a_company_request_in_other_words_finds_the_article(news_db, monkeypatch):
    """The benchmark's N2: "K바이오 핵심인력 이탈" — the article says 핵심 연구인력 · 이직, never 핵심인력."""
    from app.library.tools import run_news_briefing as briefing_tool
    from app.systems.group.tools.run_news_briefing import run_news_briefing as group_news

    monkeypatch.setattr(briefing_tool, "_llm", lambda: None)
    out = group_news.invoke({"query": "K바이오 핵심인력 이탈"})
    ids = [a["id"] for t in out["topics"] for a in t["articles"]]
    assert "NEWS-G-2026-10-05-01" in ids
    assert out["coverage"]["search"]["groups_required"] == 2
    risk = group_news.invoke({"query": "K바이오 핵심인력 이탈", "company": "K바이오", "purpose": "risk", "topics": ["핵심인력"]})
    assert [r["category"] for r in risk["company_risk"]["risks"]] == ["key_personnel"]


def test_the_collector_runs_each_schema_and_tags_the_entities(news_db, tmp_path, capsys):
    from app.library.workflows.news import collect

    feeds = tmp_path / "feeds.json"
    feeds.write_text('{"feeds": []}', encoding="utf-8")
    with news_db.connect() as conn:
        _article(conn, "c1", "가온반도체 증설", days_ago=0)
        conn.execute("UPDATE news_articles SET published_at = now(), discovered_at = now() - interval '1 minute'")
        entities.upsert(conn, Entity.make("가온반도체", []), source="watchlist")
    assert collect.main(["--schema", news_db.schema, "--schema", news_db.schema, "--feeds", str(feeds)]) == 0
    done = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[done]")]
    assert len(done) == 2  # every schema named, in turn
    assert '"tagged": {"org:가온반도체": 1}' in done[0] and '"tagged": {"org:가온반도체": 0}' in done[1]  # only new articles


def test_a_companys_articles_are_narrowed_by_the_requests_topic_when_enough_have_it(news_db):
    from app.library.workflows.news.fetch import Fetcher
    from app.library.workflows.news.pipeline import Budget, gather
    from tests.test_news_pipeline import FakeWeb

    with news_db.connect() as conn:
        for i, title in enumerate(("가온반도체 HBM4 엔비디아 공급 계약", "가온반도체, 청주에 HBM 패키징 라인", "HBM 수율 개선한 가온반도체 신공정")):
            _article(conn, f"h{i}", title, "")
        _article(conn, "e1", "가온반도체 청주 공장 준공", "")
        _article(conn, "e2", "가온반도체 노조 협상", "")
        entities.upsert(conn, Entity.make("가온반도체", []), source="watchlist")
    run = {"embedder": None, "days": 7, "budget": Budget(seconds=5), "now": NOW}
    web = Fetcher(FakeWeb({}), host_gap=0)  # the pages are gone (404): the articles keep their feed data
    out = gather(news_db, [], web, "가온반도체", focus="가온반도체 HBM 최근 소식", **run)
    assert {a["id"] for a in out["articles"]} == {"h0", "h1", "h2"}
    assert out["coverage"]["search"]["focus"] == ["hbm"] and out["coverage"]["search"]["focused"] is True  # 최근 · 소식: any news
    few = gather(news_db, [], web, "가온반도체", focus="가온반도체 준공", **run)  # one article: too few, the company's all stay
    assert len(few["articles"]) == 5 and few["coverage"]["search"]["focused"] is False
    risk = gather(news_db, [], web, "가온반도체", focus="가온반도체 핵심인력 이탈 리스크", **run)  # kinds of risk never narrow
    assert len(risk["articles"]) == 5 and "focus" not in risk["coverage"]["search"]
