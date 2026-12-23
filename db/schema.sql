-- db/schema.sql — Roaring Kittens, Phase 0-1
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS news_events (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    published_at TIMESTAMPTZ NOT NULL,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tickers     TEXT[] NOT NULL DEFAULT '{}',
    source      VARCHAR(50) NOT NULL,
    headline    TEXT NOT NULL,
    body        TEXT,
    url         TEXT UNIQUE NOT NULL,
    embedding   VECTOR(1536)
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_events (published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_tickers ON news_events USING gin (tickers);
ALTER TABLE news_events ADD COLUMN IF NOT EXISTS market_topic TEXT;
ALTER TABLE news_events ADD COLUMN IF NOT EXISTS is_repeat BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE news_events ADD COLUMN IF NOT EXISTS utc_verified BOOLEAN NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS idx_news_fetched ON news_events (fetched_at DESC);

CREATE TABLE IF NOT EXISTS news_polls (
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL,
    ok BOOLEAN NOT NULL,
    newest TIMESTAMPTZ,
    rotated BOOLEAN NOT NULL,
    fetched INTEGER NOT NULL,
    relevant INTEGER NOT NULL,
    inserted INTEGER NOT NULL,
    repeats INTEGER NOT NULL,
    stale INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_polls_time ON news_polls (checked_at DESC);
CREATE TABLE IF NOT EXISTS news_impacts (
    event_id UUID NOT NULL REFERENCES news_events(id),
    ticker TEXT NOT NULL,
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    impact TEXT NOT NULL,
    direction TEXT NOT NULL,
    PRIMARY KEY (event_id, ticker)
);

-- One immutable choice of instrument per fresh story, independent of AI or users.
CREATE TABLE IF NOT EXISTS news_reactions (
    event_id UUID NOT NULL REFERENCES news_events(id),
    ticker TEXT NOT NULL,
    figi TEXT NOT NULL,
    next_due TIMESTAMPTZ,
    revision INTEGER NOT NULL DEFAULT 0,
    state JSONB NOT NULL,
    PRIMARY KEY (event_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_news_reactions_due ON news_reactions (next_due)
    WHERE next_due IS NOT NULL;

CREATE TABLE IF NOT EXISTS calls (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    asked_by      BIGINT NOT NULL,
    ticker        VARCHAR(20) NOT NULL,
    figi          VARCHAR(20) NOT NULL,
    source        VARCHAR(20) NOT NULL,          -- 'ask' | 'spotlight' | 'retro'
    question      TEXT,
    stance        VARCHAR(10) NOT NULL,          -- 'bullish' | 'bearish' | 'neutral'
    confidence    FLOAT NOT NULL,
    summary       TEXT NOT NULL,
    price_at_call NUMERIC,                       -- NULL => не скорится
    news_urls     TEXT[] NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_calls_ticker_created ON calls (ticker, created_at DESC);

CREATE TABLE IF NOT EXISTS call_scores (
    call_id          UUID NOT NULL REFERENCES calls(id),
    horizon_days     INTEGER NOT NULL,           -- 5 | 20 | 60
    stock_return_pct NUMERIC NOT NULL,
    imoex_return_pct NUMERIC NOT NULL,
    verdict          VARCHAR(10) NOT NULL,       -- 'hit' | 'miss'
    scored_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (call_id, horizon_days)
);

ALTER TABLE calls ADD COLUMN IF NOT EXISTS embedding VECTOR(1536);
CREATE INDEX IF NOT EXISTS idx_calls_embedding ON calls
    USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS theses (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker              VARCHAR(20) NOT NULL,
    figi                VARCHAR(20) NOT NULL,
    opened_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at           TIMESTAMPTZ,
    status              VARCHAR(20) NOT NULL DEFAULT 'active',  -- active|closed|invalidated
    thesis              TEXT NOT NULL,
    invalidation        TEXT NOT NULL,
    source              VARCHAR(20) NOT NULL,                   -- 'council' | 'auto'
    backed_by_position  BOOLEAN NOT NULL DEFAULT false,         -- тезис подкреплён реальной позицией
    confidence          FLOAT,
    entry_price         NUMERIC,
    realized_return_pct NUMERIC,
    close_reason        TEXT
);
CREATE INDEX IF NOT EXISTS idx_theses_status ON theses (status, ticker);
ALTER TABLE theses ADD COLUMN IF NOT EXISTS last_weakened_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS insights (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    summary       TEXT NOT NULL,
    scope         VARCHAR(50) NOT NULL,     -- ticker|sector|pattern|general
    scope_value   VARCHAR(50),
    confidence    FLOAT NOT NULL,
    embedding     VECTOR(1536),
    times_applied INTEGER NOT NULL DEFAULT 0,
    archived_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_insights_embedding ON insights
    USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS council_runs (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ticker     VARCHAR(20) NOT NULL,
    asked_by   BIGINT NOT NULL,
    transcript JSONB NOT NULL,
    call_id    UUID REFERENCES calls(id)
);

CREATE TABLE IF NOT EXISTS watchlists (
    owner_id BIGINT NOT NULL,
    ticker   VARCHAR(20) NOT NULL,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, ticker)
);

CREATE TABLE IF NOT EXISTS alert_buffer (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    chat_id    BIGINT NOT NULL,
    payload    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    telegram_id        BIGINT PRIMARY KEY,
    username           VARCHAR(64),
    role               VARCHAR(20) NOT NULL DEFAULT 'user',    -- 'admin' | 'user'
    status             VARCHAR(20) NOT NULL DEFAULT 'active',  -- 'active' | 'revoked'
    tinkoff_token_enc  BYTEA,                                  -- NULL: admin=env-токен, user=без портфеля
    monthly_budget_usd NUMERIC(8,2) NOT NULL DEFAULT 20,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invites (
    code        VARCHAR(24) PRIMARY KEY,  -- INV- + 16 hex (2^64: брутфорс невозможен)
    created_by  BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    redeemed_by BIGINT
);

ALTER TABLE theses ADD COLUMN IF NOT EXISTS owner_id BIGINT;

CREATE TABLE IF NOT EXISTS deals (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    deal_no      BIGSERIAL,                              -- человекочитаемый «№12»
    user_id      BIGINT NOT NULL,
    ticker       VARCHAR(20) NOT NULL,
    figi         VARCHAR(20) NOT NULL,
    status       VARCHAR(20) NOT NULL DEFAULT 'proposed',-- proposed|accepted|active|closed|declined|expired
    source       VARCHAR(20) NOT NULL,                   -- 'council' | 'converted'
    council_run_id UUID,
    proposed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    entry_suggested NUMERIC,
    qty_suggested   NUMERIC,
    entry_actual    NUMERIC,
    qty_actual      NUMERIC,
    opened_at    TIMESTAMPTZ,
    target_price NUMERIC NOT NULL,
    exit_price   NUMERIC NOT NULL,
    exit_note    TEXT NOT NULL,                          -- «Продаём если …» (новостная часть)
    signal_muted_until TIMESTAMPTZ,
    closed_at    TIMESTAMPTZ,
    close_reason TEXT,
    exit_actual  NUMERIC,
    result_pct   NUMERIC
);
CREATE INDEX IF NOT EXISTS idx_deals_user_status ON deals (user_id, status);

CREATE TABLE IF NOT EXISTS bot_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS usage_log (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp     TIMESTAMPTZ NOT NULL DEFAULT now(),
    operation     VARCHAR(50) NOT NULL,
    model         VARCHAR(50) NOT NULL,
    input_tokens  INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd      NUMERIC(10,6) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_log (timestamp DESC);
ALTER TABLE usage_log ADD COLUMN IF NOT EXISTS user_id BIGINT;

-- Only new scanner decisions. One row per committee, independent of recipients.
CREATE TABLE IF NOT EXISTS paper_signals (
    run_id UUID PRIMARY KEY REFERENCES council_runs(id),
    strategy TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ticker TEXT NOT NULL,
    figi TEXT NOT NULL,
    lot INTEGER NOT NULL,
    stop NUMERIC NOT NULL,
    target NUMERIC NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_days (
    strategy TEXT NOT NULL,
    day DATE NOT NULL,
    book JSONB NOT NULL,
    inputs JSONB NOT NULL,
    PRIMARY KEY (strategy, day)
);
INSERT INTO bot_state (key, value)
VALUES ('paper_start_scanner-v1', to_char(now() AT TIME ZONE 'Europe/Moscow', 'YYYY-MM-DD'))
ON CONFLICT (key) DO NOTHING;
