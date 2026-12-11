from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from invoice_tracking import cli
from invoice_tracking.cli import app
from invoice_tracking.connectors.email.oauth import GmailAuthError
from invoice_tracking.domain.enums import Source
from invoice_tracking.domain.models import OutgoingEmail, RawEmail, SourceRef, Student
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.notifications.templates import ReminderTemplates
from invoice_tracking.parsers.email_parser import EmailInvoiceParser
from invoice_tracking.services.reconciliation import ReconciliationService
from invoice_tracking.services.reminders import RefusingSender, ReminderDispatcher
from invoice_tracking.services.sync import SyncService
from invoice_tracking.settings import Settings, load_config
from invoice_tracking.storage.db import SCHEMA_VERSION, current_schema_version, make_engine
from invoice_tracking.storage.sqlite_repository import SqliteRepository
from tests.fakes import FakeClock, FakeEmailReader, FakeTutorBirdSource, InMemoryRepository

runner = CliRunner()


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config_dir: Path) -> Path:
    db = tmp_path / "cli.db"
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(db))
    monkeypatch.setenv("INVOICE_TRACKING_CONFIG_DIR", str(config_dir))
    return db


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_help_lists_every_stage() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("init-db", "config-check", "sync", "reconcile", "remind", "run", "dashboard"):
        assert command in _plain(result.output)


def test_init_db_creates_schema_idempotently(cli_env: Path) -> None:
    for _ in range(2):
        result = runner.invoke(app, ["init-db"])
        assert result.exit_code == 0, result.output
    assert current_schema_version(make_engine(cli_env)) == SCHEMA_VERSION


def test_config_check_passes_with_example_config(cli_env: Path) -> None:
    result = runner.invoke(app, ["config-check"])
    assert result.exit_code == 0, result.output
    assert "Config OK" in result.output


def test_remind_is_dry_run_by_default(cli_env: Path) -> None:
    result = runner.invoke(app, ["remind"])
    assert "DRY RUN" in result.output


def test_remind_before_any_sync_says_what_to_do(cli_env: Path) -> None:
    result = runner.invoke(app, ["remind"])
    assert result.exit_code == 1
    assert "Run `invoice-tracking sync` and `invoice-tracking reconcile` first" in _plain(
        result.output
    )


def test_live_remind_needs_the_manager_address(cli_env: Path) -> None:
    result = runner.invoke(app, ["remind", "--live"])
    assert result.exit_code == 2
    assert "INVOICE_TRACKING_MANAGER_EMAIL" in _plain(result.output)


def test_live_remind_without_a_gmail_login_says_how_to_log_in(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_MANAGER_EMAIL", "manager@example.test")
    result = runner.invoke(app, ["remind", "--live"])
    assert result.exit_code == 2
    assert "invoice-tracking auth gmail" in _plain(result.output)


def test_live_remind_refuses_a_manager_address_other_than_the_account(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gmail.send.self only sends to the signed-in account: stop before sending."""
    monkeypatch.setenv("INVOICE_TRACKING_MANAGER_EMAIL", "someone.else@example.test")
    monkeypatch.setattr(cli, "_signed_in_account", lambda settings: "manager@example.test")
    result = runner.invoke(app, ["remind", "--live"])
    assert result.exit_code == 2
    output = _plain(result.output)
    assert "must be the Gmail account you signed in with" in output
    assert "nothing was sent or logged" in output


def test_test_email_sends_one_email_to_yourself(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[OutgoingEmail] = []
    monkeypatch.setenv("INVOICE_TRACKING_MANAGER_EMAIL", "Manager@Example.test")
    monkeypatch.setattr(cli, "_signed_in_account", lambda settings: "manager@example.test")

    def fake_send(self: object, message: OutgoingEmail) -> str:
        sent.append(message)
        return "id-1"

    monkeypatch.setattr(
        "invoice_tracking.connectors.email.gmail_sender.GmailSender.send", fake_send
    )
    result = runner.invoke(app, ["auth", "test-email"])
    assert result.exit_code == 0, result.output
    (email,) = sent
    assert email.to == "manager@example.test"
    assert email.subject == "Invoice tracker: test email"


def test_test_email_refuses_when_manager_address_differs(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_signed_in_account", lambda settings: "manager@example.test")
    result = runner.invoke(app, ["auth", "test-email"])
    assert result.exit_code == 2
    assert "INVOICE_TRACKING_MANAGER_EMAIL" in _plain(result.output)


def test_sync_without_zapier_settings_names_what_is_missing(cli_env: Path) -> None:
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 2
    output = _plain(result.output)
    assert "configuration error" in output
    for name in (
        "INVOICE_TRACKING_ZAPIER_CLIENT_ID",
        "INVOICE_TRACKING_ZAPIER_CLIENT_SECRET",
        "INVOICE_TRACKING_ZAPIER_TABLE_INVOICES",
        "INVOICE_TRACKING_ZAPIER_TABLE_STUDENTS",
    ):
        assert name in output


def _fake_service(
    settings: Settings, *, broken_email: bool = False, repo: InMemoryRepository | None = None
) -> SyncService:
    """The real SyncService over fakes and the in-memory repository (fictional data)."""
    config = load_config(settings)
    matcher = FuzzyMatcher(config.matching)

    class _Reader(FakeEmailReader):
        def list_sent_messages(
            self, since: datetime, query: str | None = None
        ) -> Iterable[RawEmail]:
            if broken_email:
                raise GmailAuthError("No Gmail token. Run: invoice-tracking auth gmail")
            return super().list_sent_messages(since, query)

    return SyncService(
        tutorbird=FakeTutorBirdSource.from_fixtures(),
        email_reader=_Reader(FakeEmailReader.from_fixtures().messages),
        calendar=None,
        repository=repo if repo is not None else InMemoryRepository(),
        email_parser=EmailInvoiceParser(config.matching.email, matcher),
        staff_roster=config.staff_roster(),
        calendar_names=settings.calendar_names,
        clock=FakeClock(),
    )


def test_sync_prints_counts_only_and_exits_zero(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_build_sync_service", lambda: _fake_service(settings))
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 0, result.output
    output = _plain(result.output)
    assert "students" in output
    assert "4 new" in output
    assert "invoice emails" in output
    assert "review items           2 added, 0 closed" in output
    assert "calendar               skipped (not configured)" in output
    assert "Sync OK." in output
    for personal in ("Alex", "Example", "@", "Invoice to"):  # never record values
        assert personal not in output


def test_sync_failure_exits_one_and_explains(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli, "_build_sync_service", lambda: _fake_service(settings, broken_email=True)
    )
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    output = _plain(result.output)
    assert "email" in output
    assert "FAILED: GmailAuthError" in output
    assert "invoice-tracking auth gmail" in output
    assert "last-sync time was not moved" in output


def test_run_stops_when_sync_fails(cli_env: Path) -> None:
    result = runner.invoke(app, ["run"])
    assert result.exit_code == 2  # missing Zapier settings: reconcile never starts
    assert "reconcile" not in _plain(result.output)


def _fake_reconcile(
    settings: Settings, repo: InMemoryRepository
) -> tuple[ReconciliationService, InMemoryRepository, InvoiceScheduleBook]:
    config = load_config(settings)
    schedules = config.invoice_schedules()  # the example file: TB-S-0001 is listed
    service = ReconciliationService(
        repository=repo, rules=config.rules, schedules=schedules, clock=FakeClock()
    )
    return service, repo, schedules


def test_run_goes_on_to_remind_after_sync_and_reconcile(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = InMemoryRepository()
    monkeypatch.setattr(cli, "_build_sync_service", lambda: _fake_service(settings, repo=repo))
    monkeypatch.setattr(cli, "_build_reconcile_service", lambda: _fake_reconcile(settings, repo))
    monkeypatch.setattr(cli, "_today", lambda: date(2026, 12, 8))  # the reminder day
    result = runner.invoke(app, ["run"])
    output = _plain(result.output)
    assert "Sync OK." in output
    assert "Reconcile OK." in output
    assert "remind: nothing to check yet" in output  # remind reached (empty real DB)
    # It couldn't check, so it isn't recorded: the next run tries again.
    reminders_db = SqliteRepository(make_engine(cli_env))
    assert reminders_db.get_reminder_check_on(dry_run=True) is None


def test_run_checks_reminders_only_once_a_month(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = InMemoryRepository()
    monkeypatch.setattr(cli, "_build_sync_service", lambda: _fake_service(settings, repo=repo))
    monkeypatch.setattr(cli, "_build_reconcile_service", lambda: _fake_reconcile(settings, repo))
    monkeypatch.setattr(cli, "_today", lambda: date(2026, 12, 7))
    output = _plain(runner.invoke(app, ["run"]).output)
    assert "Reconcile OK." in output
    assert "remind: skipped" in output
    assert "next check 08 Dec 2026" in output
    assert "nothing to check yet" not in output

    # Already checked this month (dry run): the 9th skips too, until 8 Jan.
    SqliteRepository(make_engine(cli_env)).set_reminder_check_on(date(2026, 12, 8), dry_run=True)
    monkeypatch.setattr(cli, "_today", lambda: date(2026, 12, 9))
    output = _plain(runner.invoke(app, ["run"]).output)
    assert "next check 08 Jan 2027" in output
    assert "nothing to check yet" not in output


# ---- reconcile


def test_reconcile_before_any_sync_says_what_to_do(cli_env: Path) -> None:
    result = runner.invoke(app, ["reconcile"])
    assert result.exit_code == 1
    assert "Run `invoice-tracking sync` first" in _plain(result.output)


def test_reconcile_prints_counts_only(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = InMemoryRepository()
    _fake_service(settings, repo=repo).run()  # store the fictional fixtures
    monkeypatch.setattr(cli, "_build_reconcile_service", lambda: _fake_reconcile(settings, repo))
    result = runner.invoke(app, ["reconcile"])
    assert result.exit_code == 0, result.output
    output = _plain(result.output)
    for label in ("due dates checked", "sent on time", "sent late", "due", "overdue"):
        assert label in output
    assert "short emails" in output
    assert "Reconcile OK." in output
    assert "warning" not in output  # every schedule entry names a known student
    assert len(repo.list_invoice_findings()) > 0  # saved
    for personal in ("Alex", "Example", "@", "fam-"):  # never record values or IDs
        assert personal not in output


def test_reconcile_warns_about_schedule_entries_for_unknown_students(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = InMemoryRepository()
    repo.upsert_students(
        [
            Student(
                student_id="someone-else",
                display_name="Someone Else",
                source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id="x"),
            )
        ]
    )
    monkeypatch.setattr(cli, "_build_reconcile_service", lambda: _fake_reconcile(settings, repo))
    result = runner.invoke(app, ["reconcile"])
    assert result.exit_code == 0, result.output
    assert "warning: 1 of 1 entries in config/invoice_schedules.yaml" in _plain(result.output)


# ---- remind (dry run) over the in-memory store


def _fake_reminders(settings: Settings, repo: InMemoryRepository):  # type: ignore[no-untyped-def]
    config = load_config(settings)
    report = ReconciliationService(
        repository=repo, rules=config.rules, schedules=config.invoice_schedules(), clock=FakeClock()
    ).run()
    renderer = ReminderTemplates.from_records(
        manager_email="manager@example.test",
        billing_month=config.rules.invoices.billing_month,
        students=list(repo.list_students()),
    )
    dispatcher = ReminderDispatcher(
        repository=repo, sender=RefusingSender(), renderer=renderer, clock=FakeClock()
    )
    return dispatcher, report, repo, config


@pytest.fixture
def remind_repo(
    cli_env: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> InMemoryRepository:
    repo = InMemoryRepository()
    _fake_service(settings, repo=repo).run()  # store the fictional fixtures
    monkeypatch.setattr(cli, "_build_reminders", lambda dry_run: _fake_reminders(settings, repo))
    return repo


def test_remind_dry_run_prints_counts_and_subject_only(remind_repo: InMemoryRepository) -> None:
    result = runner.invoke(app, ["remind"])
    assert result.exit_code == 0, result.output
    output = _plain(result.output)
    assert "overdue reminders" in output
    assert "email subject          Invoice tracker:" in output
    assert "DRY RUN: the email was not sent" in output
    for personal in ("Alex", "Example", "@family"):  # names only with --preview
        assert personal not in output
    assert {r.outcome.value for r in remind_repo.reminder_log} == {"dry_run"}


def test_remind_preview_shows_the_email(remind_repo: InMemoryRepository) -> None:
    result = runner.invoke(app, ["remind", "--preview"])
    assert result.exit_code == 0, result.output
    assert "--- preview (to manager@example.test) ---" in _plain(result.output)
    assert "Alex Example" in _plain(result.output)


def test_dry_runs_never_use_up_a_reminder(remind_repo: InMemoryRepository) -> None:
    runner.invoke(app, ["remind"])
    result = runner.invoke(app, ["remind"])
    assert "already sent before    0" in _plain(result.output)


def _notes_env(cli_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """notes.yaml naming the developer; the notes token in tmp_path."""
    from invoice_tracking.settings import get_settings

    config = Path(get_settings().config_dir)
    (config / "notes.yaml").write_text('developer_email: "dev@example.test"\n')
    token = tmp_path / "gmail_notes_token.json"
    monkeypatch.setenv("INVOICE_TRACKING_GMAIL_NOTES_TOKEN", str(token))
    get_settings.cache_clear()
    return token


class _NotesCredentials:
    def __init__(self, email: str) -> None:
        import base64
        import json

        claims = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode()
        self.id_token = f"e30.{claims.rstrip('=')}.sig"


def _fake_authorize(email: str):  # type: ignore[no-untyped-def]
    def authorize(*, client_secrets_path: Path, token_path: Path, scopes: object) -> object:
        token_path.write_text('{"token": "x", "refresh_token": "y"}')
        return _NotesCredentials(email)

    return authorize


def test_auth_gmail_notes_saves_the_developers_sign_in(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from invoice_tracking.connectors.email.oauth import token_account

    token = _notes_env(cli_env, monkeypatch, tmp_path)
    monkeypatch.setattr(
        "invoice_tracking.connectors.email.oauth.authorize", _fake_authorize("Dev@Example.test")
    )
    result = runner.invoke(app, ["auth", "gmail-notes"])
    assert result.exit_code == 0, result.output
    assert token_account(token) == "dev@example.test"
    check = runner.invoke(app, ["config-check"])
    assert "Notes for the developer: set up" in _plain(check.output)


def test_auth_gmail_notes_stops_for_another_account(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = _notes_env(cli_env, monkeypatch, tmp_path)
    monkeypatch.setattr(
        "invoice_tracking.connectors.email.oauth.authorize",
        _fake_authorize("manager@example.test"),
    )
    result = runner.invoke(app, ["auth", "gmail-notes"])
    assert result.exit_code == 2
    assert "not dev@example.test" in _plain(result.output)
    assert not token.exists()  # never keep a sign-in for the wrong account


def test_auth_gmail_notes_needs_the_address_first(cli_env: Path) -> None:
    result = runner.invoke(app, ["auth", "gmail-notes"])
    assert result.exit_code == 2
    assert "set developer_email" in _plain(result.output)


def test_config_check_warns_when_notes_are_not_set_up(cli_env: Path) -> None:
    result = runner.invoke(app, ["config-check"])
    assert result.exit_code == 0, result.output
    assert "notes for the developer can't be sent" in _plain(result.output)


def test_test_notes_sends_one_note(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from invoice_tracking.connectors.email.oauth import save_token_account

    token = _notes_env(cli_env, monkeypatch, tmp_path)
    token.write_text('{"token": "x"}')
    save_token_account(token, "dev@example.test")
    sent: list[str] = []

    def fake_send(self: object, subject: str, body: str) -> str:
        sent.append(subject)
        return "id"

    monkeypatch.setattr(
        "invoice_tracking.connectors.email.gmail_notes_sender.GmailNotesSender.send", fake_send
    )
    result = runner.invoke(app, ["auth", "test-notes"])
    assert result.exit_code == 0, result.output
    assert sent == ["[DL Tracker note] Test note"]
