"""Контроль ежедневного запуска сканера независимо от доступности брокера."""
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from roaring_kittens.alerts import send_alert
from roaring_kittens.db.tables import bot_state

RESULT_KEY = "scanner_result"
ALERT_KEY = "scanner_alerted_on"
OK = {"closed", "no_candidates", "no_pick", "no_buy", "buy"}
ISSUES = {
    "calendar_error": "Т-Банк не подтвердил расписание торгов",
    "weights_error": "нет весов бумаг в индексе",
    "screen_error": "не удалось оценить ни одной бумаги",
    "council_error": "не удалось завершить комитет или сохранить решение",
    "proposal_error": "не удалось подготовить или доставить часть идей",
    "failed": "запуск завершился с ошибкой",
    "missing": "нет результата утреннего запуска",
}


async def _save(factory, key: str, value: str) -> None:
    async with factory() as session:
        stmt = insert(bot_state).values(key=key, value=value)
        await session.execute(stmt.on_conflict_do_update(
            index_elements=[bot_state.c.key],
            set_={"value": value, "updated_at": func.now()}))
        await session.commit()


async def record_scan(factory, day: date, result: str) -> None:
    await _save(factory, RESULT_KEY, f"{day}:{result}")


async def check_scanner(deps, bot, owner_id: int, now: datetime) -> None:
    # Часовой пульс запускается в :50. Даём сканеру с 10:40 до 11:50.
    if now.weekday() >= 5 or not 11 <= now.hour < 22:
        return
    today = now.date().isoformat()
    async with deps.session_factory() as session:
        rows = await session.execute(select(bot_state.c.key, bot_state.c.value)
                                     .where(bot_state.c.key.in_([RESULT_KEY, ALERT_KEY])))
        state = dict(rows.all())
    day, _, result = state.get(RESULT_KEY, "").partition(":")
    if day != today:
        result = "missing"
    if result in OK or state.get(ALERT_KEY) == today:
        return
    reason = ISSUES.get(result, ISSUES["failed"])
    await send_alert(deps, bot, owner_id,
                     f"🩺 Сканер Мосбиржи за {now:%d.%m} — {reason}. "
                     "Сегодня идеи от сканера могли не прийти.")
    await _save(deps.session_factory, ALERT_KEY, today)
