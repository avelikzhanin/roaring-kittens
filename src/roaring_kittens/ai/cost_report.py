"""Aggregate the bot's token-cost estimates. No API billing credentials required."""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from roaring_kittens.db.tables import usage_log

NEWS_OPS = ("thesis_check", "impact_check")


async def cost_report(session, now) -> str:
    u = usage_log.c
    rows = (await session.execute(select(
        u.operation, func.count().label("calls"), func.sum(u.cost_usd).label("cost"),
        func.sum(u.cost_usd).filter(u.timestamp >= now - timedelta(hours=24)).label("today"),
    ).where(u.timestamp >= now - timedelta(days=30), u.timestamp <= now)
      .group_by(u.operation))).all()
    categories = ["Новости", "Сканер", "Комитеты", "Остальное"]
    totals = {name: [0, Decimal(0), Decimal(0)] for name in categories}
    for row in rows:
        key = ("Новости" if row.operation in NEWS_OPS else
               "Сканер" if row.operation == "scanner_screen" else
               "Комитеты" if row.operation.startswith("council_") else "Остальное")
        part = totals[key]
        part[0] += row.calls
        part[1] += row.cost
        part[2] += row.today or Decimal(0)
    calls, month, day = (sum(x) for x in zip(*totals.values()))
    lines = ["💵 <b>Расходы OpenAI по журналу бота</b>", "",
             f"За сутки ${day:.5f} · за 30 дней <b>${month:.5f}</b>",
             f"Вызовов за 30 дней — {calls}", ""]
    for name in categories:
        count, cost, last = totals[name]
        lines.append(f"{name} · {count} выз. · ${cost:.5f} за 30 дн · ${last:.5f} за сутки")
    lines += ["", "Новости включают классификацию и проверку причин держать акцию. "
              "Все комитеты, в том числе по новостям, посчитаны отдельно.",
              "Опрос лент и замеры цен не вызывают OpenAI. "
              "Оценка по токенам, без Railway. Счёт провайдера может отличаться."]
    return "\n".join(lines)
