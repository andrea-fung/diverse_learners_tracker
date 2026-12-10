"""Offline ``EmailReader`` over saved ``.eml`` files (e.g. ``data/samples/emails``).

Used to check the parser against real sent emails without Gmail. It applies the same
privacy rule as ``GmailReader``: only To, Subject, the send time and attachment
**filenames** are kept. Bodies and attachment contents are never read into the
``RawEmail`` (decided Dec 2026), and Cc is not read. For payment emails
(``list_payment_emails``, e.g. ``data/samples/etransfers``) it also keeps From, Reply-To
and Interac's X-PaymentKey and X-MessageType, as ``GmailReader`` does.

The sample folder lives under the gitignored ``data/`` folder: real emails are never
committed or used as test fixtures.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path

from invoice_tracking.domain.models import RawEmail


class EmlFolderReader:
    """``EmailReader`` over every ``*.eml`` file under ``folder`` (searched recursively).

    ``query`` is ignored (there is no search engine offline); ``since`` filters on the
    Date header. Output is sorted oldest first.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        emails = _all(self._folder)
        return sorted(
            (e for e in emails if e.sent_at >= since), key=lambda e: (e.sent_at, e.message_id)
        )

    def list_payment_emails(self, since: datetime, query: str) -> Iterable[RawEmail]:
        """Every email in the folder from ``since`` on, with the payment headers.
        ``query`` is ignored: the folder is expected to hold payment emails only."""
        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        emails = [read_eml(path, payment=True) for path in sorted(self._folder.rglob("*.eml"))]
        return sorted(
            (e for e in emails if e.sent_at >= since), key=lambda e: (e.sent_at, e.message_id)
        )

    def get_messages(self, message_ids: Iterable[str]) -> list[RawEmail]:
        wanted = set(message_ids)
        return [e for e in _all(self._folder) if e.message_id in wanted]


def _all(folder: Path) -> list[RawEmail]:
    return [read_eml(path) for path in sorted(folder.rglob("*.eml"))]


def read_eml(path: Path, *, payment: bool = False) -> RawEmail:
    """One ``.eml`` file as a ``RawEmail``: headers and attachment filenames only.

    ``payment=True`` also keeps the payment headers (From, Reply-To, X-PaymentKey,
    X-MessageType); otherwise they are left empty, as for sent invoice emails."""
    with path.open("rb") as fh:
        message = BytesParser(policy=policy.default).parse(fh)
    if not isinstance(message, EmailMessage):  # policy.default always builds one
        raise TypeError(f"{path.name} did not parse as an email message")
    date = message.get("Date")
    sent_at = parsedate_to_datetime(str(date)) if date else datetime.fromtimestamp(0, tz=UTC)
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    message_id = str(message.get("Message-ID") or "").strip() or path.stem

    def header(name: str) -> str:
        return str(message.get(name) or "").strip() if payment else ""

    sender_name, sender_address = parseaddr(header("From"))
    reply_to = getaddresses([str(v) for v in message.get_all("Reply-To", [])] if payment else [])
    return RawEmail(
        message_id=message_id,
        sent_at=sent_at.astimezone(UTC),
        to=tuple(a for _, a in getaddresses([str(v) for v in message.get_all("To", [])]) if a),
        subject=str(message.get("Subject") or ""),
        attachment_names=tuple(_filenames(message)),
        sender_name=sender_name.strip(),
        sender_address=sender_address.strip(),
        reply_to=tuple(a for _, a in reply_to if a),
        payment_key=header("X-PaymentKey") or None,
        message_type=header("X-MessageType") or None,
    )


def _filenames(message: EmailMessage) -> Iterator[str]:
    for part in message.walk():
        name = (part.get_filename() or "").strip()
        if name:
            yield name
