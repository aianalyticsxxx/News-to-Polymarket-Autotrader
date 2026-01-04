#!/usr/bin/env python3
"""
Export Telegram session to StringSession format.

This avoids SQLite locking issues when running multiple processes.
Run this once, then add the output to your .env file.
"""

import asyncio
import os
import sys

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()


async def main():
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")

    if not api_id or not api_hash:
        print("Error: TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in .env")
        sys.exit(1)

    print("Creating Telegram session...")
    print("You may need to enter your phone number and verification code.\n")

    # Create client with StringSession (empty = new session)
    client = TelegramClient(StringSession(), int(api_id), api_hash)

    await client.start()

    # Export the session string
    session_string = client.session.save()

    print("\n" + "=" * 60)
    print("SUCCESS! Add this to your .env file:")
    print("=" * 60)
    print(f"\nTELEGRAM_SESSION_STRING={session_string}\n")
    print("=" * 60)

    # Also offer to append to .env
    env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
    if os.path.exists(env_path):
        response = input("\nAppend to .env automatically? (y/n): ").strip().lower()
        if response == "y":
            with open(env_path, "a") as f:
                f.write(f"\n# Telegram session string (auto-generated)\nTELEGRAM_SESSION_STRING={session_string}\n")
            print("✓ Added to .env")

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
