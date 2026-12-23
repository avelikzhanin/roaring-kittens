from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from roaring_kittens.broker.models import MinuteBar
from roaring_kittens.news.reactions import (
    HORIZONS, INDEX_FIGI, MAX_WAIT, MINUTE, MinuteReader, Reaction, advance, ceil_minute,
)
from roaring_kittens.telegram.handlers.reaction import format_reactions

AT = datetime(2026, 12, 21, 8, 15, tzinfo=timezone.utc)
RECEIVED = AT - timedelta(seconds=12)


def bar(t, o=100, c=102, v=32):
    return MinuteBar(t, D(o), D(c), v)


def source(stock, index=()):
    async def lookup(figi, start, end):
        assert 2*MINUTE <= end - start <= timedelta(hours=12)
        items = index if figi == INDEX_FIGI else stock
        return [i for i in items if start <= i.start < end]
    return NS(minute_bars=AsyncMock(side_effect=lookup))


def test_rounding_is_never_before_receipt_and_handles_offsets():
    assert ceil_minute(RECEIVED) == AT
    assert ceil_minute(AT) == AT
    assert ceil_minute(AT + timedelta(microseconds=1)) == AT + MINUTE
    assert ceil_minute(RECEIVED.astimezone(timezone(timedelta(hours=3)))) == AT
    with pytest.raises(ValueError):
        Reaction.new(AT.replace(tzinfo=None))


async def test_exact_marks_no_lookahead_and_index_difference():
    candles = [bar(AT - MINUTE, 35), bar(AT, 100, 140), bar(AT + 4*MINUTE, 108, 110),
               bar(AT + 5*MINUTE, 190, 201), bar(AT + 14*MINUTE, 99, 99)]
    market = [bar(AT, 200, 190, 0), bar(AT + 4*MINUTE, 200, 206, 0)]
    broker = source(candles[::-1], market)
    s = Reaction.new(RECEIVED)
    next_due = await advance(s, "S", AT+5*MINUTE, MinuteReader(broker))
    assert next_due == AT + 15*MINUTE
    assert s.base.at == AT and s.base.price == 100
    assert s.results[5].at == AT + 5*MINUTE
    assert s.change(5) == 10 and s.change(5, excess=True) == 7
    assert s.change(15) is None and 15 not in s.results
    s2 = Reaction.model_validate(s.model_dump(mode="json"))
    assert s2 == s
    assert await advance(s2, "S", AT+15*MINUTE, MinuteReader(broker)) == AT+60*MINUTE
    assert s2.change(15) == -1 and s2.change(15, excess=True) is None
    assert s2.results[5] == s.results[5]


async def test_closed_market_delays_entry_then_uses_exact_24_hours():
    s = Reaction.new(RECEIVED)
    opening = AT + timedelta(hours=5)
    broker = source([bar(AT, v=0), bar(opening), bar(opening + 1439*MINUTE, c=95)])
    assert await advance(s, "S", AT+10*MINUTE, MinuteReader(broker)) > AT
    assert s.base is None
    assert await advance(s, "S", opening+timedelta(days=2), MinuteReader(broker)) is None
    assert s.base.at == opening and s.delayed and s.change(1440) == -5
    assert all(s.results[h] is None for h in (5, 15, 60))


async def test_gap_is_not_flat_return_and_cannot_use_next_minute():
    broker = source([bar(AT), bar(AT+5*MINUTE, c=105)])
    s = Reaction.new(AT)
    due = await advance(s, "S", AT+6*MINUTE, MinuteReader(broker))
    assert 5 not in s.results and due < AT+15*MINUTE
    await advance(s, "S", AT+27*MINUTE, MinuteReader(broker))
    assert 5 in s.results and s.results[5] is None
    assert s.change(5) is None


async def test_index_zero_volume_and_replay_all_horizons_reuse_cache():
    market = [bar(AT, v=0)] + [bar(AT+(n-1)*MINUTE, c=101, v=0) for n in HORIZONS]
    broker = source([], market)
    reader = MinuteReader(broker)
    for _ in range(2):
        s = Reaction.new(AT)
        assert await advance(s, INDEX_FIGI, AT+timedelta(days=2), reader) is None
        assert all(s.change(h) == 1 for h in HORIZONS)
    assert broker.minute_bars.await_count == 2


async def test_restart_after_long_break_continues_in_bounded_windows():
    s = Reaction.new(AT)
    late = AT + timedelta(days=2)
    broker = source([bar(late)])
    now = late + 65*MINUTE
    for _ in range(5):
        await advance(s, "S", now, MinuteReader(broker))
    assert s.base.at == late
    s = Reaction.new(AT)
    for _ in range(28):
        due = await advance(s, "S", AT + MAX_WAIT, MinuteReader(source([])))
    assert due is None and s.expired and s.base is None


async def test_report_separates_delayed_from_regular_observations():
    row = NS(ticker="SBER", headline="Дивиденды <прогноза>", url="https://example.com/a",
             published_at=RECEIVED, source="rbc")
    s = Reaction.new(RECEIVED)
    late = Reaction.new(RECEIVED-60*MINUTE)
    for state, price in [(s, 102), (late, 180)]:
        await advance(state, "S", AT+80*MINUTE, MinuteReader(
            source([bar(AT), bar(AT+4*MINUTE, c=price)], [bar(AT), bar(AT+4*MINUTE, c=101)])))
    report = format_reactions([(row, s), (row, late)], "SBER")
    assert "5 мин · 2,00% · замеров 1" in report
    assert "5 мин +1,00" in report and "с задержкой 1" in report
    assert "н/д" in report and "&lt;прогноза&gt;" in report
    assert "пока нет" in format_reactions([], None)


async def test_history_pages_do_not_change_summary(monkeypatch):
    from unittest.mock import MagicMock
    from roaring_kittens.telegram.handlers import reaction
    obs = [(NS(ticker="SBER", headline=f"story{i}", url="https://example.com/a",
               published_at=RECEIVED, source="rbc"), Reaction.new(RECEIVED)) for i in range(5)]
    deps = NS(session_factory=MagicMock())
    monkeypatch.setattr(reaction, "fetch_observations", AsyncMock(return_value=obs))
    first = await reaction.report(deps, "SBER")
    assert first["reply_markup"].inline_keyboard[0][0].callback_data == "rx:SBER:1"
    assert "story0" in first["text"] and "story4" not in first["text"]
    second = await reaction.report(deps, "SBER", 1)
    assert "Наблюдений 5" in second["text"] and "story4" in second["text"]
    assert second["reply_markup"].inline_keyboard[0][0].callback_data == "rx:SBER:0"
