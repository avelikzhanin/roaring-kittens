"""Portfolio-level return of the shared scanner. Reads only the virtual ledger."""
from datetime import date, datetime, timedelta
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy import select

from roaring_kittens.db import paper
from roaring_kittens.db.tables import bot_state
from roaring_kittens.deps import Deps
from roaring_kittens.paper.engine import INITIAL, Book, Signal
from roaring_kittens.scanner_health import RESULT_KEY
from roaring_kittens.telegram.formatting import esc, fmt_price

router = Router()

METHOD = (
    "🧮 <b>Как считаем результат</b>\n\n"
    "Только новые покупки, одобренные комитетом после автоматического сканирования. "
    "Ваши сделки, ручные запросы и разборы задним числом не участвуют.\n\n"
    "Старт — 100 000 ₽. Покупаем целыми лотами на открытии следующей сессии. "
    "До 15% капитала на бумагу, плановый риск до 1%. При скачке цены убыток может быть больше. "
    "Если при открытии цена уже вне границ идеи или лот не помещается в лимиты, пропускаем.\n\n"
    "Выход по цели или стопу. Если за день цена достигла обоих уровней и порядок неизвестен, "
    "сначала учитываем стоп. При открытии ниже стопа берём цену открытия.\n\n"
    "На покупку и продажу закладываем по 0,05% комиссии и 0,05% проскальзывания. "
    "Учитываем рублёвые дивиденды до налогов, если известен последний день покупки. "
    "До даты выплаты они недоступны для покупки акций. Проценты на деньги не начисляем. "
    "Дробления акций автоматически не обрабатываем.\n\n"
    "Просадка измеряется по закрытиям. Считаем по итогам предыдущих сессий "
    "в 08:05, 12:05 и 20:05 МСК.\n\n"
    "Сравнение с <a href=\"https://www.moex.com/ru/index/totalreturn/MCFTR\">"
    "индексом Мосбиржи полной доходности MCFTR</a> за те же даты. "
    "Результат модели не гарантирует доходность реальных сделок."
)


def rub(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def signed(value: Decimal) -> str:
    return f"{value:+.2f}".replace(".", ",")


def scanner_note(result: str | None, today: date) -> str:
    if not result:
        return ""
    day, _, status = result.partition(":")
    if day != today.isoformat():
        return ""
    return {
        "no_pick": "Сегодня сканер не нашёл кандидата для покупки.",
        "no_candidates": "Сегодня нет новых бумаг для оценки.",
        "closed": "Сегодня по календарю нет торгов.",
        "no_buy": "Сегодня комитет не одобрил покупку.",
        "buy": "Сегодня появилась новая идея сканера.",
        "proposal_error": "Есть сигнал, часть уведомлений не доставлена.",
    }.get(status, "⚠️ Сегодня сканирование не завершилось.")


def format_activity(books: list[Book]) -> str:
    labels = {"buy": "Покупка", "target": "Цель", "stop": "Стоп", "dividend": "Дивиденды"}
    skips = {"already_held": "уже в портфеле", "outside_levels": "вне уровней",
             "budget": "не хватает лимита на лот", "invalid_lot": "нет размера лота"}
    lines = ["📒 <b>Последние события виртуального портфеля</b>"]
    for book in books:
        for event in reversed(book.events):
            line = f"{book.day:%d.%m.%y} · {esc(event.ticker)} · "
            if event.kind == "skip":
                line += "Пропуск — " + skips.get(event.reason, "условия не выполнены")
            else:
                line += f"{labels[event.kind]} · {event.qty} × {fmt_price(event.price)} ₽"
                if event.pnl is not None:
                    line += f" · итог {rub(event.pnl)}"
            lines.append(line)
    if len(lines) == 1:
        lines.append("Пока нет исполненных или пропущенных сигналов.")
    return "\n".join(lines[:13] + ["", "/performance — весь портфель"])


def format_performance(start: date, book: Book | None, pending: list[Signal],
                       today: date, error: bool = False) -> str:
    lines = ["📊 <b>Виртуальный портфель сканера</b>", ""]
    if error:
        lines.append("⚠️ Последний расчёт не завершён. Данные могут устареть.")
    if not book:
        lines += [f"Старт эксперимента {start:%d.%m.%Y} · {rub(INITIAL)}",
                  "Ждём первый итог торгов для сравнения с индексом. "
                  "Проверяем данные за прошедший день с 08:05 МСК."]
    else:
        count = book.closed + len(book.positions)
        lines.append(f"{book.start_day:%d.%m.%Y} — {book.day:%d.%m.%Y} · по закрытию")
        if today - book.day > timedelta(days=3):
            lines.append("⚠️ С последней оценки прошло больше трёх дней.")
        lines += [f"Старт {rub(INITIAL)} → <b>{rub(book.equity)}</b>",
                  f"Результат {rub(book.equity - INITIAL)} ({signed(book.return_pct)}%)",
                  f"Свободно {rub(book.cash)}",
                  f"В акциях {rub(sum((p.mark * p.qty for p in book.positions.values()), Decimal(0)))}"]
        if book.pending:
            lines.append(f"К получению {rub(sum(r.amount for r in book.pending))}")
        if book.day > book.start_day:
            lines += ["", '<a href="https://www.moex.com/ru/index/totalreturn/MCFTR">'
                      f'MCFTR с дивидендами</a>  {signed(book.index_pct)}%',
                      f"Разница с индексом {signed(book.return_pct - book.index_pct)} п.п.",
                      f"Макс. просадка по закрытиям {book.max_drawdown:.2f}%"]
        lines += ["", f"Сигналов обработано {count + book.skipped} · пропущено {book.skipped}",
                  f"Открыто {len(book.positions)} · закрыто {book.closed}"]
        if book.closed:
            lines.append(f"В плюс {book.wins} · в минус {book.losses} · "
                         f"без изменения {book.closed - book.wins - book.losses}")
        if not count:
            lines.append("Покупок пока не было. Весь капитал остаётся в деньгах.")
        elif not book.closed:
            lines.append("Закрытых сделок пока нет. Оценка учитывает открытые позиции.")
        if count:
            lines += [f"Комиссии {rub(book.fees)} · проскальзывание {rub(book.slippage)}",
                      f"Начислено дивидендов {rub(book.dividends)}"]
        for ticker, p in sorted(book.positions.items())[:10]:
            lines.append(f"• {esc(ticker)} · {p.qty} шт. · {fmt_price(p.entry)} → "
                         f"{fmt_price(p.mark)} ₽ · цель {fmt_price(p.signal.target)}, "
                         f"стоп {fmt_price(p.signal.stop)}")
        if len(book.positions) > 10:
            lines.append(f"И ещё {len(book.positions) - 10} позиций")
    if pending:
        lines += ["", f"Ждут оценки по следующей сессии — {len(pending)}",
                  ", ".join(esc(s.ticker) for s in pending[:10])]
    lines += ["", "Модель до налогов. Реальных заявок нет.",
              "<code>/performance log</code> — события · /method — правила"]
    return "\n".join(lines)


@router.message(Command("performance"))
@router.message(F.text == "📈 Стратегия")
async def cmd_performance(message: Message, deps: Deps,
                          command: CommandObject | None = None) -> None:
    today = datetime.now(paper.MSK).date()
    if command and (command.args or "").strip().lower() == "log":
        async with deps.session_factory() as session:
            events = await paper.recent_activity(session)
        await message.answer(format_activity(events))
        return
    async with deps.session_factory() as session:
        start = await paper.start_date(session)
        book = await paper.latest(session)
        pending = await paper.pending_signals(session, book.day if book else start)
        error = await paper.last_error(session)
        status = await session.scalar(select(bot_state.c.value).where(bot_state.c.key == RESULT_KEY))
    text = format_performance(start, book, pending, today, error)
    note = scanner_note(status, today)
    await message.answer(text + (f"\n\n{note}" if note else ""), disable_web_page_preview=True)


@router.message(Command("method"))
async def cmd_method(message: Message) -> None:
    await message.answer(METHOD, disable_web_page_preview=True)
