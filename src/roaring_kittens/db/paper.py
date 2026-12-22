"""One append-only ledger for the scanner. No per-user data."""
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from roaring_kittens.db.tables import bot_state, paper_days, paper_signals
from roaring_kittens.paper.engine import STRATEGY, Book, Signal

MSK = ZoneInfo("Europe/Moscow")
START_KEY = f"paper_start_{STRATEGY}"
WARNING_KEY = f"paper_warning_{STRATEGY}"
ERROR_KEY = f"paper_error_{STRATEGY}"


async def last_error(session) -> bool:
    return bool(await session.scalar(select(bot_state.c.value).where(bot_state.c.key == ERROR_KEY)))


async def mark_error(factory, failed: bool) -> None:
    async with factory() as session:
        if failed:
            await session.execute(insert(bot_state).values(key=ERROR_KEY, value="failed")
                                  .on_conflict_do_nothing(index_elements=["key"]))
        else:
            await session.execute(delete(bot_state).where(bot_state.c.key == ERROR_KEY))
        await session.commit()


async def needs_warning(factory, today: date) -> bool:
    async with factory() as session:
        day = await session.scalar(select(bot_state.c.value).where(bot_state.c.key == WARNING_KEY))
    return day != today.isoformat()


async def mark_warned(factory, today: date) -> None:
    async with factory() as session:
        stmt = insert(bot_state).values(key=WARNING_KEY, value=today.isoformat())
        await session.execute(stmt.on_conflict_do_update(
            index_elements=["key"], set_={"value": stmt.excluded.value}))
        await session.commit()


async def capture_signal(session, run_id: UUID, instrument, *, stop: Decimal,
                         target: Decimal) -> None:
    await session.execute(insert(paper_signals).values(
        strategy=STRATEGY, run_id=run_id, ticker=instrument.ticker,
        figi=instrument.figi, lot=instrument.lot, stop=stop, target=target,
    ).on_conflict_do_nothing(index_elements=["run_id"]))


async def start_date(session) -> date:
    value = await session.scalar(select(bot_state.c.value).where(bot_state.c.key == START_KEY))
    return date.fromisoformat(value)


async def latest(session) -> Book | None:
    row = await session.scalar(select(paper_days.c.book)
                               .where(paper_days.c.strategy == STRATEGY)
                               .order_by(paper_days.c.day.desc()).limit(1))
    return Book.model_validate(row) if row else None


async def recent_activity(session) -> list[Book]:
    rows = await session.scalars(select(paper_days.c.book).where(
        paper_days.c.strategy == STRATEGY,
        func.jsonb_array_length(paper_days.c.book["events"]) > 0,
    ).order_by(paper_days.c.day.desc()).limit(12))
    return [Book.model_validate(row) for row in rows]


async def pending_signals(session, since: date) -> list[Signal]:
    # The signal day itself cannot be used for fills, even if a bar is available.
    rows = (await session.execute(select(paper_signals).where(
        paper_signals.c.strategy == STRATEGY,
        paper_signals.c.recorded_at >= datetime.combine(since, time.min, MSK),
    ).order_by(paper_signals.c.recorded_at, paper_signals.c.run_id))).all()
    return [Signal(run=str(r.run_id), day=r.recorded_at.astimezone(MSK).date(),
                   ticker=r.ticker, figi=r.figi, lot=r.lot, stop=r.stop, target=r.target)
            for r in rows]


async def append_day(session, book: Book, inputs: dict) -> bool:
    stmt = insert(paper_days).values(
        strategy=STRATEGY, day=book.day, book=book.model_dump(mode="json"), inputs=inputs,
    ).on_conflict_do_nothing(index_elements=["strategy", "day"]).returning(paper_days.c.day)
    return (await session.scalar(stmt)) is not None
