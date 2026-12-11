"""Gmail sender for the Operations tab's notepad (docs/OPERATIONS_TAB.md section 5).

It sends from **the developer's own Gmail account to itself**, with its own token
(``secrets/gmail_notes_token.json``, made by ``invoice-tracking auth gmail-notes``) and
only the ``gmail.send.self`` permission: Google lets it send to the signed-in account and
nobody else, so it can never email a family. It can't read mail. The business account's
token (reader, reminder sender) is never loaded here.

It takes no "to" argument: every note goes to the address it was built with
(``developer_email`` from ``notes.yaml``).

It calls Gmail's REST endpoint through ``google-auth``'s HTTP session rather than the
Google API client, because the desktop app sends notes from its window and doesn't
bundle that client (packaging/ spec).
"""

from __future__ import annotations

import base64
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from invoice_tracking.connectors.email.oauth import load_credentials

#: Sending notes: "send email to yourself" only (the same scope as reminders,
#: ``gmail_sender.GMAIL_SEND_SCOPES``, kept apart so the app needn't bundle that module).
GMAIL_NOTES_SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.send.self",)
#: Asked for at login only, so the login can check which account signed in (the ID
#: token's email). Not needed to send.
GMAIL_NOTES_LOGIN_SCOPES: tuple[str, ...] = (
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    *GMAIL_NOTES_SCOPES,
)
#: The command that (re)creates the notepad's token.
NOTES_LOGIN_COMMAND = "invoice-tracking auth gmail-notes"
#: Gmail API: send a message as the signed-in account.
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
#: Seconds to wait for Gmail before giving up (the note is kept for Retry).
TIMEOUT_SECONDS = 30


class GmailSendError(RuntimeError):
    """Gmail answered, but refused the message (``status`` is its HTTP status)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"Gmail refused the message (HTTP {status})")
        self.status = status


class GmailNotesSender:
    """Sends one note email to ``developer_email`` from that same account.

    ``session`` is an authorised HTTP session with a ``post`` method, injected by
    tests. ``send`` returns the Gmail message ID.
    """

    def __init__(
        self, *, token_path: Path, developer_email: str, session: Any | None = None
    ) -> None:
        self._token_path = token_path
        self._to = developer_email
        self._injected_session = session

    def send(self, subject: str, body: str) -> str:
        mime = EmailMessage()
        mime["To"] = self._to
        mime["Subject"] = subject
        mime.set_content(body)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")
        response = self._session().post(SEND_URL, json={"raw": raw}, timeout=TIMEOUT_SECONDS)
        if response.status_code >= 400:
            raise GmailSendError(response.status_code)
        return str(response.json()["id"])

    def _session(self) -> Any:
        if self._injected_session is not None:
            return self._injected_session
        from google.auth.transport.requests import AuthorizedSession

        credentials = load_credentials(
            self._token_path, GMAIL_NOTES_SCOPES, login_command=NOTES_LOGIN_COMMAND
        )
        return AuthorizedSession(credentials)  # type: ignore[no-untyped-call]
