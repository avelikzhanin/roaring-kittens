"""Official completed sessions. Limit each query to 31 calendar days (one ISS page)."""
from datetime import date
from decimal import Decimal

from roaring_kittens.broker.models import Candle

HISTORY = "https://iss.moex.com/iss/history/engines/stock/markets"


async def history(client, path: str, first: date, last: date) -> dict[date, dict]:
    if not 0 <= (last - first).days <= 30:
        raise ValueError("Invalid history window")
    response = await client.get(f"{HISTORY}/{path}.json", params={
        "from": first.isoformat(), "till": last.isoformat(), "iss.meta": "off"})
    response.raise_for_status()
    payload = response.json()
    data = payload["history"]
    cursor = payload.get("history.cursor", {})
    if cursor.get("data"):
        info = dict(zip(cursor["columns"], cursor["data"][0]))
        if info["TOTAL"] > len(data["data"]):
            raise ValueError(f"Incomplete history for {path}")
    rows = {}
    for values in data["data"]:
        row = dict(zip(data["columns"], values, strict=True))
        day = date.fromisoformat(row["TRADEDATE"])
        if not first <= day <= last or day in rows or row["SECID"] != path.split("/")[-1]:
            raise ValueError(f"Unexpected ISS data for {path}")
        rows[day] = row
    return rows


async def index_sessions(client, first: date, last: date) -> dict[date, Decimal]:
    # IMOEX is a calendar cross-check only. Never substitute price returns for MCFTR.
    dates = await history(client, "index/securities/IMOEX", first, last)
    total = await history(client, "index/securities/MCFTR", first, last)
    if set(dates) != set(total):
        raise ValueError("IMOEX and MCFTR session dates differ")
    return {d: Decimal(str(total[d]["CLOSE"])) for d in sorted(total)}


async def stock_bar(client, ticker: str, day: date) -> Candle:
    rows = await history(client, f"shares/boards/TQBR/securities/{ticker}", day, day)
    row = rows[day]
    return Candle(day=day, open=Decimal(str(row["OPEN"])), close=Decimal(str(row["CLOSE"])),
                  high=Decimal(str(row["HIGH"])), low=Decimal(str(row["LOW"])),
                  volume=int(row["VOLUME"]))
