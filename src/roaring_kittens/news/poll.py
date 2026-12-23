"""Collection and accounting are independent of the model and of Telegram."""
import asyncio
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import delete, func, select

from roaring_kittens.db.tables import news_polls
from roaring_kittens.news.reaction_job import capture
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.repository import insert_stories
from roaring_kittens.news.routing import FRESH, classify
from roaring_kittens.news.rss import fetch_feed
from roaring_kittens.news.sources import CROWD_SOURCES, SOURCES

log = structlog.get_logger()


async def _store(factory, source, raw, aliases, now, top=None) -> list[NewsItem]:
    relevant = [i for i in raw if classify(i, aliases, now)]
    stamps = [i.published_at for i in raw if i.published_at <= now]
    async with factory() as session:
        previous = await session.scalar(select(news_polls.c.newest).where(
            news_polls.c.source == source, news_polls.c.ok,
        ).order_by(news_polls.c.checked_at.desc()).limit(1))
        # A non-overlapping time window is evidence of a possible gap, not proof.
        rotated = bool(previous and stamps and min(stamps) > previous)
        new, repeats = await insert_stories(session, relevant)
        fresh = [i for i in new if now - i.published_at <= FRESH]
        tracked = 0
        if fresh and source not in CROWD_SOURCES:
            try:
                async with session.begin_nested():
                    tracked = await capture(session, fresh, top or {})
            except Exception:
                log.exception("news_reaction_capture_failed", source=source)
        counts = dict(source=source, ok=bool(stamps), fetched=len(raw), relevant=len(relevant),
                      rotated=rotated,
                      inserted=len(new), repeats=repeats, stale=len(new) - len(fresh))
        await session.execute(news_polls.insert().values(newest=max(stamps, default=None), **counts))
        await session.commit()
    lag = [int((now - i.published_at).total_seconds()) for i in fresh]
    log.info("news_polled", **counts, fresh=len(fresh), max_lag_s=max(lag, default=None),
             tracked=tracked)
    return fresh if source not in CROWD_SOURCES else []


async def collect(deps, crowd: bool | None = None) -> list[NewsItem]:
    feeds = [(s, u) for s, u in SOURCES if crowd is None or (s in CROWD_SOURCES) == crowd]
    results = await asyncio.gather(*(fetch_feed(url, source=s) for s, url in feeds),
                                   return_exceptions=True)
    now = datetime.now(timezone.utc)
    aliases = deps.universe.alias_map()
    from roaring_kittens.scanner import SCAN_TOP_N
    top = {i.ticker: i.figi for i in deps.universe.top_by_weight(SCAN_TOP_N)}
    fresh = []
    for (source, _), raw in zip(feeds, results, strict=True):
        if isinstance(raw, BaseException):
            log.warning("news_parse_failed", source=source, error=type(raw).__name__)
            raw = []
        try:
            fresh.extend(await _store(deps.session_factory, source, raw, aliases, now, top))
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
