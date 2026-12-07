from __future__ import annotations

import base64
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import pytest

from invoice_tracking.connectors.email.gmail_reader import (
    DEFAULT_SENT_QUERY,
    GMAIL_READ_SCOPES,
    GmailReader,
)
from invoice_tracking.connectors.email.gmail_sender import GMAIL_SEND_SCOPES, GmailSender
from invoice_tracking.domain.models import OutgoingEmail


def test_read_and_send_scopes_are_minimal_and_disjoint() -> None:
    assert GMAIL_READ_SCOPES == ("https://www.googleapis.com/auth/gmail.readonly",)
    assert GMAIL_SEND_SCOPES == ("https://www.googleapis.com/auth/gmail.send.self",)
    assert not set(GMAIL_READ_SCOPES) & set(GMAIL_SEND_SCOPES)


def test_reader_cannot_send_and_sender_cannot_read() -> None:
    assert not hasattr(GmailReader, "send")
    assert not hasattr(GmailSender, "list_sent_messages")


# ---- list_sent_messages against a fake Gmail service (fictional data, no network)

SINCE = datetime(2026, 11, 1, tzinfo=UTC)
NOV2_MS = int(datetime(2026, 11, 2, 9, 30, tzinfo=UTC).timestamp() * 1000)
NOV3_MS = int(datetime(2026, 11, 3, 8, 0, tzinfo=UTC).timestamp() * 1000)


def _message(message_id: str, ms: int, to: str, subject: str, parts: list[Any]) -> dict[str, Any]:
    return {
        "id": message_id,
        "threadId": f"thread-{message_id}",
        "internalDate": str(ms),
        "payload": {
            "mimeType": "multipart/mixed",
            "filename": "",
            "headers": [
                {"name": "To", "value": to},
                {"name": "Cc", "value": "manager@example.test"},
                {"name": "Subject", "value": subject},
                {"name": "From", "value": "manager@example.test"},
            ],
            "parts": parts,
        },
    }


def _pdf(name: str) -> dict[str, Any]:
    return {"mimeType": "application/pdf", "filename": name}


TEXT = {"mimeType": "text/plain", "filename": ""}

MESSAGES = {
    "m2": _message(
        "m2",
        NOV3_MS,
        "sample.household@family.example.test",
        "Statement",
        [TEXT],  # no attachments
    ),
    "m1": _message(
        "m1",
        NOV2_MS,
        '"Pat Example" <Parent.Example@family.example.test>, other@family.example.test',
        "October invoices",
        [
            TEXT,
            _pdf("Invoice to Alex_October 2026.pdf"),
            {  # a forwarded email nests its attachment two levels down
                "mimeType": "message/rfc822",
                "filename": "",
                "parts": [
                    {
                        "mimeType": "multipart/mixed",
                        "filename": "",
                        "parts": [
                            _pdf("Invoice to Jamie_October 2026.pdf"),
                        ],
                    }
                ],
            },
        ],
    ),
}


class _Request:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def execute(self) -> dict[str, Any]:
        return self._result


class _FakeMessages:
    """``users().messages()`` with two pages of search results."""

    def __init__(self) -> None:
        self.list_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []

    def list(self, **kwargs: Any) -> _Request:
        self.list_calls.append(kwargs)
        if kwargs.get("pageToken") is None:
            return _Request({"messages": [{"id": "m2"}], "nextPageToken": "page-2"})
        return _Request({"messages": [{"id": "m1"}, {"id": "m2"}]})  # m2 again: dedupe

    def get(self, **kwargs: Any) -> _Request:
        self.get_calls.append(kwargs)
        if kwargs["id"] not in MESSAGES:  # a deleted message: Gmail answers 404
            from googleapiclient.errors import HttpError
            from httplib2 import Response  # type: ignore[import-untyped]

            raise HttpError(Response({"status": 404}), b"Not Found")
        return _Request(MESSAGES[kwargs["id"]])


class _FakeService:
    def __init__(self) -> None:
        self.messages_api = _FakeMessages()

    def users(self) -> _FakeService:
        return self

    def messages(self) -> _FakeMessages:
        return self.messages_api


def _reader(tmp_path: Path) -> tuple[GmailReader, _FakeMessages]:
    service = _FakeService()
    reader = GmailReader(client_secrets_path=tmp_path, token_path=tmp_path, service=service)
    return reader, service.messages_api


def test_reader_follows_every_page_and_returns_each_message_once_oldest_first(
    tmp_path: Path,
) -> None:
    reader, api = _reader(tmp_path)
    emails = list(reader.list_sent_messages(SINCE))
    assert [e.message_id for e in emails] == ["m1", "m2"]
    assert [c.get("pageToken") for c in api.list_calls] == [None, "page-2"]
    assert len(api.get_calls) == 2


def test_reader_searches_sent_mail_after_since(tmp_path: Path) -> None:
    reader, api = _reader(tmp_path)
    list(reader.list_sent_messages(SINCE))
    epoch = int(SINCE.timestamp())
    assert api.list_calls[0]["q"] == f"{DEFAULT_SENT_QUERY} after:{epoch}"
    list(reader.list_sent_messages(SINCE, query="in:sent filename:pdf"))
    assert api.list_calls[-1]["q"] == f"in:sent filename:pdf after:{epoch}"


def test_reader_maps_headers_and_nested_attachment_names(tmp_path: Path) -> None:
    reader, _ = _reader(tmp_path)
    first, second = reader.list_sent_messages(SINCE)
    assert first.thread_id == "thread-m1"
    assert first.sent_at == datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    assert first.to == ("Parent.Example@family.example.test", "other@family.example.test")
    assert first.subject == "October invoices"
    assert first.attachment_names == (
        "Invoice to Alex_October 2026.pdf",
        "Invoice to Jamie_October 2026.pdf",
    )
    assert second.attachment_names == ()


def test_reader_never_requests_bodies_and_ignores_cc(tmp_path: Path) -> None:
    reader, api = _reader(tmp_path)
    emails = list(reader.list_sent_messages(SINCE))
    for call in api.get_calls:
        assert "body" not in call["fields"]
        assert "snippet" not in call["fields"]
    assert all("manager@example.test" not in e.to for e in emails)  # Cc and From dropped
    assert not hasattr(emails[0], "body_text")


def test_reader_rejects_naive_since(tmp_path: Path) -> None:
    reader, _ = _reader(tmp_path)
    with pytest.raises(ValueError, match="timezone"):
        list(reader.list_sent_messages(datetime(2026, 11, 1)))


class _SendApi:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def users(self) -> _SendApi:
        return self

    def messages(self) -> _SendApi:
        return self

    def send(self, userId: str, body: dict[str, Any]) -> _Request:  # noqa: N803 (Gmail API name)
        assert userId == "me"
        self.bodies.append(body)
        return _Request({"id": "sent-123"})


def test_sender_sends(tmp_path: Path) -> None:
    api = _SendApi()
    sender = GmailSender(client_secrets_path=tmp_path, token_path=tmp_path, service=api)
    message_id = sender.send(
        OutgoingEmail(
            to="manager@example.test", subject="Invoice tracker: 1 overdue", body_text="b"
        )
    )
    assert message_id == "sent-123"
    (body,) = api.bodies
    mime = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(body["raw"]))
    assert mime["To"] == "manager@example.test"
    assert mime["Subject"] == "Invoice tracker: 1 overdue"
    assert mime.get_content().strip() == "b"
    assert mime["From"] is None  # Gmail fills in the signed-in account


def test_reader_fetches_messages_by_id_headers_only(tmp_path: Path) -> None:
    reader, api = _reader(tmp_path)
    emails = reader.get_messages(["m1", "gone", "m1"])
    assert [e.message_id for e in emails] == ["m1"]  # deleted one skipped, no duplicates
    assert emails[0].attachment_names == (
        "Invoice to Alex_October 2026.pdf",
        "Invoice to Jamie_October 2026.pdf",
    )
    assert all("body" not in call["fields"] for call in api.get_calls)
