import asyncio
import re
from calendar import timegm
from collections import OrderedDict
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx
import structlog

from roaring_kittens.news.models import NewsItem

log = structlog.get_logger()


DETAIL = re.compile(r"приостанов|возобнов|прекращен.*торг|делистинг|дроблен|стандартного лота", re.I)
_details: OrderedDict[tuple, str] = OrderedDict()


async def _detail(client, number: int, modified: str) -> str:
    key = number, modified
    if key not in _details:
        response = await client.get(f"https://iss.moex.com/iss/sitenews/{number}.json?iss.meta=off",
                                    timeout=6)
        response.raise_for_status()
        block = response.json()["content"]
        row = dict(zip(block["columns"], block["data"][0], strict=True))
        if int(row["id"]) != number:
            raise ValueError("Unexpected exchange article")
        _details[key] = " ".join(unescape(re.sub(r"<[^>]*>", " ", row["body"])).split())
        if len(_details) > 128:
            _details.popitem(last=False)
    return _details[key]


async def _exchange(client, payload: dict) -> list[NewsItem]:
    block = payload["sitenews"]
    items = []
    pending = []
    for row in block["data"]:
        data = dict(zip(block["columns"], row, strict=True))
        # ISS site news uses Moscow wall time, unlike feedparser's UTC struct_time.
        local = datetime.strptime(data["published_at"], "%Y-%m-%d %H:%M:%S")
        items.append(NewsItem(
            source="moex", url=f"https://www.moex.com/n{int(data['id'])}",
            headline=unescape(data["title"]), body=None,
            published_at=local.replace(tzinfo=ZoneInfo("Europe/Moscow")).astimezone(timezone.utc),
        ))
        if DETAIL.search(data["title"]):
            pending.append((items[-1], int(data["id"]), data.get("modified_at", "")))
    gate = asyncio.Semaphore(3)

    async def fill(item, number, modified):
        async with gate:
            try:
                item.body = await _detail(client, number, modified)
            except Exception:
                # Retry on the next poll. No unqualified suspension alert.
                log.warning("moex_detail_failed", article=number)
                items.remove(item)

    await asyncio.gather(*(fill(*entry) for entry in pending))
    return items


async def fetch_feed(url: str, source: str,
                     transport: httpx.BaseTransport | None = None) -> list[NewsItem]:
    try:
        async with httpx.AsyncClient(transport=transport, timeout=15,
                                     follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            if source == "moex":
                return await _exchange(client, resp.json())
    except Exception as exc:
        log.warning("rss_fetch_failed", source=source, error=str(exc))
        return []
    feed = feedparser.parse(resp.content)
    items = []
    for e in feed.entries:
        if not getattr(e, "link", None) or not getattr(e, "title", None):
            continue
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        # Missing dates must not turn old items into breaking news.
        if not stamp or urlsplit(e.link).scheme not in {"https", "http"}:
            log.warning("rss_invalid_entry", source=source)
            continue
        published = datetime.fromtimestamp(timegm(stamp), tz=timezone.utc)
        items.append(NewsItem(
            source=source, url=e.link, headline=unescape(e.title).strip(),
            body=getattr(e, "summary", None), published_at=published,
        ))
    return items
