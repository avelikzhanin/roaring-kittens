"""Classify market context separately from facts attributable to an issuer."""
import re
from datetime import datetime, timedelta
from html import unescape

from roaring_kittens.news.filters import is_noise
from roaring_kittens.news.matching import match_tickers
from roaring_kittens.news.models import NewsItem
from roaring_kittens.news.sources import CROWD_SOURCES

FRESH = timedelta(hours=1)
WINDOW = timedelta(hours=12)
MAX_AGE = timedelta(days=7)
MARKET = [
    ("Ставка", r"ключев\w* ставк|ставк\w* (?:цб|банка россии|фрс)|решени\w* фрс"),
    ("Санкции", r"санкци\w*|эмбарго|sdn[- ]|вторичн\w* пошлин|потол\w+ цен на нефт"),
    ("Нефть и газ", r"\bопек|\bbrent\b|\bwti\b|цен\w* (?:на )?(?:нефт|газ\b)|"
                     r"экспорт\w* (?:российск\w* )?(?:нефт|газ)|ормузск\w+ пролив|"
                     r"нефтян\w+ (?:танкер|терминал)|(?:удар|атак|подрыв|взрыв)\w*.{0,55}(?:нпз|танкер|нефтепровод)"),
    ("Валюта", r"валютн\w* (?:контрол|интервенц|ограничен)|продаж\w* валютн\w* выручк|"
               r"курс\w* рубл|покупк\w* валют\w* минфин"),
    ("Экономика", r"инфляци\w* (?:в (?:рф|россии)|в росс)|инфляци\w* росстат|"
                  r"налог\w* на (?:прибыл|сверхприбыл)|бюджетн\w* правил|ставк\w* ндпи"),
    ("Внешний фон", r"перемири\w*|прекращени\w* огня|мирн\w* переговор|"
                    r"(?:трамп|илон маск|сша|кита[йя]).{0,70}(?:пошлин|тариф|росси|украин|ограничен|иран|нефт)"),
    ("Торги", r"приостанов\w* торг|возобнов\w* торг|останов\w* торг|дискретн\w* аукцион"),
]
TOPICS = [(label, re.compile(pattern, re.I)) for label, pattern in MARKET]
VENUE = re.compile(r"(?:\bна (?:мосбирж\w*|московской бирже)|индекс\w* (?:мосбирж\w*|"
                   r"московской биржи)|по данным (?:мосбирж\w*|московской биржи))", re.I)
ISSUER = re.compile(r"дивиденд|прибыл|отч[её]тност|акци[ияй] (?:самой )?мосбирж|"
                    r"выручк|наблюдательн\w* совет|финансов\w* результат", re.I)


def classify(item: NewsItem, aliases: dict, now: datetime) -> bool:
    if is_noise(item, now) or not now - MAX_AGE <= item.published_at <= now:
        return False
    # Code and links in RSS descriptions must not create spurious securities.
    body = unescape(re.sub(r"<[^>]*>", " ", item.body or ""))
    if item.source == "cbr" and re.search(r"мониторинг\w* максимальных процентных", item.headline, re.I):
        body = ""  # Список банков в сноске регулятора не является событием для каждого из них.
    if item.source == "moex" and re.search(r"фьючерс|опцион|срочн\w+ рын", item.headline, re.I):
        return False
    if item.source == "moex" and "облигаци" in body.lower() and not re.search(
            r"\bакци[яйиюе]", body, re.I):
        return False
    text = " ".join((item.headline + " " + body).split())
    item.tickers = match_tickers(text, aliases)
    if "MOEX" in item.tickers and not ISSUER.search(item.headline):
        # The exchange as a trading venue does not imply news on its own stock.
        if VENUE.search(text) or item.source == "moex" or re.search(
                r"торг|индекс|курс юан|рынок акци", item.headline, re.I):
            item.tickers.remove("MOEX")
    if item.source not in CROWD_SOURCES:
        headline = " ".join(item.headline.split())
        item.market_topic = next((name for name, rx in TOPICS if rx.search(headline)), None)
        if item.source == "moex" and item.market_topic == "Торги" and not item.tickers:
            if not re.search(r"на (?:всех рынках|фондовом рынке|мосбирже)", headline, re.I):
                item.market_topic = None
    return bool(item.tickers or item.market_topic)


def story_key(item: NewsItem) -> tuple:
    """Conservative matching. Retain figures, polarity, negation, and event stage."""
    text = unescape(item.headline).casefold().replace("ё", "е").replace("−", "-")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"\bруб(?:ль|ля|лей)?\b|₽", "руб", text)
    words = re.findall(r"[+-]?\d+(?:\.\d+)?%?|[^\W\d_]+", text)
    # Identical titles may be unrelated when short or formulaic.
    if len(words) < 4 or item.source == "moex":
        return ("url", item.url)
    # A crowd opinion cannot suppress a factual report.
    return (item.source in CROWD_SOURCES, tuple(sorted(item.tickers)), tuple(words))
