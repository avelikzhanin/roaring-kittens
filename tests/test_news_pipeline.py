from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import os

import pytest
from sqlalchemy import func, select

from roaring_kittens import scheduler
from roaring_kittens.committee.impact import ImpactCheck
from roaring_kittens.db.tables import news_events, news_impacts, news_polls
from roaring_kittens.news import poll
from roaring_kittens.news.diagnostics import diagnostics
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.repository import get_news_for_tickers
from roaring_kittens.telegram.handlers.news import cmd_news


pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="no test DB")


async def test_real_time_collection_repeats_market_and_no_subscribers(db_session_factory, monkeypatch):
    stamp = datetime.now(timezone.utc) - timedelta(minutes=3)
    def story(s, slug, headline, age=0):
        return NewsItem(s, "https://example.com/" + slug, headline, None, stamp-timedelta(hours=age))

    async def feed(url, source):
        if source == "rbc":
            first = story(source, "first", "ВТБ одобрил дивиденды 5,2 рубля")
            return [first, first, story(source, "old", "ВТБ открыт для клиентов", age=2)]
        if source == "interfax":
            return [story(source, "copy", "ВТБ одобрил дивиденды 5.2 ₽!")]
        if source == "cbr":
            return [story(source, "rate", "Банк России сохранил ключевую ставку")]
        if source == "smartlab":
            return [story(source, "blog", "ВТБ одобрил дивиденды 5,2 рубля")]
        raise ValueError("MOEX feed unavailable")

    stock = NS(ticker="VTBR", figi="VTBR-figi")
    deps = NS(session_factory=db_session_factory, universe=NS(
        top_by_weight=lambda n: [stock], alias_map=lambda: {"VTBR": frozenset({"втб"})},
        resolve=lambda q: stock), llm=NS(parse=AsyncMock(return_value=ImpactCheck(
            impact="high", direction="bearish", reasoning_short="Ниже ожиданий"))))
    monkeypatch.setattr(poll, "fetch_feed", feed)
    bot = NS(send_message=AsyncMock())
    await scheduler.poll_news(deps, bot)
    await scheduler.poll_news(deps, bot)
    bot.send_message.assert_not_awaited()
    deps.llm.parse.assert_awaited_once()
    async with db_session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(news_events)) == 5
        assert await session.scalar(select(func.count()).select_from(news_impacts)) == 1
        assert await session.scalar(select(func.count()).select_from(news_polls)) == 10
        assert await session.scalar(select(func.sum(news_polls.c.repeats))) == 1
        assert await session.scalar(select(func.sum(news_polls.c.stale))) == 1
        facts = await get_news_for_tickers(session, ["VTBR"], stamp-timedelta(days=1))
        assert {n.url.rsplit("/", 1)[1] for n in facts} == {"first", "old"}
        opinions = await get_news_for_tickers(session, ["VTBR"], stamp-timedelta(days=1), crowd=True)
        assert [n.source for n in opinions] == ["smartlab"]
        text = await diagnostics(session, datetime.now(timezone.utc))
        assert "Мосбиржа" in text and "сбоев 2/2" in text and "Медиана 3.0" in text
        assert "Оценок ИИ по топ-10 — 1" in text
        assert "наблюдений /reaction за сутки — 2" in text
    msg = NS(answer=AsyncMock())
    await cmd_news(msg, deps)
    text = msg.answer.await_args.args[0]
    assert "негатив" in text and "ставку" in text and "/first" in text
    assert "/copy" not in text and "/blog" not in text and "/old" not in text
    await cmd_news(msg, deps, NS(args="VTBR"))
    text = msg.answer.await_args.args[0]
    assert "/first" in text and "/old" in text and "/blog" not in text
    assert await poll.unavailable_sources(db_session_factory, datetime.now(timezone.utc)) == []
    assert "moex" in await poll.unavailable_sources(
        db_session_factory, datetime.now(timezone.utc)+timedelta(minutes=21))


async def test_poll_window_health_survives_empty_result_and_legacy_time(db_session_factory):
    from roaring_kittens.news.display import article_link
    now = datetime.now(timezone.utc)
    async with db_session_factory() as session:
        await session.execute(news_events.insert().values(
            source="rbc", url="https://example.com/legacy", headline="Сбербанк",
            tickers=["SBER"], published_at=now-timedelta(hours=3),
            fetched_at=now-timedelta(minutes=2)))
        await session.commit()
        old = await get_news_for_tickers(session, ["SBER"], now-timedelta(hours=1))
        assert len(old) == 1 and "в базе с" in article_link(old[0])
    for ages in ([8, 7], [], [7, 5], [2, 1]):
        feed = [NewsItem("interfax", f"https://example.com/{n}", "Погода", None,
                         now-timedelta(minutes=n)) for n in ages]
        await poll._store(db_session_factory, "interfax", feed, {}, now)
    async with db_session_factory() as session:
        text = await diagnostics(session, datetime.now(timezone.utc))
        assert "сменилась целиком 1" in text and "сбоев 1/4" in text
        assert "Медиана" not in text


async def test_freshness_window_survives_restart_but_expires(db_session_factory):
    from roaring_kittens.news.repository import save_news
    now = datetime.now(timezone.utc)
    first, other, last = [NewsItem("interfax", "https://example.com/" + n,
                                   "Совет директоров ВТБ рекомендовал дивиденды", None,
                                   now, ["VTBR"]) for n in ["first", "other", "last"]]
    async with db_session_factory() as session:
        assert await save_news(session, [first]) == [first.url]
        await session.commit()
    async with db_session_factory() as session:
        assert await save_news(session, [other]) == []
        await session.execute(news_events.update().values(fetched_at=now-timedelta(hours=13)))
        await session.commit()
    async with db_session_factory() as session:
        assert await save_news(session, [last]) == [last.url]
