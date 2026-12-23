"""От расписания до Telegram: настоящие граф и БД, внешние сервисы заменены."""
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from roaring_kittens import alerts, scanner, scanner_health
from roaring_kittens.broker.models import Candle, PortfolioSnapshot
from roaring_kittens.committee.runner import _persist_council
from roaring_kittens.committee.schemas import Proposal, RiskReview
from roaring_kittens.db.deals import list_deals
from roaring_kittens.db.owner import claim_owner
from roaring_kittens.db.tables import bot_state, news_events, paper_signals
from roaring_kittens.db.users import upsert_user
from roaring_kittens.universe.universe import Instrument

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")


async def test_only_automatic_buy_recorded_even_without_recipients(db_session_factory, council_ctx):
    deps = NS(session_factory=db_session_factory, embedder=NS(embed=AsyncMock(return_value=None)))
    item = Instrument("SBER", "F", "Сбер", lot=10)
    council_ctx.tech = NS(last_close=Decimal(280))
    state = dict(views=[], debate=[], risk=RiskReview(approved=True),
                 proposal=Proposal(action="buy", stance="bullish", rationale="р",
                                   thesis="идея", invalidation="условие", confidence=0.6))
    await _persist_council(deps, item, 42, council_ctx, state, scanner=False)
    _, auto_run = await _persist_council(deps, item, 42, council_ctx, state, scanner=True)
    async with db_session_factory() as session:
        rows = (await session.execute(select(paper_signals))).all()
    assert len(rows) == 1 and rows[0].run_id == auto_run
    assert rows[0].stop == Decimal("260.40") and rows[0].target == Decimal("319.20")


@pytest.mark.parametrize("approve", [True, False])
async def test_morning_scan_to_deal(db_session_factory, scripted_council_llm,
                                    monkeypatch, approve):
    async with db_session_factory() as session:
        await session.execute(news_events.insert().values(
            source="cbr", url="https://example.com/keyrate", headline="ЦБ сохранил ставку",
            market_topic="Ставка", tickers=[], published_at=datetime.now(timezone.utc),
            utc_verified=True))
        await claim_owner(session, 42)
        await upsert_user(session, 42, role="admin")
        await session.commit()
    item = Instrument("SBER", "F", "Сбер", lot=10)
    today = datetime.now(timezone.utc).date()
    candles = [Candle(today - timedelta(days=i), Decimal(275), Decimal(280),
                      Decimal(285), Decimal(273), 1000) for i in range(65, 0, -1)]
    broker = NS(is_moex_trading_day=AsyncMock(return_value=True),
                get_daily_candles=AsyncMock(return_value=candles),
                get_dividends=AsyncMock(return_value=[]),
                get_portfolio=AsyncMock(return_value=PortfolioSnapshot(Decimal(100000), [])))
    seen = []

    async def parse(**kw):
        op = kw["operation"]
        seen.append(op)
        if op == "scanner_screen":
            text = kw["messages"][-1]["content"]
            assert "Компания за 24ч:\n(нет свежих)" in text
            assert "Общий фон за 24ч:\n- ЦБ сохранил ставку" in text
            return scanner.ScreenVerdict(attractive=True, score=78, reason_short="тест")
        if op == "council_manager":
            return Proposal(action="buy", stance="bullish", rationale="р",
                            thesis="идея", invalidation="условие", confidence=0.6,
                            target_price=315, exit_price=260)
        if op == "council_risk":
            return RiskReview(approved=approve)
        return await scripted_council_llm.parse(**kw)

    deps = NS(session_factory=db_session_factory, settings=NS(tz="Europe/Moscow"),
              llm=NS(parse=parse), broker=broker, user_brokers={}, portfolio_cache={},
              embedder=NS(embed=AsyncMock(return_value=None)), alert_throttles={},
              universe=NS(top_by_weight=lambda n: [item], get=lambda t: item))
    bot = NS(send_message=AsyncMock())
    monkeypatch.setattr(alerts, "_now_local", lambda _: datetime(2026, 12, 22, 10, 40))
    await scanner.scanner_job(deps, bot)
    assert set(seen) == {"scanner_screen", "council_news", "council_technical",
                         "council_fundamentals", "council_sentiment", "council_debate_bull",
                         "council_debate_bear", "council_manager", "council_risk"}
    assert deps.embedder.embed.await_count == 1  # только сохранение, без личной памяти
    async with db_session_factory() as session:
        deals = await list_deals(session, 42, statuses=("proposed",))
        captured = (await session.execute(select(paper_signals))).all()
        assert len(captured) == int(approve)
        if approve:
            assert captured[0].run_id == deals[0].council_run_id
            assert captured[0].lot == 10 and captured[0].stop == 260
        value = await session.scalar(select(bot_state.c.value).where(
            bot_state.c.key == scanner_health.RESULT_KEY))
    if approve:
        assert value.endswith(":buy")
        assert len(deals) == 1 and deals[0].source == "scanner"
        msg = bot.send_message.await_args
        assert msg.args[0] == 42 and "купить SBER" in msg.args[1]
        assert [b.callback_data for b in msg.kwargs["reply_markup"].inline_keyboard[0]] == [
            f"deal_take:{deals[0].id}", f"deal_skip:{deals[0].id}"]
    else:
        assert value.endswith(":no_buy")
        assert not deals
        bot.send_message.assert_not_awaited()
    # После любого решения, включая вето, повторный запуск не тратит токены.
    await scanner.scanner_job(deps, bot)
    assert seen.count("scanner_screen") == 1
    assert bot.send_message.await_count == int(approve)


async def test_scanner_pulse_missing_failed_closed_and_retry(db_session_factory, monkeypatch):
    now = datetime(2026, 12, 22, 11, 50)
    deps = NS(session_factory=db_session_factory)
    send = AsyncMock(side_effect=[TimeoutError(), "sent", "sent"])
    monkeypatch.setattr(scanner_health, "send_alert", send)
    check = scanner_health.check_scanner
    save = scanner_health.record_scan
    await save(db_session_factory, now.date() - timedelta(days=1), "buy")
    await check(deps, None, 42, now - timedelta(hours=1))
    await check(deps, None, 42, now + timedelta(days=4))  # суббота
    send.assert_not_awaited()
    with pytest.raises(TimeoutError):
        await check(deps, None, 42, now)
    await check(deps, None, 42, now)
    await check(deps, None, 42, now + timedelta(hours=1))
    assert send.await_count == 2 and "нет результата" in send.await_args.args[3]
    tomorrow = now + timedelta(days=1)
    for status in ("closed", "no_pick", "no_buy", "no_candidates", "buy"):
        await save(db_session_factory, tomorrow.date(), status)
        await check(deps, None, 42, tomorrow)
    assert send.await_count == 2
    await save(db_session_factory, tomorrow.date(), "calendar_error")
    await check(deps, None, 42, tomorrow)
    assert send.await_count == 3 and "расписание" in send.await_args.args[3]
