from datetime import date, datetime, timedelta
from decimal import Decimal as D
import os
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
import httpx
from sqlalchemy import func, select

from roaring_kittens.broker.models import Candle
from roaring_kittens.db import paper
from roaring_kittens.db.council import save_council_run
from roaring_kittens.db.tables import bot_state, paper_days, paper_signals
from roaring_kittens.paper import job, market
from roaring_kittens.paper.engine import settle

DAY = date(2026, 12, 21)
needs_db = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="no test DB")


async def test_history_sorts_by_date_and_matches_total_return_index():
    def handle(request):
        ticker = request.url.path.split("/")[-1].split(".")[0]
        rows = [[ticker, str(DAY + timedelta(days=n)), 100+n] for n in (1, 0)]
        if ticker == "MCFTR":
            rows[0][2] = 123
        return httpx.Response(200, json={"history": {
            "columns": ["SECID", "TRADEDATE", "CLOSE"], "data": rows}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        dates = await market.index_sessions(client, DAY, DAY + timedelta(days=1))
        assert list(dates.values()) == [100, 123]


async def test_never_substitute_imoex_for_missing_mcftr(monkeypatch):
    monkeypatch.setattr(market, "history", AsyncMock(side_effect=[{DAY: {}}, {}]))
    with pytest.raises(ValueError):
        await market.index_sessions(None, DAY, DAY)


@needs_db
async def test_paper_catches_up_after_missing_quote_without_double_fills(
        db_session_factory, monkeypatch):
    deps = NS(session_factory=db_session_factory,
              broker=NS(get_dividends=AsyncMock(return_value=[])))
    async with db_session_factory() as session:
        await session.execute(bot_state.insert().values(key=paper.START_KEY, value=str(DAY)))
        run = await save_council_run(session, ticker="SBER", asked_by=1,
                                     transcript={}, call_id=None)
        for _ in range(2):
            await paper.capture_signal(session, run, NS(ticker="SBER", figi="F", lot=10),
                                       stop=D(90), target=D(120))
        dt = datetime(2026, 12, 21, 0, 5, tzinfo=paper.MSK)
        await session.execute(paper_signals.update().values(recorded_at=dt))
        await session.commit()
        assert len(await paper.pending_signals(session, DAY)) == 1

    async def index(client, first, last):
        return {DAY + timedelta(days=i): D(100+i) for i in range(4)
                if first <= DAY + timedelta(days=i) <= last}

    monkeypatch.setattr(job, "index_sessions", index)
    monkeypatch.setattr(job, "stock_bar", AsyncMock(side_effect=TimeoutError()))
    assert await job.advance(deps, None, DAY) is None
    tomorrow = DAY + timedelta(days=1)
    first = await job.advance(deps, None, tomorrow)
    assert first.day == DAY and not first.positions
    with pytest.raises(TimeoutError):
        await job.advance(deps, None, DAY + timedelta(days=3))
    async with db_session_factory() as session:
        assert await paper.latest(session) == first

    async def quote(client, ticker, day):
        return Candle(day, D(100), D(102), D(103), D(95), 100)

    monkeypatch.setattr(job, "stock_bar", quote)
    final = await job.advance(deps, None, DAY + timedelta(days=3))
    assert final.day == DAY + timedelta(days=2)
    assert final.positions["SBER"].opened == tomorrow
    assert final.index_pct == D(2)
    assert final.equity == D("100171")
    assert await job.advance(deps, None, DAY + timedelta(days=3)) == final
    async with db_session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(paper_days)) == 3
        assert not await paper.pending_signals(session, final.day)
        rows = (await session.execute(select(paper_days).order_by(paper_days.c.day))).all()
        replay = first
        for row in rows[1:]:
            data = job.Inputs.model_validate(row.inputs)
            replay = settle(replay, row.day, D(row.book["index_close"]),
                            data.signals, data.bars, data.dividends)
        assert replay == final
