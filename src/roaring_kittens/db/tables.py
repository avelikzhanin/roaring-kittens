from pgvector.sqlalchemy import Vector
from sqlalchemy import (TIMESTAMP, BigInteger, Boolean, Column, Date, Float, ForeignKey,
                        Integer, LargeBinary, MetaData, Numeric, String, Table, Text,
                        text)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

metadata = MetaData()

paper_signals = Table(
    "paper_signals", metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey("council_runs.id"), primary_key=True),
    Column("strategy", Text, nullable=False),
    Column("recorded_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("ticker", Text, nullable=False),
    Column("figi", Text, nullable=False),
    Column("lot", Integer, nullable=False),
    Column("stop", Numeric, nullable=False),
    Column("target", Numeric, nullable=False),
)

paper_days = Table(
    "paper_days", metadata,
    Column("strategy", Text, primary_key=True),
    Column("day", Date, primary_key=True),
    Column("book", JSONB, nullable=False),
    Column("inputs", JSONB, nullable=False),
)

calls = Table(
    "calls", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("asked_by", BigInteger, nullable=False),
    Column("ticker", String(20), nullable=False),
    Column("figi", String(20), nullable=False),
    Column("source", String(20), nullable=False),
    Column("question", Text),
    Column("stance", String(10), nullable=False),
    Column("confidence", Float, nullable=False),
    Column("summary", Text, nullable=False),
    Column("price_at_call", Numeric),
    Column("news_urls", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("embedding", Vector(1536)),
)

theses = Table(
    "theses", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("ticker", String(20), nullable=False),
    Column("figi", String(20), nullable=False),
    Column("opened_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("closed_at", TIMESTAMP(timezone=True)),
    Column("status", String(20), nullable=False, server_default=text("'active'")),
    Column("thesis", Text, nullable=False),
    Column("invalidation", Text, nullable=False),
    Column("source", String(20), nullable=False),
    Column("backed_by_position", Boolean, nullable=False, server_default=text("false")),
    Column("confidence", Float),
    Column("entry_price", Numeric),
    Column("realized_return_pct", Numeric),
    Column("close_reason", Text),
    Column("last_weakened_at", TIMESTAMP(timezone=True)),
    Column("owner_id", BigInteger),  # последней: ALTER TABLE добавляет в конец
)

insights = Table(
    "insights", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("summary", Text, nullable=False),
    Column("scope", String(50), nullable=False),
    Column("scope_value", String(50)),
    Column("confidence", Float, nullable=False),
    Column("embedding", Vector(1536)),
    Column("times_applied", Integer, nullable=False, server_default=text("0")),
    Column("archived_at", TIMESTAMP(timezone=True)),
)

call_scores = Table(
    "call_scores", metadata,
    Column("call_id", UUID(as_uuid=True), ForeignKey("calls.id"), primary_key=True),
    Column("horizon_days", Integer, primary_key=True),
    Column("stock_return_pct", Numeric, nullable=False),
    Column("imoex_return_pct", Numeric, nullable=False),
    Column("verdict", String(10), nullable=False),
    Column("scored_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
)

news_events = Table(
    "news_events", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("published_at", TIMESTAMP(timezone=True), nullable=False),
    Column("fetched_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("tickers", ARRAY(Text), nullable=False, server_default=text("'{}'")),
    Column("source", String(50), nullable=False),
    Column("headline", Text, nullable=False),
    Column("body", Text),
    Column("url", Text, nullable=False, unique=True),
    Column("market_topic", Text),
    Column("is_repeat", Boolean, nullable=False, server_default=text("false")),
    Column("utc_verified", Boolean, nullable=False, server_default=text("false")),
)

news_polls = Table(
    "news_polls", metadata,
    Column("checked_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("source", Text, nullable=False),
    Column("ok", Boolean, nullable=False),
    Column("newest", TIMESTAMP(timezone=True)),
    Column("rotated", Boolean, nullable=False),
    *(Column(name, Integer, nullable=False) for name in
      ("fetched", "relevant", "inserted", "repeats", "stale")),
)

news_reactions = Table(
    "news_reactions", metadata,
    Column("event_id", UUID(as_uuid=True), ForeignKey("news_events.id"), primary_key=True),
    Column("ticker", Text, primary_key=True),
    Column("figi", Text, nullable=False),
    Column("next_due", TIMESTAMP(timezone=True)),
    Column("revision", Integer, nullable=False, server_default=text("0")),
    Column("state", JSONB, nullable=False),
)

news_impacts = Table(
    "news_impacts", metadata,
    Column("event_id", UUID(as_uuid=True), ForeignKey("news_events.id"), primary_key=True),
    Column("ticker", Text, primary_key=True),
    Column("assessed_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("impact", Text, nullable=False),
    Column("direction", Text, nullable=False),
)

council_runs = Table(
    "council_runs", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("ticker", String(20), nullable=False),
    Column("asked_by", BigInteger, nullable=False),
    Column("transcript", JSONB, nullable=False),
    Column("call_id", UUID(as_uuid=True), ForeignKey("calls.id")),
)

watchlists = Table(
    "watchlists", metadata,
    Column("owner_id", BigInteger, primary_key=True),
    Column("ticker", String(20), primary_key=True),
    Column("added_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
)

alert_buffer = Table(
    "alert_buffer", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("chat_id", BigInteger, nullable=False),
    Column("payload", Text, nullable=False),
)

users = Table(
    "users", metadata,
    Column("telegram_id", BigInteger, primary_key=True),
    Column("username", String(64)),
    Column("role", String(20), nullable=False, server_default=text("'user'")),
    Column("status", String(20), nullable=False, server_default=text("'active'")),
    Column("tinkoff_token_enc", LargeBinary),
    Column("monthly_budget_usd", Numeric(8, 2), nullable=False, server_default=text("20")),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
)

invites = Table(
    "invites", metadata,
    Column("code", String(24), primary_key=True),
    Column("created_by", BigInteger, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("expires_at", TIMESTAMP(timezone=True), nullable=False),
    Column("redeemed_by", BigInteger),
)

deals = Table(
    "deals", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("deal_no", BigInteger, server_default=text("nextval('deals_deal_no_seq')")),
    Column("user_id", BigInteger, nullable=False),
    Column("ticker", String(20), nullable=False),
    Column("figi", String(20), nullable=False),
    Column("status", String(20), nullable=False, server_default=text("'proposed'")),
    Column("source", String(20), nullable=False),
    Column("council_run_id", UUID(as_uuid=True)),
    Column("proposed_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("entry_suggested", Numeric),
    Column("qty_suggested", Numeric),
    Column("entry_actual", Numeric),
    Column("qty_actual", Numeric),
    Column("opened_at", TIMESTAMP(timezone=True)),
    Column("target_price", Numeric, nullable=False),
    Column("exit_price", Numeric, nullable=False),
    Column("exit_note", Text, nullable=False),
    Column("signal_muted_until", TIMESTAMP(timezone=True)),
    Column("closed_at", TIMESTAMP(timezone=True)),
    Column("close_reason", Text),
    Column("exit_actual", Numeric),
    Column("result_pct", Numeric),
)

bot_state = Table(
    "bot_state", metadata,
    Column("key", Text, primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
)

usage_log = Table(
    "usage_log", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("timestamp", TIMESTAMP(timezone=True), nullable=False, server_default=text("now()")),
    Column("operation", String(50), nullable=False),
    Column("model", String(50), nullable=False),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cost_usd", Numeric(10, 6), nullable=False),
    Column("user_id", BigInteger),  # последней: ALTER TABLE добавляет в конец
)
