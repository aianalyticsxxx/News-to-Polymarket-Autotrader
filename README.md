# News-to-Polymarket Auto-Trader

Automated trading system that ingests breaking news and trades on Polymarket prediction markets using AI-powered decision making.

## Overview

```
News APIs → NewsIngestor → MarketMatcher → DecisionEngine → TradeExecutor
                ↓               ↓              ↓               ↓
            PostgreSQL      Polymarket      OpenAI          Polymarket
            (storage)       (search)        (GPT-4o)        (orders)
```

## Features

- **News Ingestion**: Polls NewsAPI.org for breaking news on configurable topics
- **Market Matching**: Finds relevant Polymarket prediction markets using keyword search
- **AI Decisions**: Uses GPT-4o to analyze news and make YES/NO/SKIP trading decisions
- **Risk Management**: Enforces daily loss limits, trade counts, position caps, and confidence thresholds
- **Paper Trading**: Simulate trades without real money to test the system
- **CLI Control**: Start/stop, view status, change modes via command line

## Quick Start

### 1. Prerequisites

- Python 3.9+
- PostgreSQL database (local or Supabase)
- API keys (see [API Keys Setup](#api-keys-setup) below)

### 2. Installation

```bash
# Clone and enter directory
cd news-to-polymarket-autotrader

# Create virtual environment
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -e .
```

### 3. Configuration

```bash
# Copy example config
cp .env.example .env

# Edit .env with your API keys
# Required:
#   - DATABASE_URL
#   - NEWSAPI_KEY
#   - OPENAI_API_KEY
```

### 4. Database Setup

```bash
# Run the schema SQL against your PostgreSQL database
psql $DATABASE_URL < scripts/init_db.sql
```

### 5. Validate Setup

```bash
polytrader validate
```

### 6. Run

```bash
# Single test cycle
polytrader cycle

# Continuous loop (every 60 seconds)
polytrader run --interval 60

# Check status
polytrader status
```

## CLI Commands

| Command                                | Description                           |
| -------------------------------------- | ------------------------------------- |
| `polytrader run`                       | Run the auto-trader loop continuously |
| `polytrader cycle`                     | Run a single processing cycle         |
| `polytrader status`                    | Show recent trades and decisions      |
| `polytrader set-mode OFF\|PAPER\|LIVE` | Change trading mode                   |
| `polytrader validate`                  | Validate configuration                |

## Trading Modes

- **OFF**: No trading, just monitor
- **PAPER**: Simulate trades (default) - recommended for testing
- **LIVE**: Real trades on Polymarket (requires wallet setup)

## Risk Parameters

Configurable in the database `settings` table:

| Setting                       | Default | Description                                     |
| ----------------------------- | ------- | ----------------------------------------------- |
| `max_daily_loss_usd`          | 100     | Stop trading if daily losses exceed this        |
| `max_trades_per_day`          | 20      | Maximum trades per day                          |
| `max_position_per_market_usd` | 50      | Max exposure per market                         |
| `min_market_liquidity_usd`    | 1000    | Only trade markets with enough liquidity        |
| `max_resolution_days`         | 30      | Only trade markets resolving within this window |
| `min_ai_confidence`           | 0.7     | Minimum AI confidence to execute trade          |
| `default_trade_size_usd`      | 10      | Base trade size                                 |

## Project Structure

```
src/
├── main.py              # CLI entry point
├── config.py            # Environment configuration
├── db/                  # Database layer
│   ├── database.py      # Connection and queries
│   └── models.py        # Pydantic models
├── news/                # News ingestion
│   ├── base.py          # Provider interface
│   ├── newsapi.py       # NewsAPI implementation
│   └── ingestor.py      # Ingestion orchestrator
├── polymarket/          # Polymarket integration
│   ├── client.py        # API client
│   ├── matcher.py       # Market matching
│   └── types.py         # Data types
├── decision/            # AI decision engine
│   ├── engine.py        # GPT-4o integration
│   └── prompts.py       # Prompt templates
├── trading/             # Trade execution
│   ├── executor.py      # Order execution
│   └── risk.py          # Risk management
└── orchestrator/        # Main loop
    └── loop.py          # Orchestration logic
```

## API Keys Setup

### NewsAPI (Required)

1. Go to [https://newsapi.org/register](https://newsapi.org/register)
2. Sign up for a free account (no credit card required)
3. Copy your API key from the dashboard
4. Add to `.env`: `NEWSAPI_KEY=your_key_here`

**Free tier limits**: 100 requests/day, articles up to 1 month old

### OpenAI (Required)

1. Go to [https://platform.openai.com/signup](https://platform.openai.com/signup)
2. Create an account and add billing info
3. Go to [API Keys](https://platform.openai.com/api-keys)
4. Click "Create new secret key"
5. Add to `.env`: `OPENAI_API_KEY=sk-...`

**Cost**: ~$0.01-0.03 per decision (GPT-4o)

### PostgreSQL Database

**Option A: Docker (Recommended for local dev)**

```bash
docker run -d \
  --name polymarket-db \
  -e POSTGRES_USER=polytrader \
  -e POSTGRES_PASSWORD=polytrader123 \
  -e POSTGRES_DB=polymarket_trader \
  -p 5432:5432 \
  postgres:16-alpine
```

Then use: `DATABASE_URL=postgresql://polytrader:polytrader123@localhost:5432/polymarket_trader`

**Option B: Supabase (Free hosted)**

1. Go to [https://supabase.com](https://supabase.com)
2. Create a new project
3. Go to Settings → Database → Connection string
4. Copy the URI and add to `.env`

### Polymarket (For Live Trading Only)

1. **Get a Polygon wallet**:
   - Use MetaMask, Rainbow, or any EVM wallet
   - Switch to Polygon network

2. **Fund with USDC**:
   - Bridge from Ethereum, or
   - Buy directly on Polygon via exchange

3. **Export private key**:
   - In MetaMask: Account → Export Private Key
   - Add to `.env`: `POLYMARKET_PRIVATE_KEY=0x...`

⚠️ **Security**: Never share your private key. Use a dedicated trading wallet with limited funds.

## Live Trading Setup (Polymarket)

To enable live trading:

1. **Create a Polygon wallet** (Polymarket runs on Polygon/MATIC)
2. **Fund with USDC** on Polygon network
3. **Export private key** and set `POLYMARKET_PRIVATE_KEY` in `.env`
4. **Set mode**: `polytrader set-mode LIVE`

⚠️ **Warning**: Live trading involves real money. Start with paper trading and small amounts.

## Extending

### Add a New News Provider

1. Create `src/news/my_provider.py` implementing `NewsProvider`
2. Add to providers list in `src/main.py`

### Customize AI Prompts

Edit `src/decision/prompts.py` to adjust the AI's decision criteria.

### Add More Risk Checks

Extend `RiskManager` in `src/trading/risk.py`.

## License

MIT
