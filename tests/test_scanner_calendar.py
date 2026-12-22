from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from roaring_kittens import deals_service, scanner
from roaring_kittens.broker import tinkoff_client

DAY = date(2026, 12, 22)


@pytest.mark.parametrize("opens", [True, False, None])
async def test_moex_schedule_selects_exact_day_and_exchange(monkeypatch, opens):
    def day(d, trading):
        return NS(date=datetime(2026, 12, d, tzinfo=timezone.utc), is_trading_day=trading)

    client = MagicMock()
    client.__aenter__.return_value = client
    days = [day(23, True)] if opens is None else [day(23, not opens), day(22, opens)]
    client.instruments.trading_schedules = AsyncMock(return_value=NS(exchanges=[
        NS(exchange="MOEX_PLUS_WEEKEND", days=[day(22, True)]),
        NS(exchange="MOEX", days=days)]))
    monkeypatch.setattr(tinkoff_client, "AsyncClient", lambda token: client)
    broker = tinkoff_client.TinkoffBroker("test")
    if opens is None:
        with pytest.raises(ValueError, match="MOEX"):
            await broker.is_moex_trading_day(DAY)
    else:
        assert await broker.is_moex_trading_day(DAY) is opens
    assert client.instruments.trading_schedules.await_args.kwargs["exchange"] == "MOEX"


@pytest.mark.parametrize("trading, expected", [
    (False, "closed"), (True, "no_pick"), (TimeoutError(), "calendar_error")])
async def test_calendar_precedes_screening(monkeypatch, trading, expected):
    calendar = AsyncMock(return_value=trading)
    if isinstance(trading, Exception):
        calendar.side_effect = trading
    broker = NS(is_moex_trading_day=calendar)
    item = NS(ticker="SBER", figi="F")
    deps = NS(broker=broker, universe=NS(top_by_weight=lambda n: [item]),
              session_factory=MagicMock())
    monkeypatch.setattr(scanner, "council_run_recently", AsyncMock(return_value=False))
    screen = AsyncMock(return_value=scanner.ScreenVerdict(
        attractive=False, score=42, reason_short="нет сигнала"))
    monkeypatch.setattr(scanner, "_screen_one", screen)
    assert await scanner._scan(deps, None, 42, DAY) == expected
    calendar.assert_awaited_once_with(DAY)
    assert screen.await_count == int(trading is True)


async def test_no_successful_screen_is_an_error(monkeypatch):
    deps = NS(broker=NS(is_moex_trading_day=AsyncMock(return_value=True)),
              universe=NS(top_by_weight=lambda n: [NS(ticker="SBER")]),
              session_factory=MagicMock())
    monkeypatch.setattr(scanner, "council_run_recently", AsyncMock(return_value=False))
    monkeypatch.setattr(scanner, "_screen_one", AsyncMock(return_value=None))
    assert await scanner._scan(deps, None, 42, DAY) == "screen_error"


async def test_stale_snapshot_must_not_generate_a_deal(monkeypatch):
    deps = NS(session_factory=MagicMock())
    monkeypatch.setattr(deals_service, "get_user_broker", AsyncMock(return_value=object()))
    monkeypatch.setattr(deals_service, "get_cached_portfolio",
                        AsyncMock(return_value=NS(positions=[])))
    monkeypatch.setattr(deals_service, "cached_portfolio_age",
                        lambda *_: timedelta(hours=2))
    outcome = NS(proposal=NS(action="buy"), risk=NS(approved=True))
    result = await deals_service.propose_deal_from_council(
        deps, None, 42, NS(ticker="SBER"), outcome)
    assert result == "failed"
    deps.session_factory.assert_not_called()
