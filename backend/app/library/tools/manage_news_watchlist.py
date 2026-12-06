"""manage_news_watchlist — agent-visible Tool over the news_watch workflow (app/library/workflows/news_watch.py): the
user's watched companies and topics, and the briefings made for them; and the background job that makes the daily and
weekly briefings (`run_due`), which shares the same parts.

Shared library: a system binds it with make_news_watch(NEWS_STORE, KG_STORE) and registers `.tool` in its Registry;
its app hands `.run_due` to the background jobs (jobs.py). Who the list belongs to is the run's principal
(meeting_access.current_viewer), never a model argument. A subject's news comes from the same news briefing workflow
the run_news_briefing Tool runs (a company by its entity, with its risks when the watch asks for them).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, tool

from ..workflows import news_briefing
from ..workflows import news_watch as workflow
from ..workflows.meeting_store import StoreUnavailable
from ..workflows.news.feeds import DEFAULT_FEEDS
from ..workflows.news.fetch import Fetcher
from ..workflows.news.store import NewsStore
from . import evidence_items
from . import run_news_briefing as briefing_tool  # its _llm(), load_feeds and default_embedder: one place for each
from .meeting_access import current_viewer

TOOL_NAME = "manage_news_watchlist"


@dataclass
class NewsWatch:
    store: NewsStore | None
    kg: Any = None
    feeds: Path = DEFAULT_FEEDS
    fetcher: Fetcher | None = None
    tool: BaseTool | None = None

    def brief(self, watch: dict[str, Any], days: int) -> dict[str, Any]:
        """One watched subject's news over the last `days` (the news briefing workflow, collection included)."""
        llm = briefing_tool._llm()
        return news_briefing.run_news_briefing(
            watch["subject"], store=self.store, feeds=briefing_tool.load_feeds(self.feeds), fetcher=self.fetcher or Fetcher(),
            purpose=watch["purpose"], days=days, limit=workflow.MAX_TOPICS, llm=llm, embedder=briefing_tool.default_embedder(),
            company=watch.get("entity_name"), risk_topics=list(watch.get("risk_topics") or []), ask=llm)

    def run_due(self) -> dict[str, int]:
        """The background job's pass (jobs.py)."""
        if self.store is None or not self.store.configured():
            return {}
        return workflow.run_due(self.store, brief=self.brief, kg=self.kg, llm=briefing_tool._llm())


def make_news_watch(store: NewsStore | None, kg: Any = None, *, feeds: Path = DEFAULT_FEEDS, fetcher: Fetcher | None = None) -> NewsWatch:
    watch = NewsWatch(store, kg, feeds, fetcher)

    @tool(TOOL_NAME)
    def manage_news_watchlist(action: str, subject: str | None = None, kind: str = "topic", aliases: list[str] | None = None,
                              purpose: str = "general", topics: list[str] | None = None, cadence: str = "daily",
                              refresh: bool = False) -> dict[str, Any]:
        """요청한 사용자의 뉴스 관심 목록(지켜볼 기업 · 주제)과 정기 뉴스 브리핑을 다룬다. 관심 대상마다 매일 아침(또는 매주 월요일 아침)
    지난 기간의 주요 소식 · 리스크와 '우리에게 어떤 의미인가'(회사 기록의 결정 · 전제와 연결, 근거 번호와 결정 ref)를 담은 브리핑이
    만들어지고, 출처는 번호마다 매체 · 날짜 · 제목 · 링크로 붙는다.

    Args:
        action: "list"(관심 목록과 브리핑 시각), "add"(추가, 같은 대상이면 설정 변경), "remove"(삭제),
            "briefing"(이 사용자의 최근 브리핑; 없거나 하루가 지났으면 지금 만든다).
        subject: 지켜볼 대상 (예: "삼성전자", "HBM 시장", "AI 반도체 수출 규제"). add · remove에 필요.
        kind: "company"(특정 기업: 그 기업 이름이 따로 쓰인 기사만, 이름이 겹치는 다른 회사는 제외) 또는 "topic"(산업 · 시장 · 규제 등 주제).
        aliases: kind="company"일 때 같은 기업을 가리키는 다른 이름 (예: ["Samsung Electronics"]). 확실한 것만 넣는다.
        purpose: "general"(동향) 또는 "risk"(리스크 점검: 기업이면 리스크 항목도 브리핑에).
        topics: purpose="risk"에서 우선 볼 리스크 주제 (예: ["법적 분쟁", "핵심인력"]).
        cadence: "daily"(매일 아침) 또는 "weekly"(매주 월요일 아침).
        refresh: action="briefing"에서 저장된 브리핑 대신 지금 새로 만든다.
    """
        if watch.store is None:
            return {"error": "이 system에는 뉴스 저장소가 연결되어 있지 않습니다."}
        try:
            return evidence_items.recorded(workflow.manage(
                watch.store, current_viewer(), action, subject=subject, kind=kind, aliases=aliases, purpose=purpose, topics=topics,
                cadence=cadence, refresh=refresh, brief=watch.brief, kg=watch.kg, llm=briefing_tool._llm()), evidence_items.news_watch)
        except StoreUnavailable as e:
            return {"error": str(e)}

    watch.tool = manage_news_watchlist
    return watch
