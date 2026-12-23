from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
import re


@dataclass
class NewsItem:
    source: str
    url: str
    headline: str
    body: str | None
    published_at: datetime
    tickers: list[str] = field(default_factory=list)
    market_topic: str | None = None
    observed_only: bool = False

    def evidence(self) -> str:
        """Bounded, plain text from the same feed item, never a fetched arbitrary link."""
        body = " ".join(unescape(re.sub(r"<[^>]*>", " ", self.body or "")).split())
        text = self.headline[:260]
        if body and body != self.headline:
            text += " — " + body[:330]
        return f"[{self.source}] {text}"
