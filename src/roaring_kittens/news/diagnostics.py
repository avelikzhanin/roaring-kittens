"""Rolling collection statistics; no user or portfolio data."""
from datetime import timedelta

from sqlalchemy import func, select

from roaring_kittens.db.tables import news_events, news_impacts, news_polls, news_reactions
from roaring_kittens.news.display import MSK
from roaring_kittens.news.sources import LABELS, SOURCES


async def diagnostics(session, now) -> str:
    since = now - timedelta(hours=24)
    p, e, i = news_polls.c, news_events.c, news_impacts.c
    rows = (await session.execute(select(
        p.source, func.max(p.checked_at).filter(p.ok).label("last_ok"),
        func.count().label("attempts"), func.count().filter(~p.ok).label("failed"),
        func.count().filter(p.rotated).label("gaps"),
        func.sum(p.inserted).label("stories"), func.sum(p.repeats).label("repeats"),
        func.sum(p.stale).label("stale"),
    ).where(p.checked_at >= since).group_by(p.source))).all()
    polls = {row.source: row for row in rows}
    # First poll marks the boundary after the old timezone conversion bug.
    start = await session.scalar(select(func.min(p.checked_at)))
    lines = ["🩺 <b>Ленты за последние 24 часа · МСК</b>"]
    if start is None:
        return lines[0] + "\nПока нет проверок."
    if start > since:
        lines.append(f"Наблюдаем с {start.astimezone(MSK):%d.%m %H:%M}")
    delay = func.extract("epoch", e.fetched_at - e.published_at)
    lags = (await session.execute(select(
        e.source, func.percentile_cont(0.5).within_group(delay).label("median"),
        func.percentile_cont(0.9).within_group(delay).label("p90"),
    ).where(e.fetched_at >= since, e.utc_verified, ~e.is_repeat).group_by(e.source))).all()
    lag = {row.source: row for row in lags}
    for source, _ in SOURCES:
        row = polls.get(source)
        name = LABELS[source]
        if not row:
            lines += ["", f"⚠️ {name} · нет проверок за сутки"]
            continue
        last = row.last_ok.astimezone(MSK).strftime("%H:%M") if row.last_ok else "—"
        badge = "⚠️ " if not row.last_ok or now - row.last_ok > timedelta(minutes=20) else ""
        lines += ["", f"{badge}<b>{name}</b> · успех {last} · сбоев {row.failed}/{row.attempts}",
                  f"Новых {row.stories} · повторов {row.repeats} · старше часа {row.stale}"]
        if source in lag:
            lines.append(f"Медиана {lag[source].median / 60:.1f} мин · "
                         f"90% за {lag[source].p90 / 60:.1f} мин")
        if row.gaps:
            lines.append(f"⚠️ Лента сменилась целиком {row.gaps} раз, возможны пропуски.")
    count, high = (await session.execute(select(
        func.count(), func.count().filter(i.impact.in_(("critical", "high")))
    ).select_from(news_impacts).where(i.assessed_at >= since))).one()
    r = news_reactions.c
    tracked, overdue = (await session.execute(select(
        func.count().filter(e.fetched_at >= since),
        func.count().filter(r.next_due < now - timedelta(minutes=5)),
    ).join_from(news_reactions, news_events, r.event_id == e.id)
      .where((e.fetched_at >= since) | r.next_due.is_not(None)))).one()
    lines += ["", f"Оценок ИИ по топ-10 — {count}, из них важных — {high}.",
              f"Новых наблюдений /reaction за сутки — {tracked}. "
              f"Просрочено проверок более чем на 5 минут — {overdue}.",
              "Расходы OpenAI — <code>/admin costs</code>.",
              "Задержка от публикации до записи. Повторы — новые ссылки с совпавшим заголовком. "
              "Смартлаб используется только для оценки настроений."]
    return "\n".join(lines)
