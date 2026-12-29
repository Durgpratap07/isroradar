r"""Local helper to discover your private Telegram chat ID without exposing the bot token.

Usage:
    .\.venv\Scripts\python.exe scripts\get_chat_id.py
"""

from __future__ import annotations

import getpass
import re
import sys

import requests


def _redact(text: str, token: str) -> str:
    cleaned = re.sub(r"bot\d+:[A-Za-z0-9_\-]{20,}", "bot<REDACTED>", text)
    if token:
        cleaned = cleaned.replace(token, "<REDACTED>")
    return cleaned


def extract_private_chat_ids(payload: dict) -> list[int]:
    """Extract unique private chat IDs from Telegram getUpdates JSON."""
    seen: set[int] = set()
    ids: list[int] = []
    for update in payload.get("result") or []:
        if not isinstance(update, dict):
            continue
        for key in ("message", "edited_message", "my_chat_member"):
            msg = update.get(key)
            if not isinstance(msg, dict):
                continue
            chat = msg.get("chat")
            if isinstance(chat, dict) and chat.get("type") == "private":
                cid = chat.get("id")
                if isinstance(cid, int) and cid not in seen:
                    seen.add(cid)
                    ids.append(cid)
    return ids


def fetch_private_chat_ids(token: str, *, session: requests.Session | None = None) -> list[int]:
    http = session or requests.Session()
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    try:
        resp = http.get(url, params={"timeout": 0, "limit": 50}, timeout=(10, 15))
    except requests.RequestException as exc:
        raise RuntimeError(f"Network error contacting Telegram: {_redact(str(exc), token)}") from None

    if resp.status_code != 200:
        raise RuntimeError(f"Telegram returned HTTP {resp.status_code}. Check that your bot token is correct.")
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError("Telegram returned invalid JSON.") from None
    if not isinstance(data, dict) or data.get("ok") is not True:
        desc = _redact(str(data.get("description", "unknown error")), token) if isinstance(data, dict) else "unexpected body"
        raise RuntimeError(f"Telegram API error: {desc}")
    return extract_private_chat_ids(data)


def main() -> int:
    print("Paste your Telegram bot token from @BotFather (input is hidden):")
    token = getpass.getpass("Bot token: ").strip()
    if not token:
        print("No token entered. Exiting.", file=sys.stderr)
        return 2
    try:
        ids = fetch_private_chat_ids(token)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not ids:
        print(
            "No private messages found in getUpdates yet. "
            "Open your new bot in Telegram, press Start, send it a short message, and run this script again."
        )
        return 1

    print("Private chat ID(s) found:")
    for cid in ids:
        print(cid)
    print("\nStore the chat ID and bot token only in GitHub repository secrets (never in code or chat).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
