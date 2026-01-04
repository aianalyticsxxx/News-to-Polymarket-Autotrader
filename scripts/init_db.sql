-- News-to-Polymarket Auto-Trader Database Schema
-- Run this against your PostgreSQL database to set up tables

-- News items from various sources
CREATE TABLE IF NOT EXISTS news_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id VARCHAR(255) NOT NULL,
    source VARCHAR(100) NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    url TEXT,
    published_at TIMESTAMP WITH TIME ZONE,
    keywords TEXT[],
    raw_json JSONB,
    processed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    UNIQUE(source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_news_items_processed ON news_items(processed_at);
CREATE INDEX IF NOT EXISTS idx_news_items_published ON news_items(published_at DESC);

-- Cached Polymarket markets
CREATE TABLE IF NOT EXISTS markets (
    id VARCHAR(255) PRIMARY KEY,
    question TEXT NOT NULL,
    category VARCHAR(100),
    tags TEXT[],
    close_time TIMESTAMP WITH TIME ZONE,
    liquidity DECIMAL(20, 2),
    volume DECIMAL(20, 2),
    prices_json JSONB,
    outcome_count INTEGER DEFAULT 2,
    is_active BOOLEAN DEFAULT TRUE,
    last_fetched_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_markets_active ON markets(is_active, close_time);

-- Candidate matches between news and markets
CREATE TABLE IF NOT EXISTS news_market_candidates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    news_id UUID REFERENCES news_items(id) ON DELETE CASCADE,
    market_id VARCHAR(255) REFERENCES markets(id) ON DELETE CASCADE,
    relevance_score DECIMAL(5, 4),
    keyword_overlap TEXT[],
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    UNIQUE(news_id, market_id)
);

CREATE INDEX IF NOT EXISTS idx_candidates_news ON news_market_candidates(news_id);
CREATE INDEX IF NOT EXISTS idx_candidates_score ON news_market_candidates(relevance_score DESC);

-- AI decisions for each news-market pair
CREATE TABLE IF NOT EXISTS ai_decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    news_id UUID REFERENCES news_items(id) ON DELETE CASCADE,
    market_id VARCHAR(255) REFERENCES markets(id) ON DELETE CASCADE,
    action VARCHAR(10) NOT NULL CHECK (action IN ('YES', 'NO', 'SKIP')),
    confidence DECIMAL(3, 2) CHECK (confidence >= 0 AND confidence <= 1),
    rationale TEXT,
    raw_response JSONB,
    model_used VARCHAR(100),
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_decisions_news ON ai_decisions(news_id);
CREATE INDEX IF NOT EXISTS idx_decisions_action ON ai_decisions(action, created_at DESC);

-- Executed trades
CREATE TABLE IF NOT EXISTS trades (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    decision_id UUID REFERENCES ai_decisions(id),
    market_id VARCHAR(255) REFERENCES markets(id),
    side VARCHAR(10) NOT NULL CHECK (side IN ('YES', 'NO')),
    size DECIMAL(20, 8) NOT NULL,
    price DECIMAL(10, 6),
    order_id VARCHAR(255),
    tx_hash VARCHAR(255),
    status VARCHAR(20) DEFAULT 'pending' CHECK (status IN ('pending', 'filled', 'partial', 'cancelled', 'failed')),
    mode VARCHAR(10) NOT NULL CHECK (mode IN ('LIVE', 'PAPER')),
    error_message TEXT,
    pnl DECIMAL(20, 8),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_trades_market ON trades(market_id);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(created_at DESC);

-- System settings (key-value store)
CREATE TABLE IF NOT EXISTS settings (
    key VARCHAR(100) PRIMARY KEY,
    value_json JSONB NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Insert default settings (only if they don't exist)
INSERT INTO settings (key, value_json) VALUES
    ('trading_mode', '"PAPER"'),
    ('max_daily_loss_usd', '100'),
    ('max_trades_per_day', '20'),
    ('max_position_per_market_usd', '50'),
    ('min_market_liquidity_usd', '1000'),
    ('max_resolution_days', '30'),
    ('min_ai_confidence', '0.7'),
    ('news_poll_interval_seconds', '60'),
    ('default_trade_size_usd', '10'),
    ('news_search_queries', '["bitcoin", "ethereum", "crypto regulation", "SEC crypto", "federal reserve", "trump", "biden", "2024 election"]')
ON CONFLICT (key) DO NOTHING;
