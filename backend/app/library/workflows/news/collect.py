"""Scheduled collection — the same ingest() the Tools run, over every feed, with a bigger budget.
Run it from cron / the OS scheduler, or keep it running with --watch:

    cd backend
    .venv/bin/python -m app.library.workflows.news.collect --schema kelec_news            # K Electronics
    .venv/bin/python -m app.library.workflows.news.collect --schema grp_news --schema kelec_news --watch 30
                                                                                          # both systems, every 30 min

Articles are stored in each system's news schema (NEWS_DATABASE_URL, else MEETINGS_DATABASE_URL in
backend/.env), embedded for semantic search (embed.py; skipped when the model is off or down) and
tagged with the system's entities (entities.py: its companies, the subjects its users watch).
Requests then find them in the store: collection is not tied to any query, and the events and
analyses are made when a request (or a watchlist briefing) asks about a subject. `--embed-only` embeds what the store holds
without polling (e.g. once after the first start, for the articles registered from data/news.json).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from . import entities
from .embed import default_embedder
from .feeds import DEFAULT_FEEDS, KST, load_feeds
from .fetch import Fetcher
from .pipeline import SCHEDULED_BUDGET, Budget, embed_new, ingest, lookback_days
from .store import NewsStore


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="news.collect", description="언론사 RSS · 뉴스 sitemap에서 기사를 모아 system의 뉴스 저장소에 쌓습니다.")
    p.add_argument("--schema", required=True, action="append",
                   help="system의 뉴스 schema (K전자 kelec_news, 그룹 grp_news). 여러 번 주면 차례로 모두 수집")
    p.add_argument("--feeds", type=Path, default=DEFAULT_FEEDS, help="피드 목록 JSON (기본: news/feeds.json)")
    p.add_argument("--days", type=int, default=3, help="며칠 전 기사까지 본문을 가져올지 (기본 3)")
    p.add_argument("--pages", type=int, default=SCHEDULED_BUDGET.bodies, help="한 번에 가져올 기사 본문 수 상한")
    p.add_argument("--seconds", type=float, default=SCHEDULED_BUDGET.seconds, help="한 번 실행의 시간 상한(초)")
    p.add_argument("--watch", type=float, default=0, help="N분마다 반복 (0이면 한 번만)")
    p.add_argument("--embed-only", action="store_true", help="수집 없이 저장된 기사 중 임베딩이 없는 것만 임베딩")
    a = p.parse_args(argv)
    try:
        from dotenv import load_dotenv

        load_dotenv(Path(__file__).resolve().parents[4] / ".env")
    except ImportError:
        pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    stores, feeds, fetcher, embedder = [NewsStore(x) for x in a.schema], load_feeds(a.feeds), Fetcher(), default_embedder()
    budget = Budget(seconds=a.seconds, bodies=a.pages, workers=SCHEDULED_BUDGET.workers, embeds=SCHEDULED_BUDGET.embeds,
                    embed_seconds=SCHEDULED_BUDGET.embed_seconds)
    if a.embed_only:
        if embedder is None:
            print("[embed] NEWS_EMBED_MODEL=none: nothing to do", flush=True)
            return 0
        failed = False
        for store in stores:
            stats = embed_new(store, embedder, since=None, budget=budget)
            print(f"[done] {store.schema} {json.dumps(stats, ensure_ascii=False)}", flush=True)
            failed = failed or bool(stats.get("embed_error"))
        return 1 if failed else 0
    while True:
        for store in stores:
            try:
                started = datetime.now(KST)
                stats = ingest(store, feeds, fetcher, terms=None, days=a.days, budget=budget, trigger="scheduled",
                               embedder=embedder, now=started,
                               log=lambda stage, detail: print(f"[{stage}] {json.dumps(detail, ensure_ascii=False)}", flush=True))
                tagged = entities.tag(store, window_days=lookback_days(), now=started)
                keys = ("discovered", "pages_tried", "page_results", "embedded", "embed_waiting", "embed_error", "seconds")
                done = {k: stats[k] for k in keys if k in stats}
                print(f"[done] {store.schema} {json.dumps({**done, 'tagged': tagged}, ensure_ascii=False)}", flush=True)
            except Exception as e:  # one system's store failing never stops the others or the next round
                print(f"[error] {store.schema} {type(e).__name__}: {e}", flush=True)
                if not a.watch:
                    return 1
        if not a.watch:
            return 0
        time.sleep(a.watch * 60)

if __name__ == "__main__":
    raise SystemExit(main())
