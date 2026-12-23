"""Collection and accounting are independent of the model and of Telegram."""
import asyncio
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import delete, func, select

from roaring_kittens.db.tables import news_polls
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.repository import insert_stories
from roaring_kittens.news.routing import FRESH, classify
from roaring_kittens.news.rss import fetch_feed
from roaring_kittens.news.sources import CROWD_SOURCES, SOURCES

log = structlog.get_logger()


async def _store(factory, source, raw, aliases, now) -> list[NewsItem]:
    relevant = [i for i in raw if classify(i, aliases, now)]
    async with factory() as session:
        new, repeats = await insert_stories(session, relevant)
        fresh = [i for i in new if now - i.published_at <= FRESH]
        counts = dict(source=source, ok=bool(raw), fetched=len(raw), relevant=len(relevant),
                      inserted=len(new), repeats=repeats, stale=len(new) - len(fresh))
        await session.execute(news_polls.insert().values(**counts))
        await session.commit()
    lag = [int((now - i.published_at).total_seconds()) for i in fresh]
    log.info("news_polled", **counts, fresh=len(fresh), max_lag_s=max(lag, default=None))
    return fresh if source not in CROWD_SOURCES else []


async def collect(deps, crowd: bool | None = None) -> list[NewsItem]:
    feeds = [(s, u) for s, u in SOURCES if crowd is None or (s in CROWD_SOURCES) == crowd]
    results = await asyncio.gather(*(fetch_feed(url, source=s) for s, url in feeds),
                                   return_exceptions=True)
    now = datetime.now(timezone.utc)
    aliases = deps.universe.alias_map()
    fresh = []
    for (source, _), raw in zip(feeds, results, strict=True):
        if isinstance(raw, BaseException):
            log.warning("news_parse_failed", source=source, error=type(raw).__name__)
            raw = []
        try:
            fresh.extend(await _store(deps.session_factory, source, raw, aliases, now))
        except Exception:
            log.exception("news_store_failed", source=source)
    log.info("news_poll_done", fresh_facts=len(fresh))
    return sorted(fresh, key=lambda i: i.published_at, reverse=True)


async def unavailable_sources(factory, now: datetime) -> list[str]:
    """A working feed can have no matching companies, particularly overnight."""
    async with factory() as session:
        await session.execute(delete(news_polls).where(
            news_polls.c.checked_at < now - timedelta(days=14)))
        first = await session.scalar(select(func.min(news_polls.c.checked_at)))
        ok = set(await session.scalars(select(news_polls.c.source).where(
            news_polls.c.checked_at >= now - timedelta(minutes=20), news_polls.c.ok)))
        await session.commit()
    if first and first > now - timedelta(minutes=20):
        return []
    return [s for s, _ in SOURCES if s not in ok and s not in CROWD_SOURCES]
