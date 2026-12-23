"""Durable, restart-safe reaction measurements for public news."""
import asyncio
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from roaring_kittens.db.tables import news_events, news_reactions
from roaring_kittens.news.reactions import INDEX, INDEX_FIGI, MINUTE, MinuteReader, Reaction, advance

log = structlog.get_logger()
BATCH = 10
TICKER_CAP = 3


async def capture(session, fresh, top: dict[str, str]) -> int:
    """Snapshot the universe on arrival, before any LLM or user-specific filtering."""
    subjects = {}
    for item in fresh:
        if not item.tickers and item.market_topic:
            subjects[item.url] = [(INDEX, INDEX_FIGI)]
        elif 0 < len(item.tickers) <= TICKER_CAP:
            tracked = [(t, top[t]) for t in item.tickers if t in top]
            if tracked:
                subjects[item.url] = tracked
    if not subjects:
        return 0
    e = news_events.c
    events = await session.execute(select(e.id, e.url, e.fetched_at).where(
        e.url.in_(list(subjects)), ~e.is_repeat, e.utc_verified))
    rows = []
    for event in events:
        state = Reaction.new(event.fetched_at)
        for ticker, figi in subjects[event.url]:
            rows.append(dict(event_id=event.id, ticker=ticker, figi=figi,
                             next_due=state.cursor + 5 * MINUTE,
                             state=state.model_dump(mode="json")))
    if not rows:
        return 0
    result = await session.scalars(insert(news_reactions).values(rows)
                                   .on_conflict_do_nothing().returning(news_reactions.c.event_id))
    return len(result.all())


async def measure(factory, broker, now: datetime) -> int:
    r = news_reactions.c
    async with factory() as session:
        due = (await session.execute(select(news_reactions).where(r.next_due <= now)
                                     .order_by(r.next_due, r.event_id, r.ticker).limit(BATCH))).all()
    reader = MinuteReader(broker)
    saved = 0
    for row in due:
        try:
            state = Reaction.model_validate(row.state)
            async with asyncio.timeout(18):
                next_due = await advance(state, row.figi, now, reader)
            fields = dict(next_due=next_due, state=state.model_dump(mode="json"))
        except Exception as exc:
            # Failed retrieval is not evidence that the instrument did not trade.
            log.warning("news_reaction_retry", ticker=row.ticker, error=type(exc).__name__)
            fields = dict(next_due=now + timedelta(minutes=5))
        async with factory() as session:
            result = await session.execute(update(news_reactions).where(
                r.event_id == row.event_id, r.ticker == row.ticker, r.revision == row.revision
            ).values(**fields, revision=r.revision + 1).returning(r.event_id))
            won = result.scalar_one_or_none() is not None
            await session.commit()
        if won and "state" in fields:
            saved += 1
            log.info("news_reaction_saved", ticker=row.ticker, marks=len(state.results),
                     delayed=state.delayed, done=next_due is None)
    return saved


async def reaction_job(deps) -> None:
    try:
        now = datetime.now(timezone.utc)
        saved = await measure(deps.session_factory, deps.broker, now)
        if saved or now.minute == 0:
            log.info("news_reactions_checked", saved=saved)
    except Exception:
        log.exception("news_reaction_job_failed")
