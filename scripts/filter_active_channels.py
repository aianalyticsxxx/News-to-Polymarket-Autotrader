#!/usr/bin/env python3
"""
Filter Telegram channels by activity - remove channels without posts in last 14 days.

Uses web scraping (no auth needed) to check last post date.
"""

import asyncio
import re
from datetime import datetime, timezone, timedelta
from typing import Optional
import aiohttp

# Import channels list
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.news.telegram import DEFAULT_CHANNELS


async def get_last_post_date(session: aiohttp.ClientSession, channel: str) -> Optional[datetime]:
    """Get the date of the last post in a channel using web preview."""
    try:
        url = f"https://t.me/s/{channel}"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
            if response.status != 200:
                return None

            html = await response.text()

            # Find datetime attributes in the HTML
            # Pattern: datetime="2024-01-15T10:30:00+00:00"
            dates = re.findall(r'datetime="([^"]+)"', html)

            if not dates:
                return None

            # Parse the most recent date (last in list = most recent on page)
            for date_str in reversed(dates):
                try:
                    dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                    return dt
                except:
                    continue

            return None
    except Exception as e:
        print(f"  Error checking {channel}: {e}")
        return None


async def check_channels(channels: list[str], days: int = 14) -> tuple[list[str], list[str]]:
    """Check all channels and return (active, inactive) lists."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    active = []
    inactive = []

    connector = aiohttp.TCPConnector(limit=10)  # Limit concurrent connections
    async with aiohttp.ClientSession(connector=connector) as session:
        # Process in batches to avoid rate limiting
        batch_size = 20
        for i in range(0, len(channels), batch_size):
            batch = channels[i:i+batch_size]
            print(f"\nChecking batch {i//batch_size + 1}/{(len(channels) + batch_size - 1)//batch_size}...")

            tasks = [get_last_post_date(session, ch) for ch in batch]
            results = await asyncio.gather(*tasks)

            for channel, last_post in zip(batch, results):
                if last_post is None:
                    print(f"  ❓ {channel}: Could not fetch")
                    inactive.append(channel)
                elif last_post >= cutoff:
                    days_ago = (datetime.now(timezone.utc) - last_post).days
                    print(f"  ✅ {channel}: {days_ago}d ago")
                    active.append(channel)
                else:
                    days_ago = (datetime.now(timezone.utc) - last_post).days
                    print(f"  ❌ {channel}: {days_ago}d ago (inactive)")
                    inactive.append(channel)

            # Small delay between batches
            await asyncio.sleep(1)

    return active, inactive


def generate_channels_code(active_channels: list[str]) -> str:
    """Generate Python code for the active channels list."""
    # Group channels (we'll just make a simple list)
    lines = ['DEFAULT_CHANNELS = [']

    # Sort alphabetically for cleaner output
    sorted_channels = sorted(active_channels, key=str.lower)

    # Format in rows of 5
    for i in range(0, len(sorted_channels), 5):
        batch = sorted_channels[i:i+5]
        line = '    ' + ', '.join(f'"{ch}"' for ch in batch) + ','
        lines.append(line)

    lines.append(']')
    return '\n'.join(lines)


async def main():
    print(f"Checking {len(DEFAULT_CHANNELS)} channels for activity in last 14 days...\n")

    active, inactive = await check_channels(DEFAULT_CHANNELS, days=14)

    print(f"\n{'='*60}")
    print(f"RESULTS:")
    print(f"  Active channels (posted in last 14 days): {len(active)}")
    print(f"  Inactive channels: {len(inactive)}")
    print(f"{'='*60}")

    if inactive:
        print(f"\nInactive channels to remove:")
        for ch in sorted(inactive):
            print(f"  - {ch}")

    print(f"\n{'='*60}")
    print("ACTIVE CHANNELS LIST (copy to src/news/telegram.py):")
    print(f"{'='*60}\n")
    print(generate_channels_code(active))

    # Also save to file
    output_file = os.path.join(os.path.dirname(__file__), "active_channels.txt")
    with open(output_file, "w") as f:
        f.write(f"# Active channels as of {datetime.now().isoformat()}\n")
        f.write(f"# {len(active)} active, {len(inactive)} inactive\n\n")
        f.write("ACTIVE:\n")
        for ch in sorted(active):
            f.write(f"  {ch}\n")
        f.write("\nINACTIVE:\n")
        for ch in sorted(inactive):
            f.write(f"  {ch}\n")

    print(f"\nResults saved to: {output_file}")


if __name__ == "__main__":
    asyncio.run(main())
