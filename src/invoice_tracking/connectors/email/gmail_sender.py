"""Gmail sender, used only for the reminder email to the manager (docs/adr/0010).

Scope: ``gmail.send.self`` ("Send email to yourself"): it can send only to the
signed-in account, so it can never email a family. It shares the one Gmail token with
the reader (``invoice-tracking auth gmail``). The reminder service decides *whether* to
send (dry run, dedupe); this class only sends.
"""

from __future__ import annotations

import base64
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from invoice_tracking.connectors.email.oauth import load_credentials
from invoice_tracking.domain.models import OutgoingEmail

#: The narrowest send scope: only to the signed-in account itself.
GMAIL_SEND_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.send.self",)


class GmailSender:
    """``EmailSender`` backed by the Gmail API.

    Inputs: the OAuth client secrets path and the Gmail token path (from ``Settings``);
    ``service`` is an already-built Gmail API client, injected by tests.
    Output of ``send``: the Gmail message ID.
    """

    def __init__(
        self, *, client_secrets_path: Path, token_path: Path, service: Any | None = None
    ) -> None:
        self._client_secrets_path = client_secrets_path
        self._token_path = token_path
        self._injected_service = service

    def send(self, message: OutgoingEmail) -> str:
        """Send a plain-text email; Gmail fills in From (the signed-in account)."""
        mime = EmailMessage()
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.body_text)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")
        sent = self._service().users().messages().send(userId="me", body={"raw": raw}).execute()
        return str(sent["id"])

    def _service(self) -> Any:
        if self._injected_service is not None:
            return self._injected_service
        from googleapiclient.discovery import build

        credentials = load_credentials(self._token_path, GMAIL_SEND_SCOPES)
        return build("gmail", "v1", credentials=credentials, cache_discovery=False)
