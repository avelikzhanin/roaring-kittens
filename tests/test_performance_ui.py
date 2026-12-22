from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

from roaring_kittens.db.calls import ScoredCall
from roaring_kittens.paper.engine import Book, Event
from roaring_kittens.telegram.handlers import performance as ui
from roaring_kittens.telegram.handlers import track
from roaring_kittens.telegram.handlers.deals import format_deals

DAY = date(2026, 12, 21)


def test_empty_and_pending_do_not_imply_a_return():
    text = ui.format_performance(DAY, None, [], DAY)
    assert "100 000" in text and "Ждём" in text and "%" not in text
    assert "не нашёл" in ui.scanner_note(f"{DAY}:no_pick", DAY)
    assert ui.scanner_note(f"{DAY}:no_pick", DAY + timedelta(days=1)) == ""
    b = Book.start(DAY, D(100))
    text = ui.format_performance(DAY, b, [NS(ticker="SBER")], DAY)
    assert "Покупок пока не было" in text and "Ждут оценки" in text
    assert "Разница с индексом" not in text


def test_performance_includes_stale_warning_and_absolute_and_relative_result():
    b = Book.start(DAY, D(100))
    b.day += timedelta(days=2)
    b.equity, b.index_close = D("99000"), D("97")
    b.closed, b.losses = 1, 1
    text = ui.format_performance(DAY, b, [], DAY + timedelta(days=7), error=True)
    assert "-1,00%" in text and "-3,00%" in text and "+2,00 п.п." in text
    assert "не завершён" in text and "трёх дней" in text and "в минус 1" in text
    assert "налогов" in text


def test_activity_escapes_symbols_and_does_not_hide_loss_or_skip():
    b = Book.start(DAY, D(100))
    b.events = [Event(kind="skip", ticker="<T>", run="q", reason="budget"),
                Event(kind="stop", ticker="AAA", run="p", price=10, qty=15, pnl=-150)]
    text = ui.format_activity([b])
    assert "-150,00" in text and "&lt;T&gt;" in text and "лимита" in text
    assert "Пока нет" in ui.format_activity([])


def test_deals_never_add_unweighted_returns_or_count_unknown_return_as_success():
    deal = NS(ticker="AAA", result_pct=None, opened_at=DAY, closed_at=DAY, deal_no=1)
    text = format_deals([], [], [deal], {})
    assert "нет цены выхода" in text and "✅" not in text and "Итог по всем" not in text


async def test_track_splits_retro_and_live(monkeypatch):
    def row(source, verdict):
        return ScoredCall("AAA", "bullish", datetime.now(timezone.utc), source, 20,
                          D(1), D(0), verdict)
    monkeypatch.setattr(track, "get_scored_calls", AsyncMock(return_value=[
        row("retro", "hit"), row("council", "miss")]))
    monkeypatch.setattr(track, "count_unscored", AsyncMock(return_value=0))
    msg = NS(answer=AsyncMock())
    deps = NS(session_factory=MagicMock())
    await track.cmd_track(msg, deps, NS(args=None))
    assert "bullish: 0/1" in msg.answer.await_args.args[0]
    await track.cmd_track(msg, deps, NS(args="retro"))
    assert "bullish: 1/1" in msg.answer.await_args.args[0]
