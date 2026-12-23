from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from roaring_kittens.db.owner import claim_owner, get_owner_id
from roaring_kittens.db.users import get_user, upsert_user
from roaring_kittens.deps import Deps
from roaring_kittens.telegram.handlers.onboarding import (
    looks_like_invite, start_invite_redeem,
)

router = Router()

MAIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📊 Портфель"), KeyboardButton(text="💼 Сделки")],
        [KeyboardButton(text="📅 Дайджест"), KeyboardButton(text="💡 Спросить")],
        [KeyboardButton(text="📈 Стратегия"), KeyboardButton(text="📰 Новости")],
        [KeyboardButton(text="❓ Помощь")],
    ],
    resize_keyboard=True,
)

HELP_TEXT = (
    "🐱📈 <b>Roaring Kittens</b> — AI-помощник инвестора на Мосбирже.\n\n"
    "<b>💼 Сделки — главное:</b>\n"
    "Я сам слежу за новостями и рынком (каждый день сканирую топ бумаг индекса). "
    "Когда мой комитет аналитиков находит интересную покупку — присылаю идею: "
    "цена входа, 🎯 цель, 🛑 «продаём если» и размер под твой портфель. "
    "Жмёшь [✅ Беру] → покупаешь в Т-Инвестициях → я вижу покупку на счёте "
    "и веду сделку до сигнала выхода. Свои покупки тоже подхвачу.\n"
    "• <code>/deals</code> — идеи, открытые сделки с уровнями, закрытые с результатом\n\n"
    "<b>💡 Спросить (доступно всем, гости — 10/день):</b>\n"
    "• Кнопка «💡 Спросить» или <code>/ask SBER почему падает?</code>\n"
    "• /news — рынок и топ-10 за сутки · <code>/news SBER</code> — за неделю по бумаге\n"
    "• /reaction — движение цен после новостей · <code>/reaction IMOEX</code> — рынок\n"
    "• <code>/performance</code> — как меняются виртуальные 100 000 ₽ сканера\n"
    "• <code>/method</code> — правила виртуальной торговли\n"
    "• <code>/track</code> — точность прогнозов против IMOEX, включая промахи\n\n"
    "<b>Для подключённых (инвайт-код + свой Tinkoff-токен):</b>\n"
    "• <code>/portfolio</code> — портфель и P&amp;L · <code>/digest</code> — сводка (сама в 9:00)\n"
    "• <code>/council ТИКЕР</code> — полный разбор комитетом (4 аналитика + дебаты)\n"
    "• <code>/why</code> — почему держим каждую бумагу · "
    "<code>/history ТИКЕР</code> — прошлые разборы\n"
    "• <code>/watch ТИКЕР</code> / <code>/unwatch</code> / <code>/watchlist</code> — "
    "следить за бумагой без покупки\n"
    "• <code>/budget</code> — AI-бюджет · <code>/token</code> — сменить токен\n\n"
    "<b>Для владельца:</b> <code>/admin costs</code> — расходы OpenAI · "
    "<code>/admin news</code> — здоровье лент · "
    "<code>/admin</code> — юзеры и инвайты · "
    "<code>/insights</code> — уроки бота · <code>/seed_retro</code> — прогрев истории\n\n"
    "<b>Подключиться:</b> нужен инвайт-код от владельца — просто пришли его сюда."
)

@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, deps: Deps,
                    state: FSMContext) -> None:
    async with deps.session_factory() as session:
        just_claimed = await claim_owner(session, message.from_user.id)
        owner_id = await get_owner_id(session)
        # Свежая инсталляция: /start ПОСЛЕ старта процесса — users-строка admin'а
        # создаётся сразу, не дожидаясь миграции при следующем рестарте.
        if owner_id == message.from_user.id and \
                await get_user(session, message.from_user.id) is None:
            await upsert_user(session, message.from_user.id,
                              username=message.from_user.username, role="admin")
        await session.commit()

    # deep-link: t.me/<bot>?start=INV-… — сразу в онбординг
    arg = (command.args or "").strip().upper()
    if arg and looks_like_invite(arg):
        await start_invite_redeem(message, deps, state, arg)
        return

    if just_claimed:
        intro = ("👑 Ты — владелец бота: /portfolio и утренний дайджест "
                 "привязаны к твоему счёту Tinkoff.")
    elif owner_id == message.from_user.id:
        intro = "С возвращением! 👑"
    else:
        intro = ("Я открыт для всех: спрашивай про любую бумагу Мосбиржи через /ask.\n"
                 "Есть инвайт-код от владельца? Просто пришли его сюда (формат INV-…) — "
                 "подключу твой портфель.")

    await message.answer(
        f"🐱📈 <b>Roaring Kittens</b>\n\nЯ AI-аналитик по Мосбирже.\n{intro}\n\n"
        "Команды: /ask /portfolio /performance /digest /help",
        reply_markup=MAIN_MENU,
    )


@router.message(Command("help"))
@router.message(F.text == "❓ Помощь")
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT, reply_markup=MAIN_MENU)
