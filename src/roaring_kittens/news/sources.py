"""Pluggable список RSS-источников. Добавить источник = добавить строку."""

SOURCES: list[tuple[str, str]] = [  # (source_id, url)
    ("rbc", "https://rssexport.rbc.ru/rbcnews/news/30/full.rss"),
    ("interfax", "https://www.interfax.ru/rss.asp"),
    ("cbr", "https://www.cbr.ru/rss/RssPress"),
    ("moex", "https://iss.moex.com/iss/sitenews.json?iss.meta=off&limit=50"),
    ("smartlab", "https://smart-lab.ru/rss/"),
]

# Crowd-источники: мнения толпы. Их читает ТОЛЬКО сентимент-аналитик комитета;
# в дайджест, алерты и проверку сделок/тезисов они не попадают.
CROWD_SOURCES: frozenset[str] = frozenset({"smartlab"})

LABELS = {"rbc": "РБК", "interfax": "Интерфакс", "cbr": "Банк России",
          "moex": "Мосбиржа", "smartlab": "Смартлаб"}
