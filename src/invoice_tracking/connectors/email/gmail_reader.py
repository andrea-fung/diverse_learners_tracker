"""Read-only Gmail connector: lists the manager's *sent* messages.

Scope: ``gmail.readonly``. This class has no way to send. It shares the one Gmail
token with the sender (docs/adr/0010).

One-time setup (see README): create an OAuth client of type "Desktop app" in Google
Cloud, save it as ``secrets/gmail_client_secret.json``, then run
``invoice-tracking auth gmail`` to create ``secrets/gmail_token.json`` (login and token
handling: ``oauth.py``).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from email.utils import getaddresses
from pathlib import Path
from typing import Any

from invoice_tracking.connectors.email.oauth import load_credentials
from invoice_tracking.domain.models import RawEmail

#: The narrowest scope that can read message content.
GMAIL_READ_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.readonly",)

#: Default Gmail search: only sent mail that looks invoice-related. Plain words match
#: anywhere Gmail indexes (subject, body, attachment names, sometimes attachment text),
#: so this is deliberately broad; the parser decides what is an invoice email. Kept
#: broad on purpose (decided Dec 2026).
DEFAULT_SENT_QUERY = "in:sent (invoice OR statement OR bill)"

#: Fields requested from ``messages.get``: top-level headers plus each part's filename,
#: nested a few levels (a forwarded email nests its attachments). No ``body`` field is
#: ever requested, so message text and attachment contents are never downloaded.
_PART = "filename,mimeType"
_MESSAGE_FIELDS = (
    "id,threadId,internalDate,"
    f"payload(headers,{_PART},parts({_PART},parts({_PART},parts({_PART},parts({_PART})))))"
)

#: Only these headers are kept. Cc is deliberately not read (decided Dec 2026).
_HEADERS = ("To", "Subject")


class GmailReader:
    """``EmailReader`` backed by the Gmail API.

    Inputs: OAuth client secrets path and the Gmail token path (from ``Settings``).
    Output: ``RawEmail`` models: headers (To, Subject, Date) and ``attachment_names``
    taken from the message parts' filenames. **The message body and attachment
    contents are never downloaded**: ``messages.get`` asks only for the fields in
    ``_MESSAGE_FIELDS``. Only To is read, not Cc (decided Dec 2026). Still only
    ``gmail.readonly``.

    ``service`` is an already-built Gmail API client, injected by tests; by default
    one is built from the saved read token.
    """

    def __init__(
        self, *, client_secrets_path: Path, token_path: Path, service: Any | None = None
    ) -> None:
        self._client_secrets_path = client_secrets_path
        self._token_path = token_path
        self._injected_service = service

    def list_sent_messages(self, since: datetime, query: str | None = None) -> Iterable[RawEmail]:
        """Sent messages matching ``query`` sent at or after ``since``, oldest first.

        ``since`` must be timezone-aware. Follows every page of search results, then
        fetches each message's headers and attachment filenames.
        """
        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        messages = self._service().users().messages()
        search = f"{query or DEFAULT_SENT_QUERY} after:{int(since.timestamp())}"
        ids: list[str] = []
        page_token: str | None = None
        while True:
            page = messages.list(
                userId="me", q=search, maxResults=500, pageToken=page_token
            ).execute()
            ids.extend(m["id"] for m in page.get("messages", []))
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        emails = [
            _to_raw_email(
                messages.get(
                    userId="me", id=message_id, format="full", fields=_MESSAGE_FIELDS
                ).execute()
            )
            for message_id in dict.fromkeys(ids)  # de-duplicate, keep order
        ]
        return sorted(
            (e for e in emails if e.sent_at >= since),
            key=lambda e: (e.sent_at, e.message_id),
        )

    def get_messages(self, message_ids: Iterable[str]) -> list[RawEmail]:
        """Fetch these messages by ID, with the same headers-only fields as
        ``list_sent_messages``. A message that was deleted (404) is skipped."""
        from googleapiclient.errors import HttpError

        messages = self._service().users().messages()
        found = []
        for message_id in dict.fromkeys(message_ids):
            try:
                message = messages.get(
                    userId="me", id=message_id, format="full", fields=_MESSAGE_FIELDS
                ).execute()
            except HttpError as exc:
                if getattr(exc.resp, "status", None) == 404:
                    continue
                raise
            found.append(_to_raw_email(message))
        return found

    def account_email(self) -> str:
        """The address of the account this token reads (proves the token works)."""
        profile = self._service().users().getProfile(userId="me").execute()
        return str(profile["emailAddress"])

    def _service(self) -> Any:
        """Gmail API client using the read-only token (refreshed if expired)."""
        if self._injected_service is not None:
            return self._injected_service
        from googleapiclient.discovery import build

        credentials = load_credentials(self._token_path, GMAIL_READ_SCOPES)
        return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def _to_raw_email(message: dict[str, Any]) -> RawEmail:
    """Map one ``messages.get`` response (``_MESSAGE_FIELDS`` only) to a ``RawEmail``."""
    payload = message.get("payload", {})
    headers = {
        h["name"].lower(): h.get("value", "")
        for h in payload.get("headers", [])
        if h.get("name", "").lower() in {name.lower() for name in _HEADERS}
    }
    return RawEmail(
        message_id=message["id"],
        thread_id=message.get("threadId"),
        # internalDate: when Gmail sent it, in ms since the epoch (more reliable than Date).
        sent_at=datetime.fromtimestamp(int(message["internalDate"]) / 1000, tz=UTC),
        to=tuple(address for _, address in getaddresses([headers.get("to", "")]) if address),
        subject=headers.get("subject", ""),
        attachment_names=tuple(_filenames(payload)),
    )


def _filenames(part: dict[str, Any]) -> Iterator[str]:
    """Every non-empty attachment filename in ``part`` and its sub-parts, in order."""
    name = (part.get("filename") or "").strip()
    if name:
        yield name
    for sub_part in part.get("parts", []):
        yield from _filenames(sub_part)
