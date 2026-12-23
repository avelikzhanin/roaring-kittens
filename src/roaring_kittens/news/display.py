from html import escape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from roaring_kittens.news.sources import LABELS

MSK = ZoneInfo("Europe/Moscow")


def article_link(item) -> str:
    title = escape(item.headline[:200], quote=False)
    if len(item.url) < 420 and urlsplit(item.url).scheme in {"http", "https"}:
        title = f'<a href="{escape(item.url)}">{title}</a>'
    source = escape(LABELS.get(item.source, item.source))
    label = "в базе с " if getattr(item, "observed_only", False) else ""
    return f"{title} · {source} {label}{item.published_at.astimezone(MSK):%d.%m %H:%M}"
