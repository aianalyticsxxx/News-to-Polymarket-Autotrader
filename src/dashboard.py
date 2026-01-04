"""Simple web dashboard for monitoring the trading bot."""

from __future__ import annotations

import asyncio
import os
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from fastapi import FastAPI, Request, Form, BackgroundTasks
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse

from src.config import Settings, TradingMode, get_settings
from src.db.database import Database

app = FastAPI(title="Polymarket AutoTrader Dashboard")

# Global state for Telegram auth and live feed
_telegram_client = None
_telegram_auth_state = {
    "status": "disconnected",  # disconnected, awaiting_code, awaiting_2fa, connected
    "phone": None,
    "phone_code_hash": None,
    "error": None,
    "channels_count": 0,
}
_live_messages: deque = deque(maxlen=100)  # Store last 100 messages
_live_provider = None
_subscribed_channel_names: list[str] = []  # List of subscribed channel usernames


def get_db() -> Database:
    """Get database instance."""
    settings = get_settings()
    return Database(settings.database_url)


# Dashboard HTML template - use string substitution with $placeholders to avoid CSS brace conflicts
from string import Template

DASHBOARD_HTML = Template("""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="refresh" content="30">
    <title>Polymarket AutoTrader</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: #0a0a0a;
            color: #e5e5e5;
            padding: 20px;
            min-height: 100vh;
        }
        .container { max-width: 1400px; margin: 0 auto; }
        h1 {
            font-size: 24px;
            margin-bottom: 20px;
            display: flex;
            align-items: center;
            gap: 10px;
        }
        .logo { font-size: 28px; }
        .status-badge {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 12px;
            font-size: 12px;
            font-weight: 600;
            text-transform: uppercase;
        }
        .status-live { background: #22c55e; color: #000; }
        .status-paper { background: #f59e0b; color: #000; }
        .status-off { background: #6b7280; color: #fff; }

        .grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
            gap: 20px;
            margin-bottom: 30px;
        }
        .card {
            background: #1a1a1a;
            border: 1px solid #333;
            border-radius: 12px;
            padding: 20px;
        }
        .card h2 {
            font-size: 14px;
            color: #888;
            margin-bottom: 10px;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }
        .stat-value {
            font-size: 32px;
            font-weight: 700;
        }
        .stat-subtitle {
            font-size: 12px;
            color: #666;
            margin-top: 5px;
        }
        .positive { color: #22c55e; }
        .negative { color: #ef4444; }
        .neutral { color: #888; }

        table {
            width: 100%;
            border-collapse: collapse;
        }
        th, td {
            padding: 12px;
            text-align: left;
            border-bottom: 1px solid #333;
        }
        th {
            font-size: 12px;
            color: #888;
            text-transform: uppercase;
            font-weight: 600;
        }
        td { font-size: 14px; }
        tr:hover { background: #222; }

        .trade-yes { color: #22c55e; }
        .trade-no { color: #ef4444; }
        .trade-skip { color: #888; }

        .confidence-bar {
            width: 60px;
            height: 6px;
            background: #333;
            border-radius: 3px;
            overflow: hidden;
        }
        .confidence-fill {
            height: 100%;
            background: linear-gradient(90deg, #f59e0b, #22c55e);
        }

        .news-source {
            display: inline-block;
            padding: 2px 6px;
            background: #333;
            border-radius: 4px;
            font-size: 11px;
            color: #888;
        }

        .timestamp {
            color: #666;
            font-size: 12px;
        }

        .refresh-notice {
            text-align: center;
            padding: 10px;
            color: #666;
            font-size: 12px;
        }

        .section { margin-bottom: 30px; }
        .section h2 {
            font-size: 18px;
            margin-bottom: 15px;
            color: #fff;
        }

        .error-badge {
            background: #ef4444;
            color: #fff;
            padding: 2px 6px;
            border-radius: 4px;
            font-size: 11px;
        }
        .success-badge {
            background: #22c55e;
            color: #000;
            padding: 2px 6px;
            border-radius: 4px;
            font-size: 11px;
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>
            <span class="logo">📊</span>
            Polymarket AutoTrader
            <span class="status-badge status-$mode_class">$mode</span>
        </h1>

        <div class="grid">
            <div class="card">
                <h2>Today's Trades</h2>
                <div class="stat-value">$trades_today</div>
                <div class="stat-subtitle">$trades_today_value</div>
            </div>
            <div class="card">
                <h2>Paper P&L</h2>
                <div class="stat-value $pnl_class">$pnl</div>
                <div class="stat-subtitle">All time simulated</div>
            </div>
            <div class="card">
                <h2>News Processed</h2>
                <div class="stat-value">$news_count</div>
                <div class="stat-subtitle">Last 24 hours</div>
            </div>
            <div class="card">
                <h2>AI Decisions</h2>
                <div class="stat-value">$decisions_count</div>
                <div class="stat-subtitle">$skip_rate skip rate</div>
            </div>
        </div>

        <div class="section">
            <h2>Recent Trades</h2>
            <div class="card">
                <table>
                    <thead>
                        <tr>
                            <th>Time</th>
                            <th>Market</th>
                            <th>Side</th>
                            <th>Size</th>
                            <th>Price</th>
                            <th>Status</th>
                        </tr>
                    </thead>
                    <tbody>
                        $trades_rows
                    </tbody>
                </table>
            </div>
        </div>

        <div class="section">
            <h2>Recent AI Decisions</h2>
            <div class="card">
                <table>
                    <thead>
                        <tr>
                            <th>Time</th>
                            <th>News</th>
                            <th>Market</th>
                            <th>Decision</th>
                            <th>Confidence</th>
                            <th>Rationale</th>
                        </tr>
                    </thead>
                    <tbody>
                        $decisions_rows
                    </tbody>
                </table>
            </div>
        </div>

        <div class="refresh-notice">
            Auto-refreshes every 30 seconds · Last updated: $last_updated
            <br><br>
            <a href="/telegram" style="color: #22c55e;">📡 Telegram Live Monitor</a>
        </div>
    </div>
</body>
</html>
""")


TELEGRAM_HTML = Template("""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Telegram Live Monitor - Polymarket AutoTrader</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: #0a0a0a;
            color: #e5e5e5;
            padding: 20px;
            min-height: 100vh;
        }
        .container { max-width: 1000px; margin: 0 auto; }
        h1 {
            font-size: 24px;
            margin-bottom: 20px;
            display: flex;
            align-items: center;
            gap: 10px;
        }
        .logo { font-size: 28px; }
        .back-link {
            color: #888;
            text-decoration: none;
            font-size: 14px;
            margin-bottom: 20px;
            display: inline-block;
        }
        .back-link:hover { color: #fff; }

        .card {
            background: #1a1a1a;
            border: 1px solid #333;
            border-radius: 12px;
            padding: 20px;
            margin-bottom: 20px;
        }
        .card h2 {
            font-size: 16px;
            margin-bottom: 15px;
            color: #fff;
        }

        .status-badge {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 12px;
            font-size: 12px;
            font-weight: 600;
            text-transform: uppercase;
        }
        .status-connected { background: #22c55e; color: #000; }
        .status-disconnected { background: #6b7280; color: #fff; }
        .status-awaiting { background: #f59e0b; color: #000; }

        .error {
            background: #7f1d1d;
            border: 1px solid #ef4444;
            color: #fca5a5;
            padding: 12px;
            border-radius: 8px;
            margin-bottom: 15px;
            font-size: 14px;
        }

        .form-group {
            margin-bottom: 15px;
        }
        .form-group label {
            display: block;
            margin-bottom: 5px;
            font-size: 14px;
            color: #888;
        }
        .form-group input {
            width: 100%;
            padding: 10px;
            border: 1px solid #333;
            border-radius: 8px;
            background: #0a0a0a;
            color: #fff;
            font-size: 16px;
        }
        .form-group input:focus {
            outline: none;
            border-color: #22c55e;
        }

        .btn {
            padding: 10px 20px;
            border: none;
            border-radius: 8px;
            font-size: 14px;
            font-weight: 600;
            cursor: pointer;
            transition: all 0.2s;
        }
        .btn-primary {
            background: #22c55e;
            color: #000;
        }
        .btn-primary:hover { background: #16a34a; }
        .btn-danger {
            background: #ef4444;
            color: #fff;
        }
        .btn-danger:hover { background: #dc2626; }
        .btn-secondary {
            background: #333;
            color: #fff;
        }
        .btn-secondary:hover { background: #444; }

        .stats {
            display: flex;
            gap: 20px;
            margin-bottom: 15px;
        }
        .stat {
            text-align: center;
        }
        .stat-value {
            font-size: 24px;
            font-weight: 700;
            color: #22c55e;
        }
        .stat-label {
            font-size: 12px;
            color: #888;
        }

        .feed {
            max-height: 500px;
            overflow-y: auto;
        }
        .feed-item {
            padding: 10px;
            border-bottom: 1px solid #222;
            display: flex;
            gap: 10px;
        }
        .feed-item:hover { background: #1f1f1f; }
        .feed-time {
            color: #666;
            font-size: 12px;
            white-space: nowrap;
        }
        .feed-source {
            color: #22c55e;
            font-size: 12px;
            width: 120px;
            flex-shrink: 0;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .feed-title {
            font-size: 14px;
            flex: 1;
        }
        .feed-title a {
            color: #e5e5e5;
            text-decoration: none;
        }
        .feed-title a:hover { color: #22c55e; }

        .instructions {
            background: #1a1a1a;
            border: 1px solid #333;
            border-radius: 8px;
            padding: 15px;
            margin-bottom: 15px;
            font-size: 14px;
            color: #888;
        }
        .instructions ol {
            margin-left: 20px;
        }
        .instructions li {
            margin-bottom: 5px;
        }
        .instructions code {
            background: #333;
            padding: 2px 6px;
            border-radius: 4px;
            font-family: monospace;
        }

        .channels-section {
            margin-top: 10px;
        }
        .channels-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            cursor: pointer;
            padding: 10px 0;
            border-top: 1px solid #333;
        }
        .channels-header:hover { color: #22c55e; }
        .channels-toggle {
            font-size: 12px;
            color: #888;
        }
        .channels-list {
            display: none;
            flex-wrap: wrap;
            gap: 8px;
            padding: 15px 0;
            max-height: 300px;
            overflow-y: auto;
        }
        .channels-list.expanded { display: flex; }
        .channel-tag {
            background: #222;
            border: 1px solid #444;
            padding: 4px 10px;
            border-radius: 15px;
            font-size: 12px;
            color: #aaa;
        }
        .channel-tag:hover {
            border-color: #22c55e;
            color: #22c55e;
        }
        .channel-tag a {
            color: inherit;
            text-decoration: none;
        }
    </style>
</head>
<body>
    <div class="container">
        <a href="/" class="back-link">← Back to Dashboard</a>

        <h1>
            <span class="logo">📡</span>
            Telegram Live Monitor
        </h1>

        <!-- Status Card -->
        <div class="card">
            <h2>Connection Status</h2>

            <div style="display: flex; align-items: center; gap: 15px; margin-bottom: 15px;">
                <span class="status-badge status-$status">$status</span>
                <span id="channels-count">$channels_count channels</span>
            </div>

            <!-- Error display -->
            <div id="error-box" class="error" style="display: $error_display;">
                $error
            </div>

            <!-- Auth forms based on status -->
            <div id="auth-section">
                <!-- Disconnected: Show phone form -->
                <div id="phone-form" style="display: $phone_form_display;">
                    <div class="instructions">
                        <strong>First time setup:</strong>
                        <ol>
                            <li>Get API credentials from <a href="https://my.telegram.org/apps" target="_blank" style="color: #22c55e;">my.telegram.org/apps</a></li>
                            <li>Add them to your <code>.env</code> file</li>
                            <li>Enter your phone number below (with country code)</li>
                            <li>Enter the verification code Telegram sends you</li>
                        </ol>
                    </div>

                    <form action="/telegram/auth/phone" method="POST">
                        <div class="form-group">
                            <label>Phone Number (with country code)</label>
                            <input type="text" name="phone" placeholder="+1234567890" required>
                        </div>
                        <button type="submit" class="btn btn-primary">Send Code</button>
                    </form>
                </div>

                <!-- Awaiting code: Show code form -->
                <div id="code-form" style="display: $code_form_display;">
                    <p style="margin-bottom: 15px; color: #888;">
                        A verification code was sent to <strong>$phone</strong>
                    </p>
                    <form action="/telegram/auth/code" method="POST">
                        <div class="form-group">
                            <label>Verification Code</label>
                            <input type="text" name="code" placeholder="12345" required autofocus>
                        </div>
                        <button type="submit" class="btn btn-primary">Verify</button>
                    </form>
                </div>

                <!-- Awaiting 2FA: Show password form -->
                <div id="2fa-form" style="display: $twofa_form_display;">
                    <p style="margin-bottom: 15px; color: #888;">
                        Your account has 2FA enabled. Enter your password.
                    </p>
                    <form action="/telegram/auth/2fa" method="POST">
                        <div class="form-group">
                            <label>2FA Password</label>
                            <input type="password" name="password" required autofocus>
                        </div>
                        <button type="submit" class="btn btn-primary">Submit</button>
                    </form>
                </div>

                <!-- Connected: Show control buttons -->
                <div id="connected-controls" style="display: $connected_display;">
                    <form action="/telegram/start" method="POST" style="display: inline; margin-right: 10px;">
                        <button type="submit" class="btn btn-primary">Start Monitoring</button>
                    </form>
                    <form action="/telegram/stop" method="POST" style="display: inline;">
                        <button type="submit" class="btn btn-danger">Stop/Disconnect</button>
                    </form>
                </div>
            </div>
        </div>

        <!-- Live Feed Card (only when connected) -->
        <div class="card" id="feed-card" style="display: $feed_display;">
            <h2>Live Feed</h2>
            <p style="color: #888; font-size: 12px; margin-bottom: 15px;">
                Real-time messages from 166 Telegram channels (auto-updates every 2 seconds)
            </p>

            <div class="feed" id="live-feed">
                <div class="feed-item" style="color: #666; text-align: center;">
                    Waiting for messages...
                </div>
            </div>

            <!-- Channels List (collapsible) -->
            <div class="channels-section">
                <div class="channels-header" onclick="toggleChannels()">
                    <span>📋 Subscribed Channels (<span id="channels-total">0</span>)</span>
                    <span class="channels-toggle" id="channels-toggle-text">▼ Show</span>
                </div>
                <div class="channels-list" id="channels-list">
                    <span style="color: #666;">Loading channels...</span>
                </div>
            </div>
        </div>
    </div>

    <script>
        // Auto-refresh feed when connected
        const status = "$status";

        if (status === "connected") {
            async function refreshFeed() {
                try {
                    const res = await fetch('/api/telegram/feed?limit=50');
                    const messages = await res.json();

                    const feed = document.getElementById('live-feed');
                    if (messages.length === 0) {
                        feed.innerHTML = '<div class="feed-item" style="color: #666; text-align: center;">Waiting for messages...</div>';
                        return;
                    }

                    feed.innerHTML = messages.map(m => `
                        <div class="feed-item">
                            <span class="feed-time">$${m.time}</span>
                            <span class="feed-source">$${m.source}</span>
                            <span class="feed-title">
                                <a href="$${m.url}" target="_blank">$${m.title}</a>
                            </span>
                        </div>
                    `).join('');
                } catch (e) {
                    console.error('Feed refresh error:', e);
                }
            }

            // Initial load
            refreshFeed();

            // Refresh every 2 seconds
            setInterval(refreshFeed, 2000);

            // Load channels list once
            loadChannels();
        }

        // Toggle channels list visibility
        function toggleChannels() {
            const list = document.getElementById('channels-list');
            const toggle = document.getElementById('channels-toggle-text');
            if (list.classList.contains('expanded')) {
                list.classList.remove('expanded');
                toggle.textContent = '▼ Show';
            } else {
                list.classList.add('expanded');
                toggle.textContent = '▲ Hide';
            }
        }

        // Load channels from API
        async function loadChannels() {
            try {
                const res = await fetch('/api/telegram/channels');
                const data = await res.json();

                document.getElementById('channels-total').textContent = data.count;

                const list = document.getElementById('channels-list');
                if (data.channels.length === 0) {
                    list.innerHTML = '<span style="color: #666;">No channels subscribed yet</span>';
                    return;
                }

                list.innerHTML = data.channels.map(ch => `
                    <span class="channel-tag">
                        <a href="https://t.me/$${ch}" target="_blank">@$${ch}</a>
                    </span>
                `).join('');
            } catch (e) {
                console.error('Channels load error:', e);
            }
        }
    </script>
</body>
</html>
""")


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> str:
    """Render the main dashboard."""
    settings = get_settings()
    db = get_db()

    try:
        await db.connect()

        # Get trading mode
        mode = settings.trading_mode.value
        mode_class = mode.lower()

        # Get stats
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Trades today
        trades = await db.get_recent_trades(limit=100)
        trades_today_list = [t for t in trades if t.created_at and t.created_at >= today_start]
        trades_today = len(trades_today_list)
        trades_today_value = f"${sum(float(t.size) for t in trades_today_list):.2f} total"

        # P&L (paper trades only for now)
        pnl_total = sum(float(t.pnl or 0) for t in trades if t.pnl)
        pnl = f"${pnl_total:+.2f}" if pnl_total != 0 else "$0.00"
        pnl_class = "positive" if pnl_total > 0 else ("negative" if pnl_total < 0 else "neutral")

        # News processed
        news_items = await db.get_unprocessed_news(limit=500)
        processed_news = await db.get_recent_decisions(limit=500)
        news_count = len(processed_news)

        # AI decisions
        decisions = await db.get_recent_decisions(limit=100)
        decisions_count = len(decisions)
        skip_count = sum(1 for d in decisions if d.action == "SKIP")
        skip_rate = f"{skip_count / decisions_count * 100:.0f}%" if decisions_count > 0 else "0%"

        # Build trades table
        trades_rows = ""
        for trade in trades[:10]:
            market = await db.get_market(trade.market_id) if trade.market_id else None
            market_question = market.question[:60] + "..." if market and len(market.question) > 60 else (market.question if market else trade.market_id)
            side_class = "trade-yes" if trade.side == "YES" else "trade-no"
            status_badge = f'<span class="success-badge">{trade.status}</span>' if trade.status == "filled" else f'<span class="error-badge">{trade.status}</span>'
            time_str = trade.created_at.strftime("%H:%M:%S") if trade.created_at else "-"

            trades_rows += f"""
                <tr>
                    <td class="timestamp">{time_str}</td>
                    <td>{market_question}</td>
                    <td class="{side_class}">{trade.side}</td>
                    <td>${float(trade.size):.2f}</td>
                    <td>{float(trade.price):.2f}</td>
                    <td>{status_badge}</td>
                </tr>
            """

        if not trades_rows:
            trades_rows = '<tr><td colspan="6" style="text-align: center; color: #666;">No trades yet</td></tr>'

        # Build decisions table
        decisions_rows = ""
        for decision in decisions[:10]:
            news = await db.get_news_by_id(decision.news_id) if decision.news_id else None
            market = await db.get_market(decision.market_id) if decision.market_id else None

            news_title = news.title[:40] + "..." if news and len(news.title) > 40 else (news.title if news else "-")
            market_question = market.question[:40] + "..." if market and len(market.question) > 40 else (market.question if market else "-")

            action_class = f"trade-{decision.action.lower()}"
            confidence_pct = int(decision.confidence * 100) if decision.confidence else 0
            rationale = (decision.rationale[:60] + "...") if decision.rationale and len(decision.rationale) > 60 else (decision.rationale or "-")
            time_str = decision.created_at.strftime("%H:%M:%S") if decision.created_at else "-"

            decisions_rows += f"""
                <tr>
                    <td class="timestamp">{time_str}</td>
                    <td>{news_title}</td>
                    <td>{market_question}</td>
                    <td class="{action_class}">{decision.action}</td>
                    <td>
                        <div class="confidence-bar">
                            <div class="confidence-fill" style="width: {confidence_pct}%"></div>
                        </div>
                        {confidence_pct}%
                    </td>
                    <td>{rationale}</td>
                </tr>
            """

        if not decisions_rows:
            decisions_rows = '<tr><td colspan="6" style="text-align: center; color: #666;">No decisions yet</td></tr>'

        html = DASHBOARD_HTML.substitute(
            mode=mode,
            mode_class=mode_class,
            trades_today=trades_today,
            trades_today_value=trades_today_value,
            pnl=pnl,
            pnl_class=pnl_class,
            news_count=news_count,
            decisions_count=decisions_count,
            skip_rate=skip_rate,
            trades_rows=trades_rows,
            decisions_rows=decisions_rows,
            last_updated=now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        )

        return html

    finally:
        await db.close()


@app.get("/api/stats")
async def api_stats() -> dict[str, Any]:
    """Get current trading stats as JSON."""
    settings = get_settings()
    db = get_db()

    try:
        await db.connect()

        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        trades = await db.get_recent_trades(limit=100)
        trades_today = [t for t in trades if t.created_at and t.created_at >= today_start]
        decisions = await db.get_recent_decisions(limit=100)

        return {
            "mode": settings.trading_mode.value,
            "trades_today": len(trades_today),
            "trades_today_value": sum(float(t.size) for t in trades_today),
            "total_trades": len(trades),
            "decisions_count": len(decisions),
            "skip_rate": sum(1 for d in decisions if d.action == "SKIP") / len(decisions) if decisions else 0,
            "timestamp": now.isoformat(),
        }

    finally:
        await db.close()


@app.get("/api/trades")
async def api_trades(limit: int = 20) -> list[dict[str, Any]]:
    """Get recent trades as JSON."""
    db = get_db()

    try:
        await db.connect()
        trades = await db.get_recent_trades(limit=limit)

        return [
            {
                "id": str(trade.id),
                "market_id": trade.market_id,
                "side": trade.side,
                "size": float(trade.size),
                "price": float(trade.price) if trade.price else None,
                "status": trade.status,
                "mode": trade.mode,
                "created_at": trade.created_at.isoformat() if trade.created_at else None,
            }
            for trade in trades
        ]

    finally:
        await db.close()


@app.get("/api/decisions")
async def api_decisions(limit: int = 20) -> list[dict[str, Any]]:
    """Get recent AI decisions as JSON."""
    db = get_db()

    try:
        await db.connect()
        decisions = await db.get_recent_decisions(limit=limit)

        return [
            {
                "id": str(decision.id),
                "news_id": str(decision.news_id) if decision.news_id else None,
                "market_id": decision.market_id,
                "action": decision.action,
                "confidence": float(decision.confidence) if decision.confidence else None,
                "rationale": decision.rationale,
                "model_used": decision.model_used,
                "created_at": decision.created_at.isoformat() if decision.created_at else None,
            }
            for decision in decisions
        ]

    finally:
        await db.close()


@app.get("/api/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


# ============================================================================
# TELEGRAM AUTHENTICATION & LIVE MONITORING
# ============================================================================

@app.get("/telegram", response_class=HTMLResponse)
async def telegram_page() -> str:
    """Telegram authentication and monitoring page."""
    settings = get_settings()
    status = _telegram_auth_state["status"]

    # Compute display values based on status
    error = _telegram_auth_state["error"] or ""
    error_display = "block" if error else "none"

    # Map status to CSS class
    if status == "connected":
        status_class = "connected"
    elif status in ("awaiting_code", "awaiting_2fa"):
        status_class = "awaiting_code"  # Use awaiting for both
    else:
        status_class = "disconnected"

    # Form visibility
    phone_form_display = "block" if status == "disconnected" else "none"
    code_form_display = "block" if status == "awaiting_code" else "none"
    twofa_form_display = "block" if status == "awaiting_2fa" else "none"
    connected_display = "block" if status == "connected" else "none"
    feed_display = "block" if status == "connected" else "none"

    return TELEGRAM_HTML.substitute(
        status=status_class,
        error=error,
        error_display=error_display,
        channels_count=_telegram_auth_state["channels_count"],
        phone=_telegram_auth_state["phone"] or "",
        phone_form_display=phone_form_display,
        code_form_display=code_form_display,
        twofa_form_display=twofa_form_display,
        connected_display=connected_display,
        feed_display=feed_display,
    )


@app.post("/telegram/auth/phone")
async def telegram_auth_phone(phone: str = Form(...)) -> RedirectResponse:
    """Start Telegram authentication with phone number."""
    global _telegram_client, _telegram_auth_state, _live_provider

    settings = get_settings()
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        _telegram_auth_state["error"] = "Telegram API credentials not configured in .env"
        return RedirectResponse("/telegram", status_code=303)

    try:
        from telethon import TelegramClient
        from telethon.errors import FloodWaitError

        # CRITICAL: Disconnect ALL existing clients first to release SQLite lock
        if _live_provider is not None:
            try:
                await _live_provider.stop()
            except:
                pass
            _live_provider = None

        if _telegram_client is not None:
            try:
                await _telegram_client.disconnect()
            except:
                pass
            _telegram_client = None

        # Wait for SQLite lock to be fully released
        await asyncio.sleep(1.0)

        _telegram_client = TelegramClient(
            "polytrader_telegram",
            settings.telegram_api_id,
            settings.telegram_api_hash,
        )

        # Connect and wait for connection
        await _telegram_client.connect()

        # Check if already authorized
        if await _telegram_client.is_user_authorized():
            _telegram_auth_state["status"] = "connected"
            _telegram_auth_state["error"] = None
            _telegram_auth_state["phone"] = phone
            return RedirectResponse("/telegram", status_code=303)

        # Send code request
        result = await _telegram_client.send_code_request(phone)

        _telegram_auth_state["status"] = "awaiting_code"
        _telegram_auth_state["phone"] = phone
        _telegram_auth_state["phone_code_hash"] = result.phone_code_hash
        _telegram_auth_state["error"] = None

    except FloodWaitError as e:
        _telegram_auth_state["error"] = f"Too many attempts. Wait {e.seconds} seconds."
    except Exception as e:
        _telegram_auth_state["error"] = f"Connection error: {str(e)}"
        import traceback
        traceback.print_exc()

    return RedirectResponse("/telegram", status_code=303)


@app.post("/telegram/auth/code")
async def telegram_auth_code(
    code: str = Form(...),
    background_tasks: BackgroundTasks = None,
) -> RedirectResponse:
    """Complete Telegram authentication with verification code."""
    global _telegram_client, _telegram_auth_state

    if _telegram_client is None or _telegram_auth_state["status"] != "awaiting_code":
        _telegram_auth_state["error"] = "Invalid auth state. Start over."
        _telegram_auth_state["status"] = "disconnected"
        return RedirectResponse("/telegram", status_code=303)

    try:
        from telethon.errors import SessionPasswordNeededError

        await _telegram_client.sign_in(
            phone=_telegram_auth_state["phone"],
            code=code,
            phone_code_hash=_telegram_auth_state["phone_code_hash"],
        )

        _telegram_auth_state["status"] = "connected"
        _telegram_auth_state["error"] = None

        # Start live monitoring in background
        if background_tasks:
            background_tasks.add_task(start_telegram_monitoring)

    except SessionPasswordNeededError:
        _telegram_auth_state["status"] = "awaiting_2fa"
        _telegram_auth_state["error"] = None
    except Exception as e:
        _telegram_auth_state["error"] = str(e)
        _telegram_auth_state["status"] = "awaiting_code"  # Allow retry

    return RedirectResponse("/telegram", status_code=303)


@app.post("/telegram/auth/2fa")
async def telegram_auth_2fa(
    password: str = Form(...),
    background_tasks: BackgroundTasks = None,
) -> RedirectResponse:
    """Complete 2FA authentication."""
    global _telegram_client, _telegram_auth_state

    if _telegram_client is None or _telegram_auth_state["status"] != "awaiting_2fa":
        _telegram_auth_state["error"] = "Invalid auth state. Start over."
        _telegram_auth_state["status"] = "disconnected"
        return RedirectResponse("/telegram", status_code=303)

    try:
        await _telegram_client.sign_in(password=password)

        _telegram_auth_state["status"] = "connected"
        _telegram_auth_state["error"] = None

        # Start live monitoring in background
        if background_tasks:
            background_tasks.add_task(start_telegram_monitoring)

    except Exception as e:
        _telegram_auth_state["error"] = str(e)

    return RedirectResponse("/telegram", status_code=303)


@app.post("/telegram/start")
async def telegram_start(background_tasks: BackgroundTasks) -> RedirectResponse:
    """Start monitoring (if already authenticated)."""
    global _telegram_client, _telegram_auth_state, _live_provider

    settings = get_settings()

    # Check if session file exists (already authenticated)
    if os.path.exists("polytrader_telegram.session"):
        try:
            # First, disconnect any existing clients to release the session lock
            if _telegram_client is not None:
                try:
                    await _telegram_client.disconnect()
                except:
                    pass
                _telegram_client = None

            if _live_provider is not None:
                try:
                    await _live_provider.stop()
                except:
                    pass
                _live_provider = None

            # Small delay to ensure SQLite lock is released
            await asyncio.sleep(0.5)

            _telegram_auth_state["status"] = "connected"
            _telegram_auth_state["error"] = None
            background_tasks.add_task(start_telegram_monitoring)

        except Exception as e:
            _telegram_auth_state["error"] = f"Start error: {str(e)}"
            import traceback
            traceback.print_exc()
    else:
        _telegram_auth_state["error"] = "No session found. Please authenticate first."

    return RedirectResponse("/telegram", status_code=303)


@app.post("/telegram/stop")
async def telegram_stop() -> RedirectResponse:
    """Stop Telegram monitoring."""
    global _telegram_client, _telegram_auth_state, _live_provider

    try:
        if _live_provider:
            await _live_provider.stop()
            _live_provider = None

        _telegram_auth_state["status"] = "disconnected"
        _telegram_auth_state["channels_count"] = 0
        _telegram_auth_state["error"] = None

    except Exception as e:
        _telegram_auth_state["error"] = str(e)

    return RedirectResponse("/telegram", status_code=303)


async def start_telegram_monitoring():
    """Background task to start Telegram live monitoring."""
    global _telegram_auth_state, _live_provider, _live_messages, _telegram_client

    settings = get_settings()

    try:
        from telethon import TelegramClient, events
        from telethon.sessions import StringSession
        from telethon.tl.types import Channel
        from src.news.telegram import DEFAULT_CHANNELS
        from src.news.newsapi import extract_keywords
        from src.news.base import NewsItem
        import hashlib
        from datetime import datetime, timezone

        # Stop any existing live provider
        if _live_provider is not None:
            try:
                await _live_provider.stop()
            except:
                pass
            _live_provider = None

        # If we have an existing auth client, disconnect it first
        if _telegram_client is not None:
            try:
                await _telegram_client.disconnect()
            except:
                pass
            _telegram_client = None

        # Wait for any lingering locks
        await asyncio.sleep(1.0)

        # Try to get session string from settings, otherwise convert from file
        session_string = settings.telegram_session_string

        if session_string:
            # Use StringSession (no SQLite, no locking issues)
            client = TelegramClient(
                StringSession(session_string),
                settings.telegram_api_id,
                settings.telegram_api_hash,
            )
        else:
            # First time: use file session, then export to string
            session_file = "polytrader_telegram"
            client = TelegramClient(
                session_file,
                settings.telegram_api_id,
                settings.telegram_api_hash,
            )

        await client.start()

        # If we used file session, export to string for future use
        if not session_string and client.is_connected():
            exported = client.session.save()
            if exported:
                print(f"\n{'='*60}")
                print("TELEGRAM SESSION STRING (add to .env to avoid lock issues):")
                print(f"TELEGRAM_SESSION_STRING={exported}")
                print(f"{'='*60}\n")

        # Subscribe to channels with proper rate limiting
        subscribed_channels: set[int] = set()
        channel_map: dict[int, str] = {}

        from telethon.errors import FloodWaitError

        print(f"[Telegram] Starting subscription to {len(DEFAULT_CHANNELS)} channels...")
        _telegram_auth_state["status"] = "subscribing"

        # Priority channels - the most important breaking news sources
        PRIORITY_CHANNELS = [
            "disclosetv", "BNONews", "InsiderPaper", "breakingheadlines",
            "worldalerts", "WorldNews", "TrueXAnewsUA",
            "whale_alert_io", "cointelegraph", "CoinDeskGlobal",
            "IntelSlava", "rybar", "gazaalanpa", "QudsN",
            "real_DonaldJTrump", "CNNNews", "aljazeeraenglishnews"
        ]

        # Start with priority channels, add more if rate limiting allows
        all_to_try = PRIORITY_CHANNELS + [c for c in DEFAULT_CHANNELS if c not in PRIORITY_CHANNELS]

        print(f"[Telegram] Subscribing (priority: {len(PRIORITY_CHANNELS)}, total: {len(all_to_try)})")

        consecutive_floodwaits = 0
        max_floodwaits = 3  # Stop after 3 consecutive rate limits

        for i, username in enumerate(all_to_try):
            if consecutive_floodwaits >= max_floodwaits:
                print(f"[Telegram] Rate limited - stopping at {len(subscribed_channels)} channels")
                break

            try:
                entity = await client.get_entity(username)
                if isinstance(entity, Channel):
                    subscribed_channels.add(entity.id)
                    channel_map[entity.id] = username
                    consecutive_floodwaits = 0  # Reset on success

                # Update status
                _telegram_auth_state["channels_count"] = len(subscribed_channels)

                # Aggressive delay between requests
                await asyncio.sleep(3.0)

            except FloodWaitError as e:
                consecutive_floodwaits += 1
                wait_time = min(e.seconds, 30)
                print(f"[Telegram] FloodWait #{consecutive_floodwaits}/{max_floodwaits}: waiting {wait_time}s")

                if consecutive_floodwaits < max_floodwaits:
                    await asyncio.sleep(wait_time + 5)  # Extra buffer
                    # Don't retry - move to next channel

            except Exception as e:
                print(f"[Telegram] Skipped {username}: {type(e).__name__}")

        _telegram_auth_state["channels_count"] = len(subscribed_channels)
        _telegram_auth_state["status"] = "connected"
        _telegram_auth_state["error"] = None
        print(f"[Telegram] Subscription complete: {len(subscribed_channels)}/{len(DEFAULT_CHANNELS)} channels")

        # Update global channel names list (sorted alphabetically)
        global _subscribed_channel_names
        _subscribed_channel_names = sorted(channel_map.values(), key=str.lower)

        # Register message handler for real-time messages
        @client.on(events.NewMessage(chats=list(subscribed_channels)))
        async def handler(event):
            message = event.message
            channel_id = event.chat_id
            channel_name = channel_map.get(channel_id, str(channel_id))

            text = message.text or message.raw_text or ""
            if not text or len(text) < 10:
                return

            lines = text.split('\n')
            title = lines[0][:200] if lines else text[:200]

            msg_date = message.date if message.date else datetime.now(timezone.utc)
            _live_messages.appendleft({
                "time": msg_date.strftime("%H:%M:%S"),
                "timestamp": msg_date.isoformat(),  # For sorting
                "source": channel_name,
                "title": title[:100],
                "url": f"https://t.me/{channel_name}/{message.id}",
            })

        # Fetch recent messages to populate feed immediately
        fetched = 0
        high_activity = ["disclosetv", "BNONews", "InsiderPaper", "IntelSlava", "rybar",
                        "whale_alert_io", "cointelegraph", "BBCBreaking", "CNNbrk",
                        "gazaalanpa", "Ukraine", "RVvoenkor", "QudsN", "breaking911"]

        for channel_id, username in channel_map.items():
            if username not in high_activity and fetched > 50:
                continue
            try:
                async for message in client.iter_messages(channel_id, limit=3):
                    if not message.text or len(message.text) < 10:
                        continue
                    lines = message.text.split('\n')
                    title = lines[0][:200] if lines else message.text[:200]
                    msg_date = message.date if message.date else datetime.now(timezone.utc)
                    _live_messages.append({  # Use append for historical (will be sorted)
                        "time": msg_date.strftime("%H:%M:%S"),
                        "timestamp": msg_date.isoformat(),  # For sorting
                        "source": username,
                        "title": title[:100],
                        "url": f"https://t.me/{username}/{message.id}",
                    })
                    fetched += 1
            except:
                pass

        # Store client reference for cleanup
        _telegram_client = client

        # Run forever
        await client.run_until_disconnected()

    except Exception as e:
        _telegram_auth_state["error"] = f"Monitoring error: {str(e)}"
        _telegram_auth_state["status"] = "disconnected"
        import traceback
        traceback.print_exc()


@app.get("/api/telegram/status")
async def telegram_status() -> dict:
    """Get Telegram connection status."""
    return {
        "status": _telegram_auth_state["status"],
        "channels_count": _telegram_auth_state["channels_count"],
        "error": _telegram_auth_state["error"],
    }


@app.get("/api/telegram/feed")
async def telegram_feed(limit: int = 50) -> list:
    """Get live Telegram messages sorted by newest first."""
    messages = list(_live_messages)
    # Sort by timestamp descending (newest first)
    messages.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return messages[:limit]


@app.get("/api/telegram/channels")
async def telegram_channels() -> dict:
    """Get list of subscribed Telegram channels."""
    return {
        "channels": _subscribed_channel_names,
        "count": len(_subscribed_channel_names),
    }


def run_dashboard(host: str = "0.0.0.0", port: int = 8000) -> None:
    """Run the dashboard server."""
    import uvicorn
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    run_dashboard()
