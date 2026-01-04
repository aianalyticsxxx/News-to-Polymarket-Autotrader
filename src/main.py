from __future__ import annotations

"""CLI entry point for the News-to-Polymarket Auto-Trader."""

import asyncio
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from src.config import TradingMode, get_settings
from src.utils.logging import setup_logging

app = typer.Typer(
    name="polytrader",
    help="News-to-Polymarket Auto-Trader - Automated trading based on news analysis",
)
console = Console()


async def _create_orchestrator():
    """Create and wire up all components."""
    from src.config import get_settings
    from src.db.database import get_database
    from src.decision.engine import DecisionEngine
    from src.news.ingestor import NewsIngestor
    from src.news.newsapi import NewsAPIProvider
    from src.news.gnews import GNewsProvider
    from src.news.rss import RSSProvider
    from src.news.telegram import TelegramProvider
    from src.orchestrator.loop import Orchestrator
    from src.polymarket.client import PolymarketClient
    from src.polymarket.matcher import MarketMatcher
    from src.trading.executor import TradeExecutor
    from src.trading.risk import RiskManager

    settings = get_settings()
    db = await get_database()

    # Create news providers (multiple sources for better coverage)
    providers = []

    # API-based providers (require keys)
    if settings.newsapi_key:
        providers.append(NewsAPIProvider(settings.newsapi_key))
    if settings.gnews_api_key:
        providers.append(GNewsProvider(settings.gnews_api_key))

    # RSS feeds (free, no key needed) - always available
    if settings.use_rss_feeds:
        providers.append(RSSProvider())

    # Telegram channels (free, fast breaking news)
    if settings.use_telegram:
        providers.append(TelegramProvider())

    if not providers:
        raise ValueError(
            "No news sources configured. Set NEWSAPI_KEY, GNEWS_API_KEY in .env, "
            "or enable USE_RSS_FEEDS=true for free RSS feeds"
        )

    # Create components
    news_ingestor = NewsIngestor(providers=providers, db=db)

    polymarket_client = PolymarketClient(
        private_key=settings.polymarket_private_key,
        paper_mode=settings.trading_mode != TradingMode.LIVE,
    )

    # Create decision engine first (needed by matcher for AI-powered search)
    # Supports both OpenAI and Groq - auto-detects based on model name
    decision_engine = DecisionEngine(
        api_key=settings.openai_api_key or "",
        model=settings.llm_model,
        groq_api_key=settings.groq_api_key,
    )

    market_matcher = MarketMatcher(
        polymarket_client=polymarket_client,
        db=db,
        decision_engine=decision_engine,  # Enable AI-powered search queries
        min_liquidity=settings.default_min_market_liquidity_usd,
        max_resolution_days=settings.default_max_resolution_days,
    )

    risk_manager = RiskManager(
        db=db,
        max_daily_loss_usd=settings.default_max_daily_loss_usd,
        max_trades_per_day=settings.default_max_trades_per_day,
        max_position_per_market_usd=settings.default_max_position_per_market_usd,
        min_market_liquidity_usd=settings.default_min_market_liquidity_usd,
        max_resolution_days=settings.default_max_resolution_days,
        min_ai_confidence=settings.default_min_ai_confidence,
        default_trade_size_usd=settings.default_trade_size_usd,
    )

    trade_executor = TradeExecutor(
        polymarket_client=polymarket_client,
        risk_manager=risk_manager,
        db=db,
        trading_mode=settings.trading_mode,
    )

    # Get search queries from DB settings
    search_queries = await db.get_setting("news_search_queries", [
        "bitcoin", "ethereum", "crypto",
        "trump", "biden", "election",
    ])

    orchestrator = Orchestrator(
        news_ingestor=news_ingestor,
        market_matcher=market_matcher,
        decision_engine=decision_engine,
        trade_executor=trade_executor,
        db=db,
        search_queries=search_queries,
    )

    return orchestrator, db


@app.command()
def run(
    interval: int = typer.Option(60, "--interval", "-i", help="Polling interval in seconds"),
):
    """Run the auto-trader loop continuously."""
    settings = get_settings()
    setup_logging(settings.log_level)

    # Validate settings
    errors = settings.validate_for_trading()
    if errors:
        console.print("[red]Configuration errors:[/red]")
        for error in errors:
            console.print(f"  - {error}")
        raise typer.Exit(1)

    console.print(f"[green]Starting auto-trader in {settings.trading_mode.value} mode[/green]")
    console.print(f"Polling interval: {interval}s")

    async def _run():
        orchestrator, db = await _create_orchestrator()
        try:
            await orchestrator.run_loop(interval_seconds=interval)
        finally:
            await db.disconnect()

    asyncio.run(_run())


@app.command()
def cycle():
    """Run a single processing cycle (for testing)."""
    settings = get_settings()
    setup_logging(settings.log_level)

    errors = settings.validate_for_trading()
    if errors:
        console.print("[red]Configuration errors:[/red]")
        for error in errors:
            console.print(f"  - {error}")
        raise typer.Exit(1)

    console.print(f"[yellow]Running single cycle in {settings.trading_mode.value} mode[/yellow]")

    async def _run():
        orchestrator, db = await _create_orchestrator()
        try:
            stats = await orchestrator.run_cycle()

            # Print results
            table = Table(title="Cycle Results")
            table.add_column("Metric", style="cyan")
            table.add_column("Value", style="green")

            table.add_row("Duration", f"{stats.duration_seconds:.2f}s")
            table.add_row("News Ingested", str(stats.news_ingested))
            table.add_row("News Processed", str(stats.news_processed))
            table.add_row("Markets Matched", str(stats.markets_matched))
            table.add_row("Decisions Made", str(stats.decisions_made))
            table.add_row("Trades Executed", str(stats.trades_executed))
            table.add_row("Trades Skipped", str(stats.trades_skipped))
            table.add_row("Errors", str(len(stats.errors)))

            console.print(table)

            if stats.errors:
                console.print("[red]Errors:[/red]")
                for error in stats.errors:
                    console.print(f"  - {error}")

        finally:
            await db.disconnect()

    asyncio.run(_run())


@app.command()
def status():
    """Show current status and recent activity."""
    settings = get_settings()
    setup_logging("WARNING")  # Quieter for status command

    async def _run():
        from src.db.database import get_database

        db = await get_database()

        try:
            # Trading mode
            mode = await db.get_setting("trading_mode", settings.trading_mode.value)
            console.print(f"[bold]Trading Mode:[/bold] {mode}")

            # Recent trades
            trades = await db.get_recent_trades(limit=10)
            if trades:
                table = Table(title="Recent Trades")
                table.add_column("Time", style="dim")
                table.add_column("Market", style="cyan")
                table.add_column("Side")
                table.add_column("Size")
                table.add_column("Price")
                table.add_column("Status")
                table.add_column("Mode")

                for trade in trades:
                    side_color = "green" if trade.side.value == "YES" else "red"
                    status_color = "green" if trade.status.value == "filled" else "yellow"
                    table.add_row(
                        trade.created_at.strftime("%m/%d %H:%M") if trade.created_at else "-",
                        trade.market_id[:20] + "...",
                        f"[{side_color}]{trade.side.value}[/{side_color}]",
                        f"${float(trade.size):.2f}",
                        f"${float(trade.price):.3f}" if trade.price else "-",
                        f"[{status_color}]{trade.status.value}[/{status_color}]",
                        trade.mode.value,
                    )

                console.print(table)
            else:
                console.print("[dim]No recent trades[/dim]")

            # Recent decisions
            decisions = await db.get_recent_decisions(limit=10)
            if decisions:
                table = Table(title="Recent AI Decisions")
                table.add_column("Time", style="dim")
                table.add_column("Action")
                table.add_column("Confidence")
                table.add_column("Market")
                table.add_column("Rationale", max_width=40)

                for dec in decisions:
                    action_color = {"YES": "green", "NO": "red", "SKIP": "dim"}.get(dec.action.value, "white")
                    table.add_row(
                        dec.created_at.strftime("%m/%d %H:%M") if dec.created_at else "-",
                        f"[{action_color}]{dec.action.value}[/{action_color}]",
                        f"{float(dec.confidence):.2f}",
                        dec.market_id[:20] + "...",
                        (dec.rationale or "")[:40],
                    )

                console.print(table)
            else:
                console.print("[dim]No recent decisions[/dim]")

        finally:
            await db.disconnect()

    asyncio.run(_run())


@app.command()
def set_mode(
    mode: str = typer.Argument(..., help="Trading mode: OFF, PAPER, or LIVE"),
):
    """Set the trading mode."""
    mode = mode.upper()
    if mode not in ("OFF", "PAPER", "LIVE"):
        console.print("[red]Invalid mode. Use OFF, PAPER, or LIVE[/red]")
        raise typer.Exit(1)

    async def _run():
        from src.db.database import get_database

        db = await get_database()
        try:
            await db.set_setting("trading_mode", mode)
            console.print(f"[green]Trading mode set to {mode}[/green]")
        finally:
            await db.disconnect()

    asyncio.run(_run())


@app.command()
def validate():
    """Validate configuration and API connections."""
    settings = get_settings()
    setup_logging("WARNING")

    console.print("[bold]Validating configuration...[/bold]")

    errors = settings.validate_for_trading()
    if errors:
        console.print("[red]Configuration errors:[/red]")
        for error in errors:
            console.print(f"  [red]✗[/red] {error}")
    else:
        console.print("[green]✓[/green] All required settings present")

    console.print(f"\n[bold]Settings:[/bold]")
    console.print(f"  Trading Mode: {settings.trading_mode.value}")
    console.print(f"  LLM Model: {settings.llm_model}")
    console.print(f"  News API: {'✓' if settings.newsapi_key else '✗'}")
    console.print(f"  GNews API: {'✓' if settings.gnews_api_key else '✗'}")
    console.print(f"  RSS Feeds: {'✓' if settings.use_rss_feeds else '✗'}")
    console.print(f"  Telegram: {'✓' if settings.use_telegram else '✗'}")
    console.print(f"  OpenAI API: {'✓' if settings.openai_api_key else '✗'}")
    console.print(f"  Groq API: {'✓' if settings.groq_api_key else '✗'}")
    console.print(f"  Polymarket Key: {'✓' if settings.polymarket_private_key else '✗ (required for LIVE mode)'}")

    # Test database connection
    async def _test_db():
        from src.db.database import get_database
        try:
            db = await get_database()
            await db.disconnect()
            console.print("\n[green]✓[/green] Database connection successful")
        except Exception as e:
            console.print(f"\n[red]✗[/red] Database connection failed: {e}")

    asyncio.run(_test_db())


@app.command()
def dashboard(
    host: str = typer.Option("0.0.0.0", "--host", "-h", help="Host to bind to"),
    port: int = typer.Option(8000, "--port", "-p", help="Port to bind to"),
):
    """Start the web dashboard for monitoring trades."""
    import uvicorn
    from src.dashboard import app as dashboard_app

    console.print(f"[bold green]Starting dashboard at http://{host}:{port}[/bold green]")
    console.print("[dim]Press Ctrl+C to stop[/dim]")

    uvicorn.run(dashboard_app, host=host, port=port, log_level="warning")


@app.command()
def live(
    interval: int = typer.Option(0, "--interval", "-i", help="Additional polling interval (0=pure real-time)"),
):
    """Run with LIVE real-time Telegram monitoring (requires API credentials)."""
    settings = get_settings()
    setup_logging(settings.log_level)

    if not settings.telegram_api_id or not settings.telegram_api_hash:
        console.print("[red]Error: TELEGRAM_API_ID and TELEGRAM_API_HASH required[/red]")
        console.print("[dim]Get credentials from https://my.telegram.org/apps[/dim]")
        raise typer.Exit(1)

    errors = settings.validate_for_trading()
    if errors:
        console.print("[red]Configuration errors:[/red]")
        for error in errors:
            console.print(f"  - {error}")
        raise typer.Exit(1)

    console.print(f"[bold green]Starting LIVE real-time monitoring in {settings.trading_mode.value} mode[/bold green]")
    console.print(f"[cyan]Monitoring 166 Telegram channels with instant notifications[/cyan]")

    async def _run():
        from src.news.telegram_live import TelegramLiveProvider
        from src.db.database import get_database
        from src.news.ingestor import NewsIngestor

        db = await get_database()
        orchestrator, _ = await _create_orchestrator()

        # Create live provider
        live_provider = TelegramLiveProvider(
            api_id=settings.telegram_api_id,
            api_hash=settings.telegram_api_hash,
        )

        async def on_news(news_item):
            """Process news item in real-time."""
            from src.news.base import NewsItem as BaseNewsItem
            console.print(f"[yellow]⚡ LIVE:[/yellow] [{news_item.source}] {news_item.title[:60]}...")

            # Store and process through pipeline
            try:
                db_news = await db.insert_news(news_item)
                if db_news:
                    # Run through matching and decision pipeline
                    await orchestrator.run_cycle()
            except Exception as e:
                console.print(f"[red]Error processing: {e}[/red]")

        live_provider.on_news = on_news

        try:
            await live_provider.start()
            console.print(f"[green]✓ Connected to {len(live_provider._subscribed_channels)} channels[/green]")
            console.print("[dim]Press Ctrl+C to stop[/dim]\n")

            # Run forever
            await live_provider.run_forever()
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopping...[/yellow]")
        finally:
            await live_provider.stop()
            await db.disconnect()

    asyncio.run(_run())


@app.command()
def monitor():
    """Monitor Telegram channels in real-time (display only, no trading)."""
    settings = get_settings()
    setup_logging("WARNING")

    if not settings.telegram_api_id or not settings.telegram_api_hash:
        console.print("[red]Error: TELEGRAM_API_ID and TELEGRAM_API_HASH required[/red]")
        console.print("[dim]Get credentials from https://my.telegram.org/apps[/dim]")
        raise typer.Exit(1)

    console.print("[bold cyan]Starting Telegram Monitor (display only)[/bold cyan]")
    console.print("[dim]Messages will appear as they're posted...[/dim]\n")

    async def _run():
        from src.news.telegram_live import TelegramLiveProvider

        provider = TelegramLiveProvider(
            api_id=settings.telegram_api_id,
            api_hash=settings.telegram_api_hash,
        )

        def on_news(item):
            source = item.source.replace("telegram_live:", "")
            title = item.title[:70] + "..." if len(item.title) > 70 else item.title
            time_str = item.published_at.strftime("%H:%M:%S") if item.published_at else "??:??:??"
            console.print(f"[dim]{time_str}[/dim] [cyan]{source:20}[/cyan] {title}")

        provider.on_news = on_news

        try:
            await provider.start()
            console.print(f"[green]✓ Monitoring {len(provider._subscribed_channels)} channels[/green]\n")
            await provider.run_forever()
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopping...[/yellow]")
        finally:
            await provider.stop()

    asyncio.run(_run())


if __name__ == "__main__":
    app()
