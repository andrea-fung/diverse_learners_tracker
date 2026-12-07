"""Offline ``EmailReader`` over saved ``.eml`` files (e.g. ``data/samples/emails``).

Used to check the parser against real sent emails without Gmail. It applies the same
privacy rule as ``GmailReader``: only To, Subject, the send time and attachment
**filenames** are kept. Bodies and attachment contents are never read into the
``RawEmail`` (decided Dec 2026), and Cc is not read.

The sample folder lives under the gitignored ``data/`` folder: real emails are never
committed or used as test fixtures.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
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

    def get_messages(self, message_ids: Iterable[str]) -> list[RawEmail]:
        wanted = set(message_ids)
        return [e for e in _all(self._folder) if e.message_id in wanted]


def _all(folder: Path) -> list[RawEmail]:
    return [read_eml(path) for path in sorted(folder.rglob("*.eml"))]


def read_eml(path: Path) -> RawEmail:
    """One ``.eml`` file as a ``RawEmail``: headers and attachment filenames only."""
    with path.open("rb") as fh:
        message = BytesParser(policy=policy.default).parse(fh)
    if not isinstance(message, EmailMessage):  # policy.default always builds one
        raise TypeError(f"{path.name} did not parse as an email message")
    date = message.get("Date")
    sent_at = parsedate_to_datetime(str(date)) if date else datetime.fromtimestamp(0, tz=UTC)
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    message_id = str(message.get("Message-ID") or "").strip() or path.stem
    return RawEmail(
        message_id=message_id,
        sent_at=sent_at.astimezone(UTC),
        to=tuple(a for _, a in getaddresses([str(v) for v in message.get_all("To", [])]) if a),
        subject=str(message.get("Subject") or ""),
        attachment_names=tuple(_filenames(message)),
    )


def _filenames(message: EmailMessage) -> Iterator[str]:
    for part in message.walk():
        name = (part.get_filename() or "").strip()
        if name:
            yield name
