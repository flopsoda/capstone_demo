"""manage_news_watchlist — this system's instance, bound to its news store and its Enterprise KG (the briefings' So-What
reads the company records the user may read). NEWS_WATCH.run_due is the app's background briefing job."""

from __future__ import annotations

from ....library.tools.manage_news_watchlist import make_news_watch
from .. import KG_STORE, NEWS_STORE

NEWS_WATCH = make_news_watch(NEWS_STORE, KG_STORE)
manage_news_watchlist = NEWS_WATCH.tool
