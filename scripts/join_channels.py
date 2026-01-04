#!/usr/bin/env python3
"""
Auto-join all Telegram channels from DEFAULT_CHANNELS list.

Uses the authenticated Telegram session to join channels programmatically.
Includes rate limiting to avoid FloodWait errors.
"""

import asyncio
import os
import sys

# Unbuffered output
os.environ['PYTHONUNBUFFERED'] = '1'

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.errors import FloodWaitError, ChannelPrivateError, UsernameNotOccupiedError, UserAlreadyParticipantError

from src.news.telegram import DEFAULT_CHANNELS


async def join_channels():
    """Join all channels from DEFAULT_CHANNELS."""

    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    session_string = os.environ.get("TELEGRAM_SESSION_STRING")

    if not api_id or not api_hash:
        print("Error: TELEGRAM_API_ID and TELEGRAM_API_HASH must be set")
        return

    # Use StringSession if available, otherwise file session
    if session_string:
        client = TelegramClient(StringSession(session_string), int(api_id), api_hash)
    else:
        client = TelegramClient("polytrader_telegram", int(api_id), api_hash)

    await client.start()

    if not await client.is_user_authorized():
        print("Error: Not authorized. Please authenticate first via the dashboard.")
        return

    print(f"\n{'='*60}")
    print(f"Joining {len(DEFAULT_CHANNELS)} channels...")
    print(f"This will take several minutes due to Telegram rate limits.")
    print(f"{'='*60}\n")

    joined = 0
    already_joined = 0
    failed = []

    for i, channel in enumerate(DEFAULT_CHANNELS):
        try:
            # Try to join the channel
            await client(JoinChannelRequest(channel))
            joined += 1
            print(f"[{i+1}/{len(DEFAULT_CHANNELS)}] ✓ Joined: {channel}")

            # Rate limiting: wait between joins
            await asyncio.sleep(3.0)  # 3 seconds between joins

            # Extra pause every 10 channels
            if (i + 1) % 10 == 0:
                print(f"    ... pausing for rate limit (joined {joined} so far)")
                await asyncio.sleep(5.0)

        except UserAlreadyParticipantError:
            already_joined += 1
            print(f"[{i+1}/{len(DEFAULT_CHANNELS)}] ○ Already joined: {channel}")

        except FloodWaitError as e:
            # Wait the FULL time Telegram requires (no cap)
            wait_time = e.seconds + 5  # Add 5s buffer
            print(f"[{i+1}/{len(DEFAULT_CHANNELS)}] ⏳ FloodWait: {wait_time}s for {channel}")
            await asyncio.sleep(wait_time)

            # Retry after waiting
            try:
                await client(JoinChannelRequest(channel))
                joined += 1
                print(f"    ✓ Retry succeeded: {channel}")
                await asyncio.sleep(5.0)  # Extra delay after FloodWait retry
            except UserAlreadyParticipantError:
                already_joined += 1
            except FloodWaitError as e2:
                # Hit another FloodWait, wait again
                print(f"    ⏳ Additional FloodWait: {e2.seconds}s")
                await asyncio.sleep(e2.seconds + 5)
                try:
                    await client(JoinChannelRequest(channel))
                    joined += 1
                    print(f"    ✓ Retry 2 succeeded: {channel}")
                except UserAlreadyParticipantError:
                    already_joined += 1
                except Exception:
                    failed.append((channel, "FloodWait x2"))
                    print(f"    ✗ Retry 2 failed: {channel}")
            except Exception as retry_e:
                failed.append((channel, str(retry_e)))
                print(f"    ✗ Retry failed: {channel}")

        except (ChannelPrivateError, UsernameNotOccupiedError) as e:
            failed.append((channel, type(e).__name__))
            print(f"[{i+1}/{len(DEFAULT_CHANNELS)}] ✗ Unavailable: {channel} ({type(e).__name__})")

        except Exception as e:
            failed.append((channel, str(e)))
            print(f"[{i+1}/{len(DEFAULT_CHANNELS)}] ✗ Error: {channel} - {type(e).__name__}")

    await client.disconnect()

    # Summary
    print(f"\n{'='*60}")
    print(f"SUMMARY:")
    print(f"  ✓ Newly joined: {joined}")
    print(f"  ○ Already member: {already_joined}")
    print(f"  ✗ Failed: {len(failed)}")
    print(f"  Total channels: {len(DEFAULT_CHANNELS)}")
    print(f"{'='*60}")

    if failed:
        print(f"\nFailed channels:")
        for ch, reason in failed:
            print(f"  - {ch}: {reason}")

    print(f"\nDone! Restart the dashboard and click 'Start' to connect with all joined channels.")


if __name__ == "__main__":
    asyncio.run(join_channels())
