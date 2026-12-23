"""Descriptive event study in wall time. No trades, inference or model calls."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, Field

from roaring_kittens.broker.models import MinuteBar

INDEX = "IMOEX"
INDEX_FIGI = "BBG00KDWPPW2"
HORIZONS = (5, 15, 60, 1440)
MINUTE = timedelta(minutes=1)
SEARCH_STEP = timedelta(hours=12)
MAX_WAIT = timedelta(days=14)
GRACE = timedelta(minutes=20)


def ceil_minute(stamp: datetime) -> datetime:
    if stamp.tzinfo is None:
        raise ValueError("Timezone required")
    start = stamp.astimezone(timezone.utc).replace(second=0, microsecond=0)
    return start if stamp == start else start + MINUTE


class Point(BaseModel):
    at: AwareDatetime
    price: Decimal = Field(gt=0)
    index: Decimal | None = Field(default=None, gt=0)


class Reaction(BaseModel):
    received: AwareDatetime
    cursor: AwareDatetime
    base: Point | None = None
    # A missing key means pending. A null value means no matching completed minute.
    results: dict[int, Point | None] = Field(default_factory=dict)
    expired: bool = False

    @classmethod
    def new(cls, received: datetime) -> "Reaction":
        return cls(received=received, cursor=ceil_minute(received))

    @property
    def delayed(self) -> bool:
        return bool(self.base and self.base.at > ceil_minute(self.received))

    def change(self, minutes: int, *, excess=False) -> Decimal | None:
        p = self.results.get(minutes)
        if not self.base or not p:
            return None
        raw = (p.price / self.base.price - 1) * 100
        if not excess:
            return raw
        if self.base.index is None or p.index is None:
            return None
        return raw - (p.index / self.base.index - 1) * 100


class MinuteReader:
    """Short-lived per-job cache. Group overlapping requests without polling idle symbols."""

    def __init__(self, broker):
        self.broker = broker
        self.cache: dict[tuple, dict[datetime, MinuteBar]] = {}

    async def read(self, figi: str, begin: datetime, end: datetime) -> dict[datetime, MinuteBar]:
        if end - begin < 2 * MINUTE:
            begin = end - 2 * MINUTE
        key = (figi, begin, end)
        if key not in self.cache:
            bars = await self.broker.minute_bars(*key)
            self.cache[key] = {
                c.start: c for c in bars if begin <= c.start < end
                and c.open > 0 and c.close > 0 and (figi == INDEX_FIGI or c.volume > 0)
            }
        return self.cache[key]


async def advance(state: Reaction, figi: str, now: datetime, reader: MinuteReader) -> datetime | None:
    """Advance a private copy. The caller saves all changes or none if the API fails."""
    cutoff = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    if state.expired:
        return None
    baseline_bars = {}
    if state.base is None:
        first = state.cursor
        last = min(cutoff, first + SEARCH_STEP, ceil_minute(state.received) + MAX_WAIT)
        if last < first + MINUTE:
            return first + MINUTE
        baseline_bars = await reader.read(figi, first, last)
        at = min((m for m in baseline_bars if first <= m < last), default=None)
        if at is None:
            # Search the backlog in bounded windows. Keep the recent edge for feed delays.
            if last >= ceil_minute(state.received) + MAX_WAIT:
                state.expired = True
                return None
            state.cursor = max(first, min(last, cutoff - GRACE))
            return now + (MINUTE if last < cutoff - GRACE else 15 * MINUTE)
        market = (baseline_bars if figi == INDEX_FIGI
                  else await reader.read(INDEX_FIGI, at, at + MINUTE))
        state.base = Point(at=at, price=baseline_bars[at].open,
                           index=market[at].open if at in market else None)

    pending = []
    for h in HORIZONS:
        if h in state.results:
            continue
        target = state.base.at + h * MINUTE
        if cutoff < target:
            pending.append(target)
            continue
        # The close of the bar starting at target-1min is the mark AT target.
        minute = target - MINUTE
        bars = baseline_bars if minute in baseline_bars else await reader.read(figi, minute, target)
        bar = bars.get(minute)
        if bar is None:
            if now < target + GRACE:
                pending.append(now + 3 * MINUTE)
            else:
                state.results[h] = None
            continue
        market = (bars if figi == INDEX_FIGI
                  else await reader.read(INDEX_FIGI, minute, target))
        state.results[h] = Point(at=target, price=bar.close,
                                 index=market[minute].close if minute in market else None)
    return min(pending, default=None)
