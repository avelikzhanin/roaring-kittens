"""Settle only past sessions. Retries resume at the last committed trading day."""
from datetime import date, datetime, timedelta

import httpx
import structlog
from pydantic import BaseModel

from roaring_kittens.alerts import send_alert
from roaring_kittens.broker.models import Candle, DividendItem
from roaring_kittens.db import paper
from roaring_kittens.db.owner import fetch_owner_id
from roaring_kittens.paper.engine import Book, Signal, settle
from roaring_kittens.paper.market import index_sessions, stock_bar

log = structlog.get_logger()


class Inputs(BaseModel):
    signals: list[Signal]
    bars: dict[str, Candle]
    dividends: dict[str, list[DividendItem]]


async def advance(deps, client, today: date) -> Book | None:
    async with deps.session_factory() as session:
        book = await paper.latest(session)
        start = book.day if book else await paper.start_date(session)
        signals = await paper.pending_signals(session, start)

    first = start + timedelta(days=1) if book else start
    last = today - timedelta(days=1)
    if first > last:
        if book is None:
            # Validate access from the deployed worker, without seeding old data.
            recent = await index_sessions(client, last - timedelta(days=13), last)
            if not recent:
                raise ValueError("Missing benchmark history before start")
            log.info("paper_feed_checked", start=str(start), last_available=str(max(recent)))
        return book
    # Bound requests on long outages. Next invocation resumes at the saved close.
    end = min(last, first + timedelta(days=30))
    sessions = await index_sessions(client, first, end)
    if not sessions and (end - first).days >= 7:
        raise ValueError("No index sessions for more than a week")
    dividend_cache = {}
    for day, close in sessions.items():
        if book is None:
            current = Book.start(day, close)
            data = Inputs(signals=[], bars={}, dividends={})
            if any(s.day < day for s in signals):
                raise ValueError("Missing benchmark on first signal date")
        else:
            due = [s for s in signals if book.day <= s.day < day]
            bars, dividends = {}, {}
            for ticker in sorted(set(book.positions) | {s.ticker for s in due}):
                bars[ticker] = await stock_bar(client, ticker, day)
            for ticker, position in book.positions.items():
                figi = position.signal.figi
                if figi not in dividend_cache:
                    dividend_cache[figi] = await deps.broker.get_dividends(figi)
                dividends[ticker] = [
                    d for d in dividend_cache[figi]
                    if d.last_buy_date and book.day <= d.last_buy_date < day
                ]
            data = Inputs(signals=due, bars=bars, dividends=dividends)
            current = settle(book, day, close, due, bars, dividends)
        async with deps.session_factory() as session:
            if not await paper.append_day(session, current, data.model_dump(mode="json")):
                # A concurrent worker won. Do not fork its ledger.
                return await paper.latest(session)
            await session.commit()
        book = current
        log.info("paper_settled", day=str(day), positions=len(book.positions),
                 closed=book.closed, events=len(book.events))
    return book


async def paper_job(deps, bot) -> None:
    today = datetime.now(paper.MSK).date()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            book = await advance(deps, client, today)
        await paper.mark_error(deps.session_factory, False)
        log.info("paper_checked", last_day=str(book.day) if book else None)
    except Exception:
        log.exception("paper_settlement_failed")
        await paper.mark_error(deps.session_factory, True)
        owner = await fetch_owner_id(deps.session_factory)
        if owner and await paper.needs_warning(deps.session_factory, today):
            await send_alert(deps, bot, owner,
                             "🩺 Не удалось обновить /performance. Показываю последний "
                             "рассчитанный день. Повторю расчёт автоматически.")
            await paper.mark_warned(deps.session_factory, today)
