"""Deterministic, long-only simulation. All prices in RUB, all dates in Moscow."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, Field

from roaring_kittens.broker.models import Candle, DividendItem

STRATEGY = "scanner-v1"
INITIAL = Decimal(100_000)
FEE = Decimal("0.0005")
SLIP = Decimal("0.0005")
RISK = Decimal("0.01")
CAP = Decimal("0.15")
ZERO = Decimal(0)


def money(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Signal(BaseModel):
    run: str
    day: date
    ticker: str
    figi: str
    lot: int
    stop: Decimal
    target: Decimal


class Position(BaseModel):
    signal: Signal
    opened: date
    qty: int
    entry: Decimal
    cost: Decimal
    dividends: Decimal = ZERO
    mark: Decimal


class Receivable(BaseModel):
    ticker: str
    due: date | None
    amount: Decimal


class Event(BaseModel):
    kind: Literal["buy", "stop", "target", "dividend", "skip"]
    ticker: str
    run: str
    qty: int = 0
    price: Decimal | None = None
    fee: Decimal = ZERO
    pnl: Decimal | None = None
    reason: str = ""


class Book(BaseModel):
    start_day: date
    day: date
    base_index: Decimal
    index_close: Decimal
    cash: Decimal = INITIAL
    equity: Decimal = INITIAL
    peak: Decimal = INITIAL
    max_drawdown: Decimal = ZERO
    fees: Decimal = ZERO
    slippage: Decimal = ZERO
    dividends: Decimal = ZERO
    closed: int = 0
    wins: int = 0
    losses: int = 0
    skipped: int = 0
    positions: dict[str, Position] = Field(default_factory=dict)
    pending: list[Receivable] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)

    @classmethod
    def start(cls, day: date, index: Decimal) -> "Book":
        if index <= 0:
            raise ValueError("Invalid benchmark")
        return cls(start_day=day, day=day, base_index=index, index_close=index)

    @property
    def return_pct(self) -> Decimal:
        return (self.equity / INITIAL - 1) * 100

    @property
    def index_pct(self) -> Decimal:
        return (self.index_close / self.base_index - 1) * 100


def _buy(b: Book, s: Signal, opening: Decimal) -> None:
    def skip(reason: str):
        b.skipped += 1
        b.events.append(Event(kind="skip", ticker=s.ticker, run=s.run, reason=reason))

    if s.ticker in b.positions:
        return skip("already_held")
    price = opening * (1 + SLIP)
    if not (0 < s.stop < opening <= price < s.target):
        return skip("outside_levels")
    if s.lot <= 0:
        return skip("invalid_lot")
    # Use previous close NAV and opening prices only. No credit for today's sales.
    cost = price * (1 + FEE)
    risk = cost - s.stop * (1 - SLIP) * (1 - FEE)
    lots = int(min(b.cash / cost, b.equity * CAP / price, b.equity * RISK / risk) / s.lot)
    while lots:
        qty = lots * s.lot
        fee = money(qty * price * FEE)
        debit = money(qty * price) + fee
        stop_value = qty * s.stop * (1 - SLIP)
        if debit <= b.cash and debit - money(stop_value) + money(stop_value * FEE) <= b.equity * RISK:
            break
        lots -= 1
    if not lots:
        return skip("budget")
    b.cash -= debit
    b.fees += fee
    b.slippage += money(qty * (price - opening))
    b.positions[s.ticker] = Position(signal=s, opened=b.day, qty=qty,
                                     entry=price, cost=debit, mark=opening)
    b.events.append(Event(kind="buy", ticker=s.ticker, run=s.run, qty=qty,
                          price=price, fee=fee))


def _exit(b: Book, p: Position, bar: Candle) -> None:
    s = p.signal
    # Open is observed first. If both intraday levels are touched, assume stop first.
    if bar.open >= s.target:
        kind, raw = "target", s.target
    elif bar.low <= s.stop:
        kind, raw = "stop", min(bar.open, s.stop)
    elif bar.high >= s.target:
        kind, raw = "target", s.target
    else:
        p.mark = bar.close
        return
    price = raw * (1 - SLIP)
    fee = money(price * p.qty * FEE)
    proceeds = money(price * p.qty) - fee
    pnl = proceeds - p.cost + p.dividends
    b.cash += proceeds
    b.fees += fee
    b.slippage += money((raw - price) * p.qty)
    b.closed += 1
    b.wins += int(pnl > 0)
    b.losses += int(pnl < 0)
    b.events.append(Event(kind=kind, ticker=s.ticker, run=s.run, qty=p.qty,
                          price=price, fee=fee, pnl=pnl))
    del b.positions[s.ticker]


def settle(prev: Book, day: date, index: Decimal, signals: list[Signal],
           bars: dict[str, Candle], dividends: dict[str, list[DividendItem]]) -> Book:
    """Apply one completed session. Never mutate the last committed snapshot."""
    if day <= prev.day or index <= 0 or any(not prev.day <= s.day < day for s in signals):
        raise ValueError("Invalid settlement date or benchmark")
    for ticker in set(prev.positions) | {s.ticker for s in signals}:
        bar = bars.get(ticker)
        if (not bar or bar.day != day or bar.volume <= 0 or
                not 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
            raise ValueError(f"Missing or invalid bar for {ticker} on {day}")
    b = prev.model_copy(deep=True)
    b.day, b.index_close, b.events = day, index, []
    # Entitlement is determined at the previous close, even if sold at this open.
    for ticker, p in b.positions.items():
        for d in dividends[ticker]:
            if not d.last_buy_date or not prev.day <= d.last_buy_date < day or d.amount <= 0:
                continue
            if d.currency != "rub":
                raise ValueError(f"Non-RUB dividend for {ticker}")
            amount = money(d.amount * p.qty)
            b.dividends += amount
            p.dividends += amount
            b.pending.append(Receivable(ticker=ticker, due=d.payment_date, amount=amount))
            b.events.append(Event(kind="dividend", ticker=ticker, run=p.signal.run,
                                  qty=p.qty, price=d.amount))
    for s in signals:
        _buy(b, s, bars[s.ticker].open)
    for ticker, pos in list(b.positions.items()):
        _exit(b, pos, bars[ticker])
    b.cash += sum((r.amount for r in b.pending if r.due and r.due <= day), ZERO)
    b.pending = [r for r in b.pending if not r.due or r.due > day]
    b.equity = money(b.cash + sum(r.amount for r in b.pending)
                     + sum(p.qty * p.mark for p in b.positions.values()))
    b.peak = max(b.peak, b.equity)
    b.max_drawdown = max(b.max_drawdown, (b.peak - b.equity) * 100 / b.peak)
    return b
