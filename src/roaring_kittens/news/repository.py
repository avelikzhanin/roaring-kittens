from datetime import datetime, timezone

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from roaring_kittens.db.tables import news_events, news_impacts
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.routing import WINDOW, story_key
from roaring_kittens.news.sources import CROWD_SOURCES


def from_row(row) -> NewsItem:
    return NewsItem(source=row.source, url=row.url, headline=row.headline,
                    body=row.body, tickers=list(row.tickers), market_topic=row.market_topic,
                    published_at=row.published_at if row.utc_verified else row.fetched_at,
                    observed_only=not row.utc_verified)


async def insert_stories(session: AsyncSession, items: list[NewsItem]) -> tuple[list[NewsItem], int]:
    """Archive each URL once. Only one representative goes into real-time processing."""
    if not items:
        return [], 0
    by_url = {i.url: i for i in reversed(items)}
    # Serialize the short check-and-mark operation across concurrent workers.
    await session.execute(select(func.pg_advisory_xact_lock(6382072)))
    stmt = insert(news_events).values([
        dict(published_at=i.published_at, tickers=i.tickers, source=i.source,
             headline=i.headline, body=i.body, url=i.url, market_topic=i.market_topic,
             utc_verified=True)
        for i in by_url.values()
    ]).on_conflict_do_nothing(index_elements=["url"]).returning(news_events.c.url)
    inserted = set((await session.scalars(stmt)).all())
    if not inserted:
        return [], 0
    rows = (await session.execute(select(news_events).where(
        news_events.c.fetched_at >= datetime.now(timezone.utc) - WINDOW,
        news_events.c.is_repeat.is_(False), news_events.c.url.notin_(inserted)
    ))).all()
    seen = {story_key(from_row(row)) for row in rows}
    unique, repeats = [], []
    for item in sorted((by_url[u] for u in inserted), key=lambda i: (i.published_at, i.url),
                       reverse=True):
        key = story_key(item)
        if key in seen:
            repeats.append(item.url)
        else:
            unique.append(item)
            seen.add(key)
    if repeats:
        await session.execute(update(news_events).where(
            news_events.c.url.in_(repeats)).values(is_repeat=True))
    return unique, len(repeats)


async def save_news(session: AsyncSession, items: list[NewsItem]) -> list[str]:
    unique, _ = await insert_stories(session, items)
    return [i.url for i in unique]


async def get_news_for_tickers(session: AsyncSession, tickers: list[str],
                               since: datetime, limit: int = 50, *,
                               crowd: bool = False) -> list[NewsItem]:
    source = news_events.c.source.in_(CROWD_SOURCES)
    # Legacy MSK workers converted a UTC struct_time twice. Do not rewrite the archive.
    when = case((news_events.c.utc_verified, news_events.c.published_at),
                else_=news_events.c.fetched_at)
    stmt = select(news_events).where(
        when >= since, news_events.c.tickers.overlap(tickers),
        news_events.c.is_repeat.is_(False), source if crowd else ~source,
    ).order_by(when.desc()).limit(limit)
    return [from_row(row) for row in (await session.execute(stmt)).all()]


async def market_news(session, since: datetime, limit: int = 5, *, broad_only=False) -> list[NewsItem]:
    stmt = select(news_events).where(
        news_events.c.published_at >= since, news_events.c.market_topic.is_not(None),
        news_events.c.is_repeat.is_(False), ~news_events.c.source.in_(CROWD_SOURCES),
    ).order_by(news_events.c.published_at.desc()).limit(limit)
    if broad_only:
        stmt = stmt.where(func.cardinality(news_events.c.tickers) == 0)
    return [from_row(row) for row in (await session.execute(stmt)).all()]


async def record_impact(session, ticker: str, item: NewsItem, check) -> None:
    event_id = select(news_events.c.id).where(news_events.c.url == item.url).scalar_subquery()
    await session.execute(insert(news_impacts).values(
        event_id=event_id, ticker=ticker, impact=check.impact, direction=check.direction,
    ).on_conflict_do_nothing())


async def latest_impacts(session, tickers: list[str], since: datetime, limit: int = 5):
    events, impacts = news_events.c, news_impacts.c
    stmt = (select(events.headline, events.url, events.source, events.published_at,
                   impacts.ticker, impacts.impact, impacts.direction)
            .join_from(news_impacts, news_events, impacts.event_id == events.id)
            .where(impacts.ticker.in_(tickers), events.published_at >= since,
                   impacts.impact.in_(("critical", "high", "medium")))
            .order_by(events.published_at.desc()).limit(limit))
    return (await session.execute(stmt)).all()
