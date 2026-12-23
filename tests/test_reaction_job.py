from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import os
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from roaring_kittens.ai.cost_report import cost_report
from roaring_kittens.broker.models import MinuteBar
from roaring_kittens.db.tables import news_reactions, usage_log
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.poll import _store
from roaring_kittens.news.reaction_job import capture, measure
from roaring_kittens.news.reactions import INDEX, INDEX_FIGI, MINUTE, Reaction
from roaring_kittens.telegram.handlers.admin import cmd_admin
from roaring_kittens.telegram.handlers.reaction import cmd_reaction, fetch_observations

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="no test DB")


async def test_real_capture_dupes_slow_news_outage_recovery_and_public_report(db_session_factory):
    now = datetime.now(timezone.utc)
    def item(slug, title, age=0):
        return NewsItem("rbc", "https://example.com/" + slug, title, None, now - age * MINUTE)
    news = [item("company", "Сбербанк повысил прогноз прибыли", 7),
            item("second", "Сбербанк повысил прогноз прибыли", 8),
            item("other", "ВТБ повысил прогноз прибыли"),
            item("old", "Сбербанк объявил о дивидендах", 120),
            item("market", "Банк России сохранил ключевую ставку")]
    aliases = {"SBER": {"сбербанк"}, "VTBR": {"втб"}}
    top = {"SBER": "S"}
    for _ in range(2):
        await _store(db_session_factory, "rbc", news, aliases, now, top)
    async with db_session_factory() as session:
        rows = (await session.execute(select(news_reactions))).all()
        assert {r.ticker for r in rows} == {"SBER", INDEX} and len(rows) == 2
        assert await capture(session, [news[0]], top) == 0
        start = Reaction.model_validate(rows[0].state).cursor
        assert start > news[0].published_at + 6 * MINUTE
    broker = NS(minute_bars=AsyncMock(side_effect=TimeoutError()))
    assert not await measure(db_session_factory, broker, start + 4*MINUTE)
    broker.minute_bars.assert_not_awaited()
    assert not await measure(db_session_factory, broker, start + 6*MINUTE)
    async with db_session_factory() as session:
        [(row, waiting)] = await fetch_observations(session, now+MINUTE, None)
        assert waiting.base is None and not waiting.expired and row.ticker == "SBER"

    async def bars(figi, begin, end):
        assert figi in ("S", INDEX_FIGI)
        price = D(105 if figi == "S" else 103)
        return [MinuteBar(start + i*MINUTE, D(100), price, 1)
                for i in [0, 4, 14, 59, 1439] if begin <= start+i*MINUTE < end]

    broker.minute_bars = AsyncMock(side_effect=bars)
    assert await measure(db_session_factory, broker, start+12*MINUTE) == 2
    assert await measure(db_session_factory, broker, start+timedelta(days=2)) == 2
    assert not await measure(db_session_factory, broker, start+timedelta(days=3))
    msg = NS(answer=AsyncMock())
    deps = NS(session_factory=db_session_factory)
    await cmd_reaction(msg, deps, NS(args="IMOEX"))
    market = msg.answer.await_args.kwargs["text"]
    assert "24 ч +3,00%" in market and "Сбербанк" not in market
    await cmd_reaction(msg, deps, NS(args=None))
    text = msg.answer.await_args.kwargs["text"]
    assert "Сбербанк" in text and "24 ч +5,00%" in text and "24 ч +2,00" in text


async def test_admin_costs_sum_every_operation_only_once(db_session_factory):
    now = datetime.now(timezone.utc)
    async with db_session_factory() as session:
        for op, age, cost in [("impact_check", 0, "0.001"), ("thesis_check", 2, "0.003"),
                              ("scanner_screen", 1, "0.002"), ("council_risk", 0, "0.020"),
                              ("analyst", 20, "0.034"), ("analyst", 32, "1")]:
            await session.execute(usage_log.insert().values(
                timestamp=now-timedelta(days=age), operation=op, model="test",
                input_tokens=100, output_tokens=20, cost_usd=D(cost)))
        text = await cost_report(session, now)
    assert "Вызовов за 30 дней — 5" in text
    assert "$0.06000" in text and "Новости · 2 выз. · $0.00400" in text
    # The scan exactly at the lower end of the rolling 24-hour window is included.
    assert "За сутки $0.02300" in text and "без Railway" in text
    msg = NS(answer=AsyncMock(), chat=NS(type="private"), from_user=NS(id=55))
    await cmd_admin(msg, NS(args="costs"), NS(session_factory=db_session_factory))
    assert "Только для admin" in msg.answer.await_args.args[0]
