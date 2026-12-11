"""Notes for the developer, from the Operations tab's notepad (docs/OPERATIONS_TAB.md
section 5).

A note is saved (``unsent_notes``) just before it's sent and deleted once Gmail accepts
it, so a row still there is a note that failed: the tab shows it with **Retry** until
it goes. Sent notes live only in the developer's Gmail.

Never logged: a note's text, its subject, or the developer's address. A log line says
only "note sent" or "note not sent" with the error's type.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Protocol

from invoice_tracking import __version__
from invoice_tracking.domain.households import normalize_email
from invoice_tracking.domain.models import UnsentNote
from invoice_tracking.logging_config import get_logger
from invoice_tracking.ports.repository import NoteStore
from invoice_tracking.settings import REPO_ROOT

log = get_logger(__name__)

#: Starts every note's subject, so the developer can find or filter notes in Gmail.
NOTE_SUBJECT_PREFIX = "[DL Tracker note]"
#: How much of the note's first line goes into the subject.
_SUBJECT_CHARS = 60


class NoteSender(Protocol):
    """Sends one note email to the developer (``GmailNotesSender``)."""

    def send(self, subject: str, body: str) -> str: ...


def notes_problem(developer_email: str | None, signed_in_account: str | None) -> str | None:
    """Why notes can't be sent yet (for ``config-check`` and the logs; the tab only
    says "ask the developer to set them up"), or None if they can."""
    if developer_email is None:
        return "no developer_email in notes.yaml"
    if signed_in_account is None:
        return "no notes sign-in: run `invoice-tracking auth gmail-notes`"
    if normalize_email(signed_in_account) != normalize_email(developer_email):
        return (
            "the notes sign-in is for another account than developer_email: run "
            "`invoice-tracking auth gmail-notes` again"
        )
    return None


def note_subject(text: str) -> str:
    """``[DL Tracker note] <first non-blank line, up to 60 characters>``."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if len(first) > _SUBJECT_CHARS:
        first = first[: _SUBJECT_CHARS - 1].rstrip() + "…"
    return f"{NOTE_SUBJECT_PREFIX} {first}"


def note_body(note: UnsentNote, version: str) -> str:
    """The note as typed, then a footer: when it was written and the app version."""
    written = note.written_at.astimezone()
    return (
        f"{note.text.strip()}\n\n"
        "--\n"
        f"Written in the DL Tracker Operations tab on {written:%a %d %b %Y, %H:%M}.\n"
        f"App version: {version}\n"
    )


def app_version(repo_root: Path = REPO_ROOT) -> str:
    """The package version, plus the git commit it was built from when the project
    folder is a git checkout (what ``make update`` pulled)."""
    commit = _git_commit(repo_root / ".git")
    return f"{__version__} ({commit[:7]})" if commit else __version__


def _git_commit(git_dir: Path) -> str | None:
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head or None
        ref = head[5:]
        loose = git_dir / ref
        if loose.is_file():
            return loose.read_text(encoding="utf-8").strip() or None
        for line in (git_dir / "packed-refs").read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


def send_note(
    store: NoteStore,
    sender: NoteSender,
    text: str,
    *,
    now: datetime,
    version: str | None = None,
) -> bool:
    """Save the note, send it, and forget it once sent. Returns True if sent; False if
    it failed (it stays in ``store`` with the reason, for **Retry**). Raises
    ``ValueError`` for a blank note."""
    if not text.strip():
        raise ValueError("Write something first.")
    note = UnsentNote(note_id=uuid.uuid4().hex, written_at=now, text=text.strip())
    store.add_unsent_note(note)
    return _send(store, sender, note, version or app_version())


def retry_note(
    store: NoteStore, sender: NoteSender, note_id: str, *, version: str | None = None
) -> bool:
    """Send a note that failed before. True if sent (and forgotten); False if it
    failed again, or if there is no such note (already sent)."""
    note = next((n for n in store.list_unsent_notes() if n.note_id == note_id), None)
    if note is None:
        return False
    return _send(store, sender, note, version or app_version())


def _send(store: NoteStore, sender: NoteSender, note: UnsentNote, version: str) -> bool:
    try:
        sender.send(note_subject(note.text), note_body(note, version))
    except Exception as exc:  # any failure: keep the note for Retry
        store.note_failed(note.note_id, failure_reason(exc))
        log.warning("note.not_sent", error=type(exc).__name__)
        return False
    store.delete_unsent_note(note.note_id)
    log.info("note.sent")
    return True


def failure_reason(exc: Exception) -> str:
    """Why sending failed, in plain words for the manager."""
    from invoice_tracking.connectors.email.oauth import GmailAuthError

    if isinstance(exc, GmailAuthError):
        return (
            "the developer's Gmail sign-in has expired or was removed; ask the developer "
            "to sign in again"
        )
    name = type(exc).__name__
    if isinstance(exc, (OSError, TimeoutError)) or name in {
        "TransportError",
        "ServerNotFoundError",
        "HttpLib2Error",
    }:
        return "the computer couldn't reach Gmail (check the internet connection)"
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        if status in (401, 403):
            return (
                f"Gmail refused it (error {status}): the developer's sign-in may no longer "
                "allow sending; ask the developer to sign in again"
            )
        return f"Gmail refused it (error {status}); try again later"
    return f"an unexpected problem ({name})"
