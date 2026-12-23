from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from roaring_kittens import scheduler
from roaring_kittens.news import rss
from roaring_kittens.news.display import article_link
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.routing import classify, story_key
from roaring_kittens.universe.seed import EXTRA_ALIASES, SEED_TICKERS

NOW = datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc)
ALIASES = {s: frozenset([s.lower(), *EXTRA_ALIASES.get(s, [])]) for s in SEED_TICKERS}


def event(headline, *, source="rbc", url="https://example.com/a", body=None):
    item = NewsItem(source, url, headline, body, NOW)
    classify(item, ALIASES, NOW)
    return item


async def test_moscow_rss_and_exchange_wall_times_are_the_same_instant():
    xml = """<rss version="2.0"><channel>
    <item><title>News</title><link>https://example.com/story</link>
    <pubDate>Wed, 23 Dec 2026 10:00:00 +0300</pubDate></item>
    <item><title>No time</title><link>https://example.com/no</link></item>
    </channel></rss>"""
    rows = await rss.fetch_feed("https://example.com", "rbc",
        httpx.MockTransport(lambda req: httpx.Response(200, text=xml)))
    assert len(rows) == 1 and rows[0].published_at == NOW
    data = {"sitenews": {"columns": ["id", "title", "published_at"],
                         "data": [[42, "Time", "2026-12-23 10:00:00"]]}}
    moex = await rss.fetch_feed("https://example.com", "moex",
        httpx.MockTransport(lambda req: httpx.Response(200, json=data)))
    assert moex[0].published_at == NOW and moex[0].url == "https://www.moex.com/n42"


async def test_exchange_uses_article_body_and_does_not_repeat_requests(monkeypatch):
    from collections import OrderedDict
    monkeypatch.setattr(rss, "_details", OrderedDict())
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if "sitenews/" in req.url.path:
            return httpx.Response(200, json={"content": {"columns": ["id", "body"],
                "data": [[99, "<p>Приостановлены торги акциями ВТБ</p>"]]}})
        return httpx.Response(200, json={"sitenews": {"columns": ["id", "title", "published_at"],
                "data": [[99, "О приостановке торгов", "2026-12-23 10:00:00"]]}})

    for _ in range(2):
        rows = await rss.fetch_feed("https://example.com", "moex", httpx.MockTransport(handle))
        assert classify(rows[0], ALIASES, NOW) and rows[0].tickers == ["VTBR"]
    assert len(calls) == 3


@pytest.mark.parametrize("title,topic", [
    ("ЦБ сохранил ключевую ставку на уровне 15%", "Ставка"),
    ("Трамп объявил о введении пошлин", "Внешний фон"),
    ("В Персидском заливе атакован нефтяной танкер", "Нефть и газ"),
    ("США расширили санкции", "Санкции"),
    ("Илон Маск написал о дне рождения", None),
])
def test_market_without_issuer_is_separate(title, topic):
    e = event(title)
    assert e.market_topic == topic and e.tickers == []
    assert event(title, source="smartlab").market_topic is None


def test_false_positives_and_negative_changes():
    assert not event("Индекс Мосбиржи вырос на 3%").tickers
    assert not event("Торги акциями ВТБ на Мосбирже").tickers == ["MOEX", "VTBR"]
    assert event("Мосбиржа опубликовала квартальную прибыль").tickers == ["MOEX"]
    assert not event("Газпромбанк и Газпром нефть открыли офис").tickers
    assert not event("Сбережения граждан выросли").tickers
    assert event("Газпром и ВТБ объявили о дивидендах").tickers == ["GAZP", "VTBR"]
    assert event("Сбер и Татнефть опубликовали отчётность").tickers == ["SBER", "TATN"]
    assert event("Торги на Мосбирже приостановлены").tickers == []
    assert event("ВТБ & дивиденды", url='https://x.ru/?a=1&b=2').tickers == ["VTBR"]
    link = article_link(event("<ВТБ> & дивиденды", url='https://x.ru/?a=1&b=2'))
    assert "&lt;ВТБ&gt;" in link and "&amp;b" in link and "10:00" in link
    a = event("ВТБ одобрил дивиденды 5,2 рубля")
    assert story_key(a) == story_key(event("«ВТБ» одобрил дивиденды 5.2 ₽!", source="interfax"))
    for title in ("ВТБ одобрил дивиденды 5,3 рубля", "ВТБ не одобрил дивиденды 5,2 рубля",
                  "ВТБ рекомендовал дивиденды 5,2 рубля"):
        assert story_key(a) != story_key(event(title))
    assert story_key(a) != story_key(event(a.headline, source="smartlab"))
    assert not classify(a, ALIASES, NOW - timedelta(minutes=5))


async def test_active_thesis_does_not_mask_an_unhandled_event(monkeypatch):
    deps = NS(session_factory=MagicMock())
    monkeypatch.setattr(scheduler, "list_active_users", AsyncMock(return_value=[NS(telegram_id=2)]))
    monkeypatch.setattr(scheduler, "get_user_broker", AsyncMock(return_value=None))
    monkeypatch.setattr(scheduler, "list_watchlist", AsyncMock(return_value=[]))
    monkeypatch.setattr(scheduler, "get_active_theses", AsyncMock(return_value=[NS(ticker="SBER")]))
    assert await scheduler._collect_impact_interests(deps, {}) == {2: {"SBER"}}
    assert await scheduler._collect_impact_interests(deps, {2: {"SBER"}}) == {}


async def test_top_assessed_once_per_item_across_users_and_links_right_story(monkeypatch):
    deps = NS(session_factory=MagicMock(), llm=None,
              universe=NS(top_by_weight=lambda n: [NS(ticker="VTBR")]))
    minor, major = event("ВТБ открыл отделение"), event("ВТБ отменил дивиденды")
    monkeypatch.setattr(scheduler, "_collect_impact_interests", AsyncMock(
        return_value={1: {"VTBR"}, 2: {"VTBR"}}))
    monkeypatch.setattr(scheduler, "_budget_mode_for", AsyncMock(return_value=("ok", True)))
    monkeypatch.setattr(scheduler, "run_impact_check", AsyncMock(
        side_effect=[NS(impact="low"), NS(impact="critical")]))
    monkeypatch.setattr(scheduler, "record_impact", AsyncMock())
    monkeypatch.setattr(scheduler, "_react_for_user", AsyncMock())
    await scheduler.impact_scan(deps, None, [minor, major], {})
    assert scheduler.run_impact_check.await_count == 2
    assert scheduler.record_impact.await_count == 2
    assert scheduler._react_for_user.await_count == 2
    assert all(c.args[5] == [major] for c in scheduler._react_for_user.await_args_list)


def test_schedule_uses_moscow_boundary_and_weekends():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Moscow")
    trigger = scheduler.build_scheduler(NS(settings=NS(tz="Europe/Moscow")), None).get_job("poll_news").trigger
    for day, hour, minute in [(23, 10, 2), (23, 22, 5), (26, 10, 5)]:
        now = datetime(2026, 12, day, hour, 1, tzinfo=tz)
        assert trigger.get_next_fire_time(None, now) == now.replace(minute=minute)
