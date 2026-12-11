"""Notes for the developer (docs/OPERATIONS_TAB.md section 5): kept only until sent."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from invoice_tracking.connectors.email.gmail_notes_sender import GmailSendError
from invoice_tracking.connectors.email.oauth import GmailAuthError
from invoice_tracking.services.notes import (
    app_version,
    failure_reason,
    note_subject,
    notes_problem,
    retry_note,
    send_note,
)
from tests.fakes import InMemoryRepository

NOW = datetime(2026, 12, 11, 22, 5, tzinfo=UTC)


class FakeSender:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> str:
        if self.fail is not None:
            raise self.fail
        self.sent.append((subject, body))
        return f"id-{len(self.sent)}"


def test_a_sent_note_leaves_nothing_behind() -> None:
    store, sender = InMemoryRepository(), FakeSender()
    text = "Aiden's family pays by e-transfer from January.\nPlease take them off."
    assert send_note(store, sender, f"  {text}\n", now=NOW, version="0.1.0 (abc1234)")
    ((subject, body),) = sender.sent
    assert subject == "[DL Tracker note] Aiden's family pays by e-transfer from January."
    assert body.startswith(text + "\n\n--\n")
    assert "Written in the DL Tracker Operations tab on" in body
    assert "App version: 0.1.0 (abc1234)" in body
    assert store.list_unsent_notes() == []


def test_a_failed_note_is_kept_with_its_reason_and_retry_sends_it() -> None:
    store = InMemoryRepository()
    assert not send_note(store, FakeSender(fail=OSError("offline")), "Hello", now=NOW)
    (note,) = store.list_unsent_notes()
    assert note.text == "Hello"
    assert note.last_error == "the computer couldn't reach Gmail (check the internet connection)"

    assert not retry_note(store, FakeSender(fail=GmailSendError(500)), note.note_id)
    error = store.list_unsent_notes()[0].last_error
    assert error == "Gmail refused it (error 500); try again later"

    sender = FakeSender()
    assert retry_note(store, sender, note.note_id, version="v")
    assert [s for s, _ in sender.sent] == ["[DL Tracker note] Hello"]
    assert store.list_unsent_notes() == []
    assert not retry_note(store, sender, note.note_id)  # already sent: nothing to do


def test_a_blank_note_is_refused() -> None:
    store = InMemoryRepository()
    with pytest.raises(ValueError, match="Write something"):
        send_note(store, FakeSender(), " \n ", now=NOW)
    assert store.list_unsent_notes() == []


def test_a_long_first_line_is_shortened_in_the_subject() -> None:
    subject = note_subject("\n\n" + "x" * 100 + "\nsecond line")
    assert subject == "[DL Tracker note] " + "x" * 59 + "…"


@pytest.mark.parametrize(
    ("exc", "words"),
    [
        (GmailAuthError("expired"), "sign-in has expired"),
        (GmailSendError(403), "ask the developer to sign in again"),
        (TimeoutError(), "couldn't reach Gmail"),
        (KeyError("id"), "an unexpected problem (KeyError)"),
    ],
)
def test_failure_reasons_are_plain_words(exc: Exception, words: str) -> None:
    assert words in failure_reason(exc)


def test_notes_problem_says_what_is_missing() -> None:
    assert notes_problem(None, None) == "no developer_email in notes.yaml"
    assert "auth gmail-notes" in (notes_problem("dev@example.test", None) or "")
    assert "another account" in (notes_problem("dev@example.test", "other@example.test") or "")
    assert notes_problem("dev@example.test", "Dev@Example.test") is None


def test_app_version_adds_the_git_commit(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text("3b6f5721234567\n")
    assert app_version(tmp_path).endswith("(3b6f572)")
    assert "(" not in app_version(tmp_path / "no-checkout")
