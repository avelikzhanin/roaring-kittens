from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from roaring_kittens.broker.models import Candle, DividendItem
from roaring_kittens.paper.engine import Book, Signal, settle

DAY = date(2026, 12, 21)
S = Signal(run="r1", day=DAY, ticker="SBER", figi="F", lot=10, stop=90, target=120)


def bar(n, o=100, h=105, low=95, c=101):
    return Candle(DAY + timedelta(days=n), D(o), D(c), D(h), D(low), 123)


def step(prev, candle, signals=(), divs=()):
    return settle(prev, candle.day, D("1000"), list(signals),
                  {"SBER": candle}, {"SBER": list(divs)})


def start():
    return Book.start(DAY, D(1000))


def test_open_uses_next_session_lots_and_expenses():
    b = step(start(), bar(1), [S])
    p = b.positions["SBER"]
    assert p.qty == 90  # 100 шт. с учётом издержек превысили бы риск 1%
    assert p.entry == D("100.05")
    assert b.fees == D("4.50") and b.slippage == D("4.50")
    assert b.cash == D("90991") and b.equity == D("100081")
    assert b.closed == 0 and b.events[0].kind == "buy"
    # Смена цены закрытия не меняет размер на открытии.
    assert step(start(), bar(1, c=96), [S]).cash == b.cash
    assert start().positions == {}


def test_only_past_signals_and_matching_bars_are_permitted():
    with pytest.raises(ValueError):
        step(start(), bar(1), [S.model_copy(update={"day": DAY + timedelta(days=1)})])
    with pytest.raises(ValueError):
        settle(start(), DAY + timedelta(days=1), D(1000), [S], {}, {})
    with pytest.raises(ValueError):
        settle(start(), DAY + timedelta(days=1), D(1000), [S], {"SBER": bar(2)}, {})


def test_no_free_minimum_lot_no_averaging_no_margin():
    b = step(start(), bar(1), [S.model_copy(update={"lot": 1000})])
    assert not b.positions and b.skipped == 1
    b = step(start(), bar(1), [S, S.model_copy(update={"run": "r2"})])
    assert b.skipped == 1 and len(b.positions) == 1
    b = start()
    b.cash = D(5)
    assert not step(b, bar(1), [S]).positions
    assert step(start(), bar(1, low=100), [S.model_copy(update={"stop": D(99)})]).positions["SBER"].qty == 140


@pytest.mark.parametrize("o", [89, 90, 120, 122])
def test_gap_past_planned_levels_skips_entry(o):
    b = step(start(), bar(1, o, o+1, o-1, o), [S])
    assert b.skipped == 1 and b.cash == 100000 and not b.positions


def test_on_ambiguous_day_stop_first_and_both_fees_charged():
    b = step(start(), bar(1, h=130, low=80), [S])
    assert [e.kind for e in b.events] == ["buy", "stop"]
    assert b.closed == 1 and b.wins == 0 and b.cash == b.equity
    assert b.cash == D("99082.90")
    assert b.max_drawdown == D("0.9171")
    assert b.events[-1].pnl == D("-917.10")


def test_exit_gap_and_peak_to_trough_include_open_positions():
    b = step(start(), bar(1, h=112, c=110), [S])
    assert b.peak == b.equity
    b2 = step(b, bar(2, 70, 91, 69, 89))
    assert b2.events[0].price == D("69.965")
    assert b2.max_drawdown > 3 and b2.closed == 1
    assert b.closed == 0 and b.positions
    target = step(b, bar(2, 125, 130, 80, 90))
    assert target.wins == 1 and target.events[0].kind == "target"


def test_dividend_is_earned_only_if_held_on_cutoff_and_not_reinvested_before_payment():
    d = DividendItem(payment_date=DAY + timedelta(days=3), amount=D(2),
                     last_buy_date=DAY + timedelta(days=1))
    b = step(start(), bar(1), [S], [d])
    assert b.dividends == 0
    b2 = step(b, bar(2, h=122), [], [d])
    assert b2.equity == b2.cash + 180 and b2.dividends == 180
    assert b2.events[-1].pnl == b2.equity - 100000
    b3 = step(b2, bar(3), [], [d])
    assert b3.cash == b2.equity and b3.dividends == 180
    assert Book.model_validate_json(b3.model_dump_json()) == b3
    assert step(start(), bar(3), [S], [d]).dividends == 0
