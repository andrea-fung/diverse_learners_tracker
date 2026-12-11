"""The notepad's Gmail sender and its sign-in (docs/OPERATIONS_TAB.md section 5.3).
Never calls Google."""

from __future__ import annotations

import base64
import email
import inspect
import json
import stat
from pathlib import Path
from typing import Any

import pytest

from invoice_tracking.connectors.email import gmail_notes_sender
from invoice_tracking.connectors.email.gmail_notes_sender import (
    GMAIL_NOTES_LOGIN_SCOPES,
    GMAIL_NOTES_SCOPES,
    SEND_URL,
    GmailNotesSender,
    GmailSendError,
)
from invoice_tracking.connectors.email.oauth import (
    email_from_id_token,
    save_token_account,
    token_account,
)


class _Response:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class _Session:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def post(self, url: str, *, json: dict[str, Any], timeout: int) -> _Response:
        self.posts.append((url, json))
        return _Response(self.status, {"id": "msg-1"})


def test_sends_to_the_developer_only(tmp_path: Path) -> None:
    session = _Session()
    sender = GmailNotesSender(
        token_path=tmp_path / "t.json", developer_email="dev@example.test", session=session
    )
    assert sender.send("[DL Tracker note] Hi", "Body") == "msg-1"
    ((url, payload),) = session.posts
    assert url == SEND_URL
    message = email.message_from_bytes(base64.urlsafe_b64decode(payload["raw"]))
    assert message["To"] == "dev@example.test"
    assert message["Subject"] == "[DL Tracker note] Hi"


def test_a_refusal_raises_with_the_status(tmp_path: Path) -> None:
    sender = GmailNotesSender(
        token_path=tmp_path / "t.json", developer_email="d@e.test", session=_Session(403)
    )
    with pytest.raises(GmailSendError) as caught:
        sender.send("s", "b")
    assert caught.value.status == 403


def test_send_self_only_no_read_and_no_to_argument() -> None:
    assert GMAIL_NOTES_SCOPES == ("https://www.googleapis.com/auth/gmail.send.self",)
    assert not any("readonly" in s or s.endswith("gmail.send") for s in GMAIL_NOTES_LOGIN_SCOPES)
    assert "to" not in inspect.signature(GmailNotesSender.send).parameters
    assert not [m for m in dir(GmailNotesSender) if m.startswith(("read", "list", "get"))]
    # never the business account's token or modules
    source = inspect.getsource(gmail_notes_sender)
    assert "gmail_token" not in source.replace("gmail_notes_token", "")
    assert "googleapiclient" not in source


def _id_token(claims: dict[str, Any]) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


def test_email_from_id_token() -> None:
    assert email_from_id_token(_id_token({"email": "Dev@Example.test"})) == "dev@example.test"
    assert email_from_id_token(_id_token({"sub": "1"})) is None
    assert email_from_id_token("not-a-token") is None
    assert email_from_id_token(None) is None


def test_the_token_remembers_its_account(tmp_path: Path) -> None:
    token = tmp_path / "gmail_notes_token.json"
    assert token_account(token) is None
    token.write_text('{"token": "x", "refresh_token": "y"}')
    save_token_account(token, "dev@example.test")
    assert token_account(token) == "dev@example.test"
    assert json.loads(token.read_text())["refresh_token"] == "y"  # noqa: S105 (fake)
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
