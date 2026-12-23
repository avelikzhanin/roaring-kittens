from datetime import datetime, timedelta, timezone
from decimal import Decimal

import structlog
from pydantic import BaseModel, Field

from roaring_kittens.ai.analyst import run_analyst
from roaring_kittens.ai.models import ANALYSIS_MODEL
from roaring_kittens.broker.models import PortfolioSnapshot, Position
from roaring_kittens.broker.tech import compute_tech_summary
from roaring_kittens.db.calls import save_call
from roaring_kittens.deps import Deps
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.repository import get_news_for_tickers
from roaring_kittens.telegram.formatting import STANCE_EMOJI, format_portfolio

log = structlog.get_logger()


class DigestSummary(BaseModel):
    market_comment: str = Field(description="2-3 предложения: что важного для портфеля из новостей")
    watch_today: list[str] = Field(description="0-3 пункта: за чем следить сегодня")


DIGEST_SYSTEM = """Ты — утренний аналитик-ассистент частного инвестора на Мосбирже.
По его портфелю и ночным новостям дай короткий комментарий: что важно, за чем следить.
Не выдумывай числа и события. Если новостей мало — так и скажи. Пиши по-русски."""


STALE_BANNER_AFTER = timedelta(hours=1)
STALE_ABORT_AFTER = timedelta(hours=24)
MSK = timezone(timedelta(hours=3))


def staleness_verdict(age: timedelta | None,
                      now: datetime | None = None) -> tuple[str, str | None]:
    """('ok'|'banner'|'abort', текст). Дайджест не должен выдавать старый снимок
    счёта за сегодняшний (инцидент 09.2026 — месяц застывших цифр)."""
    if age is None or age < STALE_BANNER_AFTER:
        return "ok", None
    now = now or datetime.now(tz=timezone.utc)
    taken = (now - age).astimezone(MSK)
    if age >= STALE_ABORT_AFTER:
        return "abort", (f"⚠️ Не вижу твой счёт уже {age.days} дн — Tinkoff API не "
                         f"отвечает (последние данные {taken:%d.%m %H:%M} МСК). "
                         f"Дайджест приостановлен, пришлю обычный, как только "
                         f"связь вернётся.")
    return "banner", (f"⚠️ Данные счёта от {taken:%d.%m %H:%M} МСК — Tinkoff "
                      f"временно недоступен, цифры ниже могли устареть.")


NO_PORTFOLIO_TEXT = ("⚠️ Не вижу твой счёт — Tinkoff API не отвечает. Дайджест "
                     "приостановлен, пришлю обычный, как только связь вернётся.")


def build_digest_text(snap: PortfolioSnapshot, news_by_ticker: dict[str, list[NewsItem]],
                      ai_summary: str | None, banner: str | None = None) -> str:
    parts = ["☀️ <b>Доброе утро!</b>", ""]
    if banner:
        parts += [banner, ""]
    parts += [format_portfolio(snap), ""]
    if news_by_ticker:
        parts.append("📰 <b>Новости по позициям:</b>")
        for ticker, items in news_by_ticker.items():
            for n in items[:3]:
                from roaring_kittens.news.display import article_link
                parts.append(f"• <b>{ticker}</b> · {article_link(n)}")
        parts.append("")
    else:
        parts.append("📰 По твоим позициям нет свежих новостей.\n")
    if ai_summary:
        parts.append(f"🤖 {ai_summary}")
    return "\n".join(parts)


async def build_spotlight(deps: Deps, position: Position, asked_by: int) -> str | None:
    """Разбор дня для тихого утра (нет новостей) — переиспользует одиночный аналитик."""
    try:
        candles = await deps.broker.get_daily_candles(position.figi)
        tech = compute_tech_summary(candles)
        report = await run_analyst(deps.llm, position.ticker, tech, [], None)
    except Exception as exc:
        log.error("spotlight_failed", ticker=position.ticker, error=str(exc))
        return None
    embedding = None
    try:
        embedding = await deps.embedder.embed(
            f"{position.ticker} {report.stance}: {report.summary}",
            operation="embed_call")
    except Exception as exc:
        log.warning("embed_call_failed", error=str(exc))
    try:  # запись вызова не должна ронять дайджест
        async with deps.session_factory() as session:
            await save_call(session, asked_by=asked_by, ticker=position.ticker,
                            figi=position.figi, source="spotlight", question=None,
                            stance=report.stance, confidence=report.confidence,
                            summary=report.summary,
                            price_at_call=tech.last_close if tech else None,
                            news_urls=[], embedding=embedding)
            await session.commit()
    except Exception as exc:
        log.error("save_call_failed", ticker=position.ticker, error=str(exc))
    emoji = STANCE_EMOJI.get(report.stance, "")
    return f"🔎 <b>Разбор дня — {position.ticker}</b> {emoji}\n{report.summary}"


async def run_morning_digest(deps: Deps, bot, chat_id: int, broker=None,
                             allow_spotlight: bool = True) -> None:
    """broker — брокер получателя; None = системный (обратная совместимость).
    allow_spotlight=False — бюджет исчерпан: тихое утро без LLM-разбора дня."""
    from roaring_kittens.users_service import cached_portfolio_age, get_cached_portfolio
    broker = broker or deps.broker
    # кэш: снимок positions_sync (8:50) переиспользуется в 9:00 — один Tinkoff-запрос
    snap = await get_cached_portfolio(deps, chat_id, broker)
    if snap is None:  # кэш пуст (рестарт) и запрос упал — честно, без LLM
        try:
            snap = await broker.get_portfolio()
        except Exception as exc:
            log.warning("digest_aborted_no_portfolio", chat=chat_id, error=str(exc))
            await bot.send_message(chat_id, NO_PORTFOLIO_TEXT)
            return
    kind, note = staleness_verdict(cached_portfolio_age(deps, chat_id))
    if kind == "abort":
        log.warning("digest_aborted_stale_portfolio", chat=chat_id)
        await bot.send_message(chat_id, note)
        return
    banner = note if kind == "banner" else None
    tickers = [p.ticker for p in snap.positions]
    since = datetime.now(tz=timezone.utc) - timedelta(hours=16)
    news_by_ticker: dict[str, list[NewsItem]] = {}
    if tickers:
        async with deps.session_factory() as session:
            all_news = await get_news_for_tickers(session, tickers, since=since)
        from roaring_kittens.news.sources import CROWD_SOURCES
        all_news = [n for n in all_news if n.source not in CROWD_SOURCES]
        for n in all_news:
            for t in n.tickers:
                if t in tickers:
                    news_by_ticker.setdefault(t, []).append(n)

    ai_summary = None
    if news_by_ticker:
        headlines = "\n".join(f"- {t}: {n.headline}" for t, items in news_by_ticker.items()
                              for n in items[:3])
        positions = ", ".join(f"{p.ticker} ({p.pnl_pct:+}%)" for p in snap.positions)
        try:
            result = await deps.llm.parse(
                model=ANALYSIS_MODEL, operation="morning_digest",
                messages=[{"role": "system", "content": DIGEST_SYSTEM},
                          {"role": "user", "content": f"Портфель: {positions}\n\nНовости:\n{headlines}"}],
                schema=DigestSummary,
            )
            watch = "".join(f"\n• {w}" for w in result.watch_today)
            ai_summary = result.market_comment + (f"\n\n👀 <b>Следить:</b>{watch}" if watch else "")
        except Exception as exc:
            log.error("digest_llm_failed", error=str(exc))

    text = build_digest_text(snap, news_by_ticker, ai_summary, banner=banner)

    from roaring_kittens.db.deals import list_deals
    from roaring_kittens.telegram.formatting import fmt_price
    async with deps.session_factory() as session:
        open_deals = await list_deals(session, chat_id, statuses=("active",))
    if open_deals:
        deal_lines = ["", "💼 <b>Твои сделки:</b>"]
        for d in open_deals:
            entry = d.entry_actual or d.entry_suggested
            pos = next((p for p in snap.positions if p.ticker == d.ticker), None)
            now_p = pos.current_price if pos else None
            pnl = ""
            if now_p and entry:
                p = ((now_p - entry) / entry * 100).quantize(Decimal("0.1"))
                pnl = f" · {'+' if p >= 0 else ''}{p}%"
            deal_lines.append(f"№{d.deal_no} {d.ticker} · вход {fmt_price(entry)}"
                              f"{f' → {fmt_price(now_p)}' if now_p else ''} ₽{pnl}"
                              f" · цель {fmt_price(d.target_price)} / "
                              f"выход {fmt_price(d.exit_price)}")
        text += "\n" + "\n".join(deal_lines)

    # Тихое утро: новостей нет, но дайджест не должен быть пустым — даём разбор дня по ротации.
    if not news_by_ticker and snap.positions and allow_spotlight:
        idx = datetime.now(tz=timezone.utc).timetuple().tm_yday % len(snap.positions)
        spotlight = await build_spotlight(deps, snap.positions[idx], asked_by=chat_id)
        if spotlight:
            text += "\n\n" + spotlight

    await bot.send_message(chat_id, text)
    log.info("digest_sent", tickers=len(tickers), with_ai=ai_summary is not None,
             quiet_day=not news_by_ticker)
