from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import structlog

from roaring_kittens.broker.fundamentals import format_dividend_summary
from roaring_kittens.broker.position_note import (
    position_note_from_snapshot, position_weight_pct,
)
from roaring_kittens.broker.tech import (
    Indicators, TechSummary, compute_indicators, compute_tech_summary,
)
from roaring_kittens.committee.memory import build_memory_note
from roaring_kittens.db.calls import get_last_call
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.repository import get_news_for_tickers, market_news
from roaring_kittens.universe.universe import Instrument

log = structlog.get_logger()

NEWS_WINDOW_DAYS = 7
CANDLES_DAYS = 90


@dataclass
class CouncilContext:
    ticker: str
    tech: TechSummary | None
    indicators: Indicators
    news_facts: list[NewsItem]
    crowd_posts: list[NewsItem]
    dividend_summary: str
    position_note: str | None          # None => у спрашивающего нет своего брокера
    position_weight_pct: Decimal | None
    prev_call_note: str | None
    memory_note: str | None = None
    market: list[NewsItem] = field(default_factory=list)


async def build_council_context(deps, instrument: Instrument, asked_by: int,
                                today: date,
                                include_memory: bool = True,
                                broker=None) -> CouncilContext:
    """broker — брокер СПРАШИВАЮЩЕГО (None => без блока позиции).
    Market data (свечи/дивиденды) всегда с системного deps.broker."""
    candles = await deps.broker.get_daily_candles(instrument.figi, days=CANDLES_DAYS)
    tech = compute_tech_summary(candles)
    indicators = compute_indicators(candles)

    since = datetime.now(tz=timezone.utc) - timedelta(days=NEWS_WINDOW_DAYS)
    async with deps.session_factory() as session:
        facts = await get_news_for_tickers(session, [instrument.ticker], since=since, limit=10)
        crowd = await get_news_for_tickers(session, [instrument.ticker], since=since,
                                           limit=10, crowd=True)
        market = await market_news(session, datetime.now(timezone.utc) - timedelta(hours=24),
                                   limit=3, broad_only=True)
        prev = await get_last_call(session, instrument.ticker)

    try:
        divs = await deps.broker.get_dividends(instrument.figi)
    except Exception as exc:
        log.warning("dividends_failed", ticker=instrument.ticker, error=str(exc))
        divs = []
    dividend_summary = format_dividend_summary(
        divs, tech.last_close if tech else None, today=today)

    position_note, weight = None, None
    if broker is not None:
        try:
            snap = await broker.get_portfolio()
            position_note = position_note_from_snapshot(snap, instrument.ticker)
            weight = position_weight_pct(snap, instrument.ticker)
        except Exception as exc:
            log.warning("council_position_failed", error=str(exc))

    prev_note = None
    if prev:
        days = (datetime.now(tz=timezone.utc) - prev.created_at).days
        prev_note = (f"Прошлый разбор бота ({days} дн назад): "
                     f"{prev.stance} {round(prev.confidence * 100)}%")

    memory_note = None
    if include_memory:  # авто-тезис (position-sync) память не использует — не тратим вызовы
        situation = f"{tech.as_text() if tech else 'нет техники'}; " + \
                    "; ".join(n.headline for n in facts[:5])
        memory_note = await build_memory_note(deps, instrument.ticker, situation,
                                              asked_by=asked_by)

    return CouncilContext(ticker=instrument.ticker, tech=tech, indicators=indicators,
                          news_facts=facts, crowd_posts=crowd,
                          dividend_summary=dividend_summary,
                          position_note=position_note, position_weight_pct=weight,
                          prev_call_note=prev_note, memory_note=memory_note, market=market)
