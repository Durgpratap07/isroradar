"""Tests for scripts/get_chat_id.py private chat extraction and token redaction."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from scripts.get_chat_id import extract_private_chat_ids, fetch_private_chat_ids


def test_extract_private_chat_ids_filters_groups_and_dedups():
    payload = {
        "ok": True,
        "result": [
            {"message": {"chat": {"id": -100555, "type": "supergroup"}}},
            {"message": {"chat": {"id": 123456, "type": "private"}}},
            {"edited_message": {"chat": {"id": 123456, "type": "private"}}},
            {"channel_post": {"chat": {"id": -100999, "type": "channel"}}},
            {"message": {"chat": {"id": 789012, "type": "private"}}},
        ],
    }
    assert extract_private_chat_ids(payload) == [123456, 789012]


def test_fetch_private_chat_ids_empty_and_redacts_token_on_error():
    sess = MagicMock(spec=requests.Session)
    ok_empty = MagicMock()
    ok_empty.status_code = 200
    ok_empty.json.return_value = {"ok": True, "result": []}
    sess.get.return_value = ok_empty
    assert fetch_private_chat_ids("123:SECRET_TOKEN_VALUE_LONG_ENOUGH_1234", session=sess) == []

    tok = "123456789:ABCDEFGHijklmnopqrstuvwxyz_SECRET1"
    sess.get.side_effect = requests.ConnectionError(f"failed https://api.telegram.org/bot{tok}/getUpdates")
    with pytest.raises(RuntimeError) as exc_info:
        fetch_private_chat_ids(tok, session=sess)
    assert tok not in str(exc_info.value)
