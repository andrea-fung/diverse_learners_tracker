"""Ports for email: reading and sending are separate capabilities (docs/adr/0010).

A component that only reads mail receives an ``EmailReader`` and cannot send.
Only the reminder service receives an ``EmailSender``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol, runtime_checkable

from invoice_tracking.domain.models import OutgoingEmail, RawEmail


@runtime_checkable
class EmailReader(Protocol):
    """Read-only access to the manager's mail: sent invoices and received payments."""

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        """Sent messages from ``since`` onward, optionally narrowed by a provider search query."""
        ...

    def list_payment_emails(self, since: datetime, query: str) -> Iterable[RawEmail]:
        """Received payment emails matching ``query`` from ``since`` onward, oldest first
        (docs/PAYMENTS.md section 3.2). Headers only, as for sent mail, plus From,
        Reply-To and Interac's X-PaymentKey and X-MessageType."""
        ...

    def get_messages(self, message_ids: Iterable[str]) -> list[RawEmail]:
        """These messages (headers and attachment filenames only), whatever their date;
        IDs that no longer exist are skipped. Used to fill in the details of emails
        under review that are older than the re-read window."""
        ...


@runtime_checkable
class EmailSender(Protocol):
    """Send-only access. Used exclusively by the reminder service."""

    def send(self, message: OutgoingEmail) -> str:
        """Send ``message`` and return the provider's message ID. Raises on failure."""
        ...
