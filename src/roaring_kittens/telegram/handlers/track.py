from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from roaring_kittens.db.calls import count_unscored, get_scored_calls
from roaring_kittens.deps import Deps
from roaring_kittens.scoring import build_track_stats
from roaring_kittens.telegram.formatting import format_track

router = Router()


@router.message(Command("track"))
async def cmd_track(message: Message, deps: Deps, command: CommandObject) -> None:
    retro = (command.args or "").strip().lower() == "retro"
    async with deps.session_factory() as session:
        rows = await get_scored_calls(session)
        unscored = await count_unscored(session, retro=retro)
    stats = build_track_stats([r for r in rows if (r.source == "retro") == retro])
    note = ("🧪 Ретроспектива по выбранным задним числом бумагам. "
            "В прогнозы и доходность стратегии не входит." if retro else
            "Прогнозы без ретроспективы. /performance — доходность виртуального портфеля. "
            "Для ретроспективы — <code>/track retro</code>.")
    await message.answer(format_track(stats, unscored=unscored) + "\n\n" + note)
