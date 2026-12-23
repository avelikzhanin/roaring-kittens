"""Read-only public display of observed returns, never a trading recommendation."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from statistics import median

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy import select

from roaring_kittens.db.tables import news_events, news_reactions
from roaring_kittens.deps import Deps
from roaring_kittens.news.display import MSK, article_link
from roaring_kittens.news.reactions import HORIZONS, INDEX, Reaction
from roaring_kittens.telegram.formatting import esc

router = Router()

LABEL = {5: "5 мин", 15: "15 мин", 60: "1 ч", 1440: "24 ч"}


async def fetch_observations(session, now: datetime, ticker: str | None):
    e, r = news_events.c, news_reactions.c
    stmt = (select(e.source, e.url, e.headline, e.published_at, r.ticker, r.state)
            .join_from(news_reactions, news_events, e.id == r.event_id)
            .where(e.fetched_at >= now - timedelta(days=30),
                   r.ticker == ticker if ticker else r.ticker != INDEX)
            .order_by(e.fetched_at.desc(), r.ticker))
    return [(row, Reaction.model_validate(row.state)) for row in (await session.execute(stmt)).all()]


def pct(number: Decimal, unit="%") -> str:
    rounded = round(number, 2)
    return (f"{rounded:+.2f}" if rounded else "0,00").replace(".", ",") + unit


def movement(state: Reaction, minutes: int) -> str:
    change = state.change(minutes)
    if change is not None:
        return pct(change)
    if minutes in state.results or state.expired:
        return "н/д"
    return "…"


def format_reactions(observations, ticker: str | None) -> str:
    market = ticker == INDEX
    name = "Рыночные события · IMOEX" if market else esc(ticker or "Компании из топ-10")
    lines = [f"📉 <b>Реакция на новости · {name}</b>", "Последние 30 дней · МСК"]
    if not observations:
        lines += ["", "Подходящих событий пока нет. Измеряем только новые публикации "
                  "с момента запуска наблюдения."]
    else:
        ready = [s for _, s in observations if s.base and not s.delayed]
        late = sum(s.delayed for _, s in observations)
        waiting = sum(not s.base and not s.expired for _, s in observations)
        missing = sum(s.expired for _, s in observations)
        lines += ["", f"Наблюдений {len(observations)} · с задержкой {late} · ждут торгов {waiting}"]
        if missing:
            lines.append(f"Без начальной цены {missing}")
        if ready:
            lines += ["", "<b>Медиана размера движения без учёта знака</b>",
                      "Только при наличии торгов с первой минуты."]
            for h in HORIZONS:
                moves = [abs(c) for s in ready if (c := s.change(h)) is not None]
                value = f"{median(moves):.2f}%".replace(".", ",") if moves else "—"
                lines.append(f"{LABEL[h]} · {value} · замеров {len(moves)}")
        lines += ["", "<b>Последние события</b>"]
        for row, state in observations[:3]:
            when = state.received.astimezone(MSK)
            lines += ["", f"<b>{esc(row.ticker)}</b> · получено {when:%d.%m %H:%M:%S}",
                      article_link(row)]
            if not state.base:
                lines.append("Нет начальной цены." if state.expired else "Ждём первую полную минуту торгов.")
                continue
            at = state.base.at.astimezone(MSK)
            price = format(state.base.price.normalize(), "f").replace(".", ",")
            flag = " · с задержкой" if state.delayed else ""
            lines.append(f"Старт {at:%d.%m %H:%M} · {price} {'п.' if market else '₽'}{flag}")
            lines.append(" · ".join(f"{LABEL[h]} {movement(state, h)}" for h in HORIZONS))
            if not market:
                excess = [(h, v) for h in HORIZONS if (v := state.change(h, excess=True)) is not None]
                if excess:
                    lines.append("Сверх IMOEX, п.п. · " + " · ".join(
                        f"{LABEL[h]} {pct(v, '')}" for h, v in excess))
        lines += ["", "… — ждём данные · н/д — нет свечи к сроку.",
                  "От открытия первой полной минуты после получения. "
                  "Интервалы по часам. Движение цены не доказывает влияние новости."]
    lines += ["", "/reaction — компании · <code>/reaction SBER</code> — бумага",
              "<code>/reaction IMOEX</code> — общий фон рынка"]
    return "\n".join(lines)


@router.message(Command("reaction"))
async def cmd_reaction(message: Message, deps: Deps, command: CommandObject) -> None:
    arg = (command.args or "").strip().upper()
    ticker = None
    if arg == INDEX:
        ticker = INDEX
    elif arg:
        instrument = deps.universe.resolve(arg)
        if not instrument:
            await message.answer("Не нашёл бумагу. Например, /reaction SBER или /reaction IMOEX")
            return
        ticker = instrument.ticker
    async with deps.session_factory() as session:
        obs = await fetch_observations(session, datetime.now(timezone.utc), ticker)
    await message.answer(format_reactions(obs, ticker), disable_web_page_preview=True)
