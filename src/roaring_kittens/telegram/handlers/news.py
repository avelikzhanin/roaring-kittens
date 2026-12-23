"""Public headlines and scanner observations. No private positions or API calls."""
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from roaring_kittens.deps import Deps
from roaring_kittens.news.display import article_link
from roaring_kittens.news.repository import get_news_for_tickers, latest_impacts, market_news
from roaring_kittens.scanner import SCAN_TOP_N
from roaring_kittens.telegram.formatting import esc

router = Router()
IMPACT = {"medium": "умеренное", "high": "высокое", "critical": "критическое"}
DIRECTION = {"bullish": "позитив", "bearish": "негатив", "ambiguous": "неоднозначно"}


@router.message(Command("news"))
@router.message(F.text == "📰 Новости")
async def cmd_news(message: Message, deps: Deps, command: CommandObject | None = None) -> None:
    arg = (command.args or "").strip() if command else ""
    now = datetime.now(timezone.utc)
    if arg:
        inst = deps.universe.resolve(arg)
        if inst is None:
            await message.answer("Бумага не найдена. Например, /news SBER")
            return
        async with deps.session_factory() as session:
            items = await get_news_for_tickers(session, [inst.ticker],
                                               now - timedelta(days=7), limit=7)
        lines = [f"📰 <b>{esc(inst.ticker)} · за 7 дней · МСК</b>", ""]
        lines.extend(f"• {article_link(i)}" for i in items)
        if not items:
            lines.append("Публикаций по бумаге за неделю в наших лентах нет.")
        lines += ["", f"Движение цены — <code>/reaction {esc(inst.ticker)}</code>"]
    else:
        since = now - timedelta(hours=24)
        top = [i.ticker for i in deps.universe.top_by_weight(SCAN_TOP_N)]
        async with deps.session_factory() as session:
            events = await latest_impacts(session, top, since, limit=4)
            market = await market_news(session, since, limit=8)
        lines = ["📰 <b>За сутки · МСК</b>", "", "<b>Компании из топ-10 · оценка ИИ</b>"]
        for row in events:
            lines.append(f"• <b>{esc(row.ticker)}</b> · влияние {IMPACT[row.impact]} · "
                         f"{DIRECTION[row.direction]}\n{article_link(row)}")
        if not events:
            lines.append("Пока нет оценок со значимостью от умеренной." if top else
                         "Не удалось получить состав топ-10.")
        lines += ["", "<b>Фон рынка</b>"]
        urls = {e.url for e in events}
        background = [n for n in market if n.url not in urls][:4]
        lines.extend(f"• {esc(i.market_topic)} · {article_link(i)}" for i in background)
        if not background:
            lines.append("Других публикаций по выбранным темам за сутки нет.")
        lines += ["", "Оценка влияния не означает сигнал к сделке.",
                  "/reaction — что произошло с ценами после новостей",
                  "По бумаге за неделю — <code>/news SBER</code>",
                  "Уведомления для подключённых — <code>/watch SBER</code>"]
    await message.answer("\n".join(lines), disable_web_page_preview=True)
