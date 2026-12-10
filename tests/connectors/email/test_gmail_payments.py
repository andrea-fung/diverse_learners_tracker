"""GmailReader.list_payment_emails against a fake Gmail service (fictional data, no network)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from invoice_tracking.connectors.email.gmail_reader import GmailReader

SINCE = datetime(2026, 11, 1, tzinfo=UTC)
QUERY = "-in:sent from:payments.example.test"
NOV5_MS = int(datetime(2026, 11, 5, 14, 0, tzinfo=UTC).timestamp() * 1000)
NOV6_MS = int(datetime(2026, 11, 6, 9, 0, tzinfo=UTC).timestamp() * 1000)

FAMILY = {
    "id": "p1",
    "threadId": "t-p1",
    "internalDate": str(NOV6_MS),
    "payload": {
        "mimeType": "text/html",
        "filename": "",
        "headers": [
            {"name": "From", "value": '"PAT Q EXAMPLE" <notify@payments.example.test>'},
            {"name": "Reply-To", "value": "pat.example@family.example.test"},
            {"name": "To", "value": "manager@example.test"},
            {"name": "Subject", "value": "Interac e-Transfer: PAT Q EXAMPLE sent you $1,250.00"},
            {"name": "X-PaymentKey", "value": "KEY-FAMILY-1"},
            {"name": "X-MessageType", "value": "602"},
            {"name": "Cc", "value": "copy@example.test"},
        ],
    },
}
BANK = {
    "id": "p0",
    "threadId": "t-p0",
    "internalDate": str(NOV5_MS),
    "payload": {
        "mimeType": "text/html",
        "filename": "",
        "headers": [
            {"name": "From", "value": "Sample Credit Union <catch@payments.example.test>"},
            {"name": "Subject", "value": "Interac e-Transfer: Your $500.00 transfer to SAM TUTOR"},
        ],
    },
}
MESSAGES = {"p1": FAMILY, "p0": BANK}


class _Request:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def execute(self) -> dict[str, Any]:
        return self._result


class _Api:
    def __init__(self) -> None:
        self.list_calls: list[dict[str, Any]] = []
        self.get_calls: list[dict[str, Any]] = []

    def users(self) -> _Api:
        return self

    def messages(self) -> _Api:
        return self

    def list(self, **kwargs: Any) -> _Request:
        self.list_calls.append(kwargs)
        return _Request({"messages": [{"id": "p1"}, {"id": "p0"}]})

    def get(self, **kwargs: Any) -> _Request:
        self.get_calls.append(kwargs)
        return _Request(MESSAGES[kwargs["id"]])


def _reader(tmp_path: Path) -> tuple[GmailReader, _Api]:
    api = _Api()
    return GmailReader(client_secrets_path=tmp_path, token_path=tmp_path, service=api), api


def test_searches_with_the_payment_query_after_since(tmp_path: Path) -> None:
    reader, api = _reader(tmp_path)
    list(reader.list_payment_emails(SINCE, QUERY))
    assert api.list_calls[0]["q"] == f"{QUERY} after:{int(SINCE.timestamp())}"


def test_keeps_sender_reply_to_and_interac_headers_oldest_first(tmp_path: Path) -> None:
    reader, _ = _reader(tmp_path)
    bank, family = reader.list_payment_emails(SINCE, QUERY)
    assert family.sender_name == "PAT Q EXAMPLE"
    assert family.sender_address == "notify@payments.example.test"
    assert family.reply_to == ("pat.example@family.example.test",)
    assert family.payment_key == "KEY-FAMILY-1"
    assert family.message_type == "602"
    assert family.subject.endswith("$1,250.00")
    assert family.sent_at == datetime(2026, 11, 6, 9, 0, tzinfo=UTC)  # received: deposit date
    assert family.to == ()  # To isn't kept for payment emails
    assert bank.sender_name == "Sample Credit Union"
    assert bank.reply_to == ()
    assert bank.payment_key is None
    assert bank.message_type is None


def test_never_requests_bodies_and_drops_other_headers(tmp_path: Path) -> None:
    reader, api = _reader(tmp_path)
    emails = list(reader.list_payment_emails(SINCE, QUERY))
    for call in api.get_calls:
        assert "body" not in call["fields"]
        assert "snippet" not in call["fields"]
    assert all("copy@example.test" not in e.model_dump_json() for e in emails)  # Cc


def test_sent_mail_search_still_keeps_no_sender(tmp_path: Path) -> None:
    reader, _ = _reader(tmp_path)
    emails = list(reader.list_sent_messages(SINCE))
    assert all(e.sender_name == "" and e.payment_key is None for e in emails)
    assert emails[1].to == ("manager@example.test",)


def test_rejects_naive_since(tmp_path: Path) -> None:
    reader, _ = _reader(tmp_path)
    with pytest.raises(ValueError, match="timezone"):
        list(reader.list_payment_emails(datetime(2026, 11, 1), QUERY))
