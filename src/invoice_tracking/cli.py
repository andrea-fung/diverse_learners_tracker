"""Command-line entry point and composition root.

This is the only module that constructs connectors and wires them into services.
Each stage runs on its own::

    invoice-tracking init-db        # create/upgrade the SQLite schema
    invoice-tracking config-check   # validate every config file
    invoice-tracking lessons        # read the lessons calendar: hours per staff member
    invoice-tracking sync           # pull TutorBird, Gmail and Calendar into the store
    invoice-tracking reconcile      # compute on-time / late / overdue findings
    invoice-tracking remind         # email the manager about overdue items (dry run by default)
    invoice-tracking run            # sync -> reconcile -> remind (what launchd runs every day)
    invoice-tracking dashboard      # open the local tracker dashboard (in the browser)
    invoice-tracking desktop        # the same dashboard in its own window
    invoice-tracking auth gmail     # one-time Gmail login (read + send to yourself)
    invoice-tracking auth test-email  # send one test email to yourself
    invoice-tracking auth gmail-notes  # once: the developer's sign-in for the notepad
    invoice-tracking auth test-notes  # send one test note to the developer
    invoice-tracking home show      # where the database, config and secrets live
    invoice-tracking home migrate   # one-time: copy them from the project folder
    invoice-tracking home update-rules  # after a code update: the new default rules
"""

from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

import typer

from invoice_tracking.dashboard.flags import STREAMLIT_FLAGS, as_cli_args
from invoice_tracking.domain.enums import InvoiceStatus, ReminderOutcome
from invoice_tracking.domain.models import Reminder, ReminderRequest
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.home import MigrationError, describe_home, migrate_home, update_rules
from invoice_tracking.logging_config import configure_logging, get_logger
from invoice_tracking.ports import CalendarSource, EmailSender, Repository
from invoice_tracking.services.reconciliation import ReconciliationReport, ReconciliationService
from invoice_tracking.services.reminders import (
    RefusingSender,
    ReminderDispatcher,
    requests_from_findings,
)
from invoice_tracking.services.sync import SyncReport, SyncService
from invoice_tracking.settings import (
    AppConfig,
    ConfigError,
    Settings,
    default_config_dir,
    get_settings,
    home_dir,
    load_config,
    seed_home,
    unmigrated_files,
    unmigrated_message,
)
from invoice_tracking.storage.db import init_db, make_engine

app = typer.Typer(
    name="invoice-tracking",
    help="Invoice and staff-payment tracker for a TutorBird-based tutoring business.",
    no_args_is_help=True,
    add_completion=False,
)
auth_app = typer.Typer(help="One-time Gmail login (read sent mail, send to yourself).")
app.add_typer(auth_app, name="auth")
home_app = typer.Typer(help="The data home: where the database, config and secrets live.")
app.add_typer(home_app, name="home")

log = get_logger(__name__)


def _settings() -> Settings:
    return get_settings()


#: Commands that still run while the data hasn't moved to the home (they move it).
_RUN_BEFORE_MIGRATION = frozenset({"home"})


@app.callback()
def _main(ctx: typer.Context) -> None:
    """Configure logging once for every command, and stop if the data hasn't moved to
    the home yet (rather than start a second, empty database there)."""
    settings = _settings()
    configure_logging(settings)
    if ctx.invoked_subcommand in _RUN_BEFORE_MIGRATION:
        return
    unmigrated = unmigrated_files(Path.cwd(), settings)
    if unmigrated:
        typer.secho(unmigrated_message(unmigrated), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)
    seed_home(home_dir(), default_config_dir())  # first run: folders + default config


def _stage(name: str, body: Callable[[], None]) -> None:
    """Run a stage, turning 'not built yet' and config errors into clear exit codes."""
    try:
        body()
    except NotImplementedError as exc:
        typer.secho(f"{name}: not implemented yet ({exc})", err=True, fg=typer.colors.YELLOW)
        raise typer.Exit(code=1) from None
    except ConfigError as exc:
        typer.secho(f"{name}: configuration error: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None


# --------------------------------------------------------------------------- setup


@app.command("init-db")
def init_db_command() -> None:
    """Create or upgrade the local SQLite database (idempotent)."""
    settings = _settings()
    version = init_db(make_engine(settings.db_path))
    log.info("db.initialised", schema_version=version)
    typer.echo(f"Database ready at {settings.db_path} (schema v{version}).")


@app.command("config-check")
def config_check() -> None:
    """Validate .env settings and every YAML file under config/."""

    def body() -> None:
        config = load_config(_settings())
        schedules = config.invoice_schedules()
        roster = config.staff_roster()
        typer.echo(
            "Config OK: "
            f"{len(schedules.students)} student schedules "
            f"(+ default {schedules.defaults.cadence}), "
            f"{len(roster)} staff (pay tracked as a running balance), "
            f"dry_run={config.settings.dry_run}."
        )
        _check_staff(config)
        _check_cash_families(config)
        _check_notes(config)

    _stage("config-check", body)


def _known_family_ids(config: AppConfig) -> set[str] | None:
    """TutorBird family IDs of the synced students; None before the first sync."""
    from invoice_tracking.storage.sqlite_repository import SqliteRepository

    if not config.settings.db_path.is_file():
        return None
    engine = make_engine(config.settings.db_path)
    init_db(engine)
    return {s.family_id for s in SqliteRepository(engine).list_students() if s.family_id}


def _check_cash_families(config: AppConfig) -> None:
    """Warn about a ``payment_method.yaml`` family ID that isn't a known family
    (docs/PAYMENTS.md section 7). Never fails."""
    cash = config.cash_families()
    typer.echo(f"  {len(cash)} families pay by cash or cheque (payment_method.yaml).")
    known = _known_family_ids(config) if cash else None
    for family_id in cash:
        if known is not None and family_id not in known:
            typer.secho(
                f"  warning: payment_method.yaml, {family_id}: not a known TutorBird "
                "family. Run `invoice-tracking families` to find the ID.",
                err=True,
                fg=typer.colors.YELLOW,
            )


def _check_notes(config: AppConfig) -> None:
    """Say whether the Operations tab's notepad can send (docs/OPERATIONS_TAB.md
    section 5). An invalid ``notes.yaml`` fails the check; notes not set up only
    warns."""
    from invoice_tracking.connectors.email.oauth import token_account
    from invoice_tracking.services.notes import notes_problem

    problem = notes_problem(
        config.developer_email(), token_account(config.settings.gmail_notes_token)
    )
    if problem is None:
        typer.echo("  Notes for the developer: set up (notes.yaml and the notes sign-in).")
    else:
        typer.secho(
            f"  warning: notes for the developer can't be sent: {problem}.",
            err=True,
            fg=typer.colors.YELLOW,
        )


@app.command("families")
def families_command() -> None:
    """List each family: TutorBird family IDs, parent and students (for
    payment_method.yaml). Names people: run it on your own Mac only."""

    def body() -> None:
        from invoice_tracking.domain.households import HouseholdIndex
        from invoice_tracking.storage.sqlite_repository import SqliteRepository

        config = load_config(_settings())
        engine = make_engine(config.settings.db_path)
        init_db(engine)
        students = list(SqliteRepository(engine).list_students())
        if not students:
            typer.echo("No students yet. Run `invoice-tracking sync` first.")
            return
        cash = set(config.cash_families())
        groups = HouseholdIndex.build(students).group(students)
        rows = []
        for members in groups.values():
            ids = sorted({s.family_id for s in members if s.family_id})
            parent = next((s.parent_contact_name for s in members if s.parent_contact_name), "")
            names = ", ".join(s.display_name for s in members)
            mark = "  (cash/cheque)" if cash.intersection(ids) else ""
            rows.append((parent or "(no parent name)", f"{' '.join(ids)}  {names}{mark}"))
        for parent, rest in sorted(rows, key=lambda r: r[0].casefold()):
            typer.echo(f"{parent}: {rest}")

    _stage("families", body)


def _check_staff(config: AppConfig) -> None:
    """Warnings about ``staff.yaml`` for the staff payment checks (docs/PAYMENTS.md
    section 5.3): no owner name, or a staff member with no wage. Never fails."""
    roster = config.staff_roster()
    if not config.owner_names():
        typer.secho(
            "  warning: staff.yaml has no owner_names, so lessons taught by the owner "
            "would be asked about as unknown staff. Add the owner's name as the "
            "calendar shows it.",
            err=True,
            fg=typer.colors.YELLOW,
        )
    for member in roster:
        if member.hourly_wage is None:
            typer.secho(
                f"  warning: staff.yaml, {member.staff_id}: no hourly_wage; their pay "
                "will show 'wage not set'.",
                err=True,
                fg=typer.colors.YELLOW,
            )


@app.command("lessons")
def lessons_command(
    days: Annotated[int, typer.Option(min=1, help="How many days back to read.")] = 14,
    show_unknown: Annotated[
        bool,
        typer.Option("--show-unknown", help="List the teacher names not found in staff.yaml."),
    ] = False,
) -> None:
    """Read the lessons calendar and show each staff member's lessons and hours.

    Nothing is saved: a check that the calendar is found and the lessons are read
    (docs/PAYMENTS.md section 5.3). Run it from Terminal: macOS gives calendar access
    to the app running the command.
    """

    def body() -> None:
        from collections import Counter
        from datetime import UTC, datetime

        from invoice_tracking.connectors.calendar.eventkit import (
            CalendarNotFoundError,
            EventKitCalendarSource,
        )
        from invoice_tracking.domain.lessons import (
            LessonStatus,
            StaffDirectory,
            place_lesson,
            read_lesson_title,
        )

        config = load_config(_settings())
        roster = config.staff_roster()
        directory = StaffDirectory(roster, config.owner_names())
        now = datetime.now(UTC)
        try:
            events = list(
                EventKitCalendarSource().list_events(
                    now - timedelta(days=days), now, config.settings.calendar_names
                )
            )
        except (PermissionError, CalendarNotFoundError) as exc:
            typer.secho(f"lessons: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=2) from None
        lessons = [lesson for e in events if (lesson := place_lesson(e, directory))]
        count = dict.fromkeys(LessonStatus, 0)
        for lesson in lessons:
            count[lesson.status] += 1
        typer.echo(
            f"Last {days} days: {len(events)} calendar events, {len(lessons)} lessons "
            f"({len(events) - len(lessons)} other events skipped)."
        )
        for member in roster:
            taught = [
                x
                for x in lessons
                if x.status is LessonStatus.STAFF and x.staff_id == member.staff_id
            ]
            hours = sum(x.minutes for x in taught) / 60
            typer.echo(f"  {member.name}: {len(taught)} lessons, {hours:.2f} hours")
        typer.echo(f"  The owner's lessons (not paid here): {count[LessonStatus.OWNER]}")
        typer.echo(
            f"  Absent (paid unless TutorBird says notice given): {count[LessonStatus.ABSENT]}"
        )
        unknown = count[LessonStatus.STAFF_UNKNOWN]
        no_staff = count[LessonStatus.NO_STAFF]
        if unknown or no_staff:
            typer.echo(
                f"  To review: {unknown} naming someone not in staff.yaml, {no_staff} "
                "naming no teacher."
            )
        if show_unknown and unknown:
            # The manager's own terminal only; never logged.
            names: Counter[str] = Counter()
            for lesson in lessons:
                title = read_lesson_title(lesson.event)
                if lesson.status is LessonStatus.STAFF_UNKNOWN and title and title.staff_name:
                    names[title.staff_name] += 1
            typer.echo("  Teacher names not found in staff.yaml (add as a name or an alias):")
            for name, n in names.most_common():
                typer.echo(f"    {name!r}: {n} lessons")
        elif unknown:
            typer.echo("  Run again with --show-unknown to see which names.")

    _stage("lessons", body)


# --------------------------------------------------------------------------- stages


#: Settings the sync can't run without, with the .env name to tell the user.
_SYNC_REQUIRED = {
    "zapier_client_id": "INVOICE_TRACKING_ZAPIER_CLIENT_ID",
    "zapier_client_secret": "INVOICE_TRACKING_ZAPIER_CLIENT_SECRET",
    "zapier_table_invoices": "INVOICE_TRACKING_ZAPIER_TABLE_INVOICES",
    "zapier_table_students": "INVOICE_TRACKING_ZAPIER_TABLE_STUDENTS",
}

#: Report lines, in pipeline order: result key -> label.
_SYNC_LABELS = {
    "staff": "staff",
    "students": "students",
    "invoices": "invoices",
    "student_invoices_sent": "student invoices sent",
    "invoice_sent_events": "invoice emails",
    "staff_payments": "staff payments",
    "family_payments": "family payments",
    "lessons": "lessons",
    "attendance": "attendance",
}


def _build_sync_service() -> SyncService:
    """Wire the real connectors from settings (the composition root for ``sync``).

    The lessons calendar is read through EventKit when ``INVOICE_TRACKING_CALENDAR_NAMES``
    is set and the ``calendar`` extra is installed; otherwise the sync skips it. Raises
    ``ConfigError`` naming any missing ``.env`` value. The database schema is created if
    needed (``init_db`` is idempotent).
    """
    from invoice_tracking.connectors.email.gmail_reader import GmailReader
    from invoice_tracking.connectors.tutorbird.zapier_tables import (
        ZapierTableIds,
        ZapierTablesSource,
    )
    from invoice_tracking.matching.matcher import FuzzyMatcher
    from invoice_tracking.parsers.email_parser import EmailInvoiceParser
    from invoice_tracking.ports.clock import SystemClock
    from invoice_tracking.storage.sqlite_repository import SqliteRepository

    config = load_config(_settings())
    settings = config.settings
    missing = [env for field, env in _SYNC_REQUIRED.items() if not getattr(settings, field)]
    if missing:
        raise ConfigError("missing in .env: " + ", ".join(missing))
    assert settings.zapier_client_id is not None  # checked above  # noqa: S101
    assert settings.zapier_client_secret is not None  # noqa: S101

    engine = make_engine(settings.db_path)
    init_db(engine)
    matcher = FuzzyMatcher(config.matching)
    return SyncService(
        tutorbird=ZapierTablesSource(
            bridge_dir=settings.zapier_bridge_dir,
            table_ids=ZapierTableIds(
                invoices=settings.zapier_table_invoices or "",
                students=settings.zapier_table_students or "",
                attendance=settings.zapier_table_attendance,
            ),
            client_id=settings.zapier_client_id,
            client_secret=settings.zapier_client_secret,
            currency=config.rules.currency,
        ),
        email_reader=GmailReader(
            client_secrets_path=settings.gmail_client_secrets,
            token_path=settings.gmail_token,
        ),
        calendar=_calendar_source(settings),
        repository=SqliteRepository(engine),
        email_parser=EmailInvoiceParser(
            config.matching.email,
            matcher,
            own_addresses=[settings.manager_email] if settings.manager_email else [],
        ),
        staff_roster=config.staff_roster(),
        owner_names=config.owner_names(),
        payment_rules=config.matching.payments,
        calendar_names=settings.calendar_names,
        clock=SystemClock(),
        # The first sync reads as far back as reconcile looks, plus the days an invoice
        # may be sent early, so the oldest due dates aren't missing their emails.
        first_sync_lookback=timedelta(
            days=config.rules.reconciliation.lookback_days + config.rules.invoices.early_days
        ),
    )


def _calendar_source(settings: Settings) -> CalendarSource | None:
    """The EventKit calendar reader, or None (sync skips the calendar) when no calendar
    is named or EventKit isn't installed (not macOS, or no ``calendar`` extra)."""
    if not settings.calendar_names or importlib.util.find_spec("EventKit") is None:
        return None
    from invoice_tracking.connectors.calendar.eventkit import EventKitCalendarSource

    return EventKitCalendarSource()


def _print_sync_report(report: SyncReport) -> None:
    """Counts only: never names, addresses or other record values."""
    for key, label in _SYNC_LABELS.items():
        result = report.results.get(key)
        if result is not None:
            parts = [
                f"{n} {word}"
                for n, word in (
                    (result.inserted, "new"),
                    (result.updated, "updated"),
                    (result.unchanged, "unchanged"),
                )
                if n
            ]
            typer.echo(f"  {label:<22} {', '.join(parts) or 'none'}")
    if report.payment_emails:
        counts = report.payment_emails
        typer.echo(
            f"  {'e-transfer emails':<22} {counts.get('staff', 0)} staff, "
            f"{counts.get('family', 0)} family, "
            f"{counts.get('neither', 0)} other"
        )
    typer.echo(
        f"  {'review items':<22} {report.review_items_added} added, "
        f"{report.review_items_closed} closed"
    )
    for name, reason in sorted(report.skipped.items()):
        typer.echo(f"  {name:<22} skipped ({reason})")
    for name, error in sorted(report.errors.items()):
        typer.secho(f"  {name:<22} FAILED: {error}", err=True, fg=typer.colors.RED)


def _sync() -> None:
    service = _build_sync_service()
    typer.echo("sync: reading TutorBird (Zapier), Gmail and the lessons calendar...")
    report = service.run()
    _print_sync_report(report)
    if not report.ok:
        typer.secho(
            "Sync finished with errors; unless only the calendar failed, the last-sync "
            "time was not moved, so the next run re-reads this period.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    typer.echo("Sync OK.")


def _build_reconcile_service() -> tuple[ReconciliationService, Repository, InvoiceScheduleBook]:
    """Wire reconcile from settings: the SQLite store, rules, schedules, system clock."""
    from invoice_tracking.ports.clock import SystemClock
    from invoice_tracking.storage.sqlite_repository import SqliteRepository

    config = load_config(_settings())
    engine = make_engine(config.settings.db_path)
    init_db(engine)
    repository = SqliteRepository(engine)
    schedules = config.invoice_schedules()
    service = ReconciliationService(
        repository=repository,
        rules=config.rules,
        schedules=schedules,
        clock=SystemClock(),
        staff_roster=config.staff_roster(),
        cash_families=config.cash_families(),
    )
    return service, repository, schedules


def _reconcile() -> None:
    service, repository, schedules = _build_reconcile_service()
    known = {s.student_id for s in repository.list_students()}
    if not known:
        typer.secho(
            "reconcile: no students in the database yet. Run `invoice-tracking sync` first.",
            err=True,
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(code=1)
    unknown = [sid for sid in schedules.students if sid not in known]
    if unknown:
        typer.secho(
            f"  warning: {len(unknown)} of {len(schedules.students)} entries in "
            "config/invoice_schedules.yaml name a student ID not in TutorBird; those "
            "students fall back to the default schedule. Use real TutorBird student IDs.",
            err=True,
            fg=typer.colors.YELLOW,
        )
    report = service.run()
    _print_reconcile_report(report)


def _print_reconcile_report(report: ReconciliationReport) -> None:
    """Counts only: never names or addresses."""
    findings = report.invoice_findings
    typer.echo(f"reconcile: {len(findings)} due dates checked")
    order = [
        InvoiceStatus.SENT_ON_TIME,
        InvoiceStatus.SENT_LATE,
        InvoiceStatus.DUE,
        InvoiceStatus.OVERDUE,
    ]
    for status in order:
        count = sum(f.status is status for f in findings)
        typer.echo(f"  {status.value.replace('_', ' '):<22} {count}")
    overdue = report.overdue_invoices
    if overdue:
        households = len({f.family_id for f in overdue})
        missing = sum(f.shortfall for f in overdue)
        typer.echo(f"  overdue invoices       {missing} missing, in {households} households")
    typer.echo(f"  short emails           {len(report.incomplete_emails)}")
    typer.echo("Reconcile OK. Findings saved; see the dashboard for details.")


def _build_reminders(
    dry_run: bool,
) -> tuple[ReminderDispatcher, ReconciliationReport, Repository, AppConfig]:
    """Wire reminders from settings: the saved findings, the summary-email template and
    a sender. A dry run uses ``RefusingSender``, so nothing can be sent by mistake; a live
    run needs the Gmail token and ``INVOICE_TRACKING_MANAGER_EMAIL`` set to the signed-in
    account (``gmail.send.self`` can only send to yourself)."""
    from invoice_tracking.connectors.email.gmail_sender import GmailSender
    from invoice_tracking.notifications.templates import ReminderTemplates
    from invoice_tracking.ports.clock import SystemClock
    from invoice_tracking.storage.sqlite_repository import SqliteRepository

    config = load_config(_settings())
    settings = config.settings
    if not dry_run and not settings.manager_email:
        raise ConfigError("missing in .env: INVOICE_TRACKING_MANAGER_EMAIL (who gets reminders)")
    if not dry_run and not _check_manager_email(settings, _live_account(settings)):
        raise ConfigError(
            "INVOICE_TRACKING_MANAGER_EMAIL must be the Gmail account you signed in with "
            "(gmail.send.self can only send to yourself); nothing was sent or logged"
        )
    engine = make_engine(settings.db_path)
    init_db(engine)
    repository = SqliteRepository(engine)
    report = ReconciliationReport(
        invoice_findings=tuple(repository.list_invoice_findings()),
        email_checks=tuple(repository.list_invoice_email_checks()),
    )
    renderer = ReminderTemplates.from_records(
        manager_email=settings.manager_email or "manager (not set)",
        billing_month=config.rules.invoices.billing_month,
        students=repository.list_students(),
        staff=repository.list_staff(),
    )
    sender: EmailSender = (
        RefusingSender()
        if dry_run
        else GmailSender(
            client_secrets_path=settings.gmail_client_secrets,
            token_path=settings.gmail_token,
        )
    )
    dispatcher = ReminderDispatcher(
        repository=repository,
        sender=sender,
        renderer=renderer,
        clock=SystemClock(),
        dry_run=dry_run,
    )
    return dispatcher, report, repository, config


def _remind(dry_run: bool, preview: bool = False) -> None:
    from invoice_tracking.ports.clock import SystemClock

    dispatcher, report, repository, config = _build_reminders(dry_run)
    if not repository.list_students():
        typer.secho(
            "remind: nothing to check yet. Run `invoice-tracking sync` and "
            "`invoice-tracking reconcile` first.",
            err=True,
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(code=1)
    repeat = config.rules.invoices.re_remind_after_days
    requests = requests_from_findings(
        report,
        re_remind_after_days=repeat,
        sent=repository if repeat else None,
        today=SystemClock().today() if repeat else None,
    )
    attempts = dispatcher.dispatch(requests)
    _print_remind_report(attempts, dispatcher, requests, preview=preview)
    if any(a.outcome is ReminderOutcome.FAILED for a in attempts):
        typer.secho(
            "The reminder email could not be sent; it will be retried on the next run.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)


def _print_remind_report(
    attempts: Sequence[Reminder],
    dispatcher: ReminderDispatcher,
    requests: Sequence[ReminderRequest],
    *,
    preview: bool,
) -> None:
    """Counts and the subject only (the subject holds counts, no names); ``--preview``
    adds the full email body, which names parents and students."""
    skipped = sum(a.outcome is ReminderOutcome.SKIPPED_DUPLICATE for a in attempts)
    new = [a for a in attempts if a.outcome is not ReminderOutcome.SKIPPED_DUPLICATE]
    typer.echo(f"  overdue reminders      {len(requests)}")
    typer.echo(f"  already sent before    {skipped}")
    typer.echo(f"  new in this run        {len(new)}")
    if not new:
        typer.echo("Nothing new to remind about; no email.")
        return
    sent_keys = {a.dedupe_key for a in new}
    email = dispatcher.render([r for r in requests if r.dedupe_key in sent_keys])
    typer.echo(f"  email subject          {email.subject}")
    outcome = new[0].outcome
    if outcome is ReminderOutcome.DRY_RUN:
        typer.echo("DRY RUN: the email was not sent. Use --live to send it.")
    elif outcome is ReminderOutcome.SENT:
        typer.echo("Reminder email sent.")
    if preview:
        typer.echo(f"\n--- preview (to {email.to}) ---\n{email.body_text}")


@app.command()
def sync() -> None:
    """Pull TutorBird (Zapier Tables), sent Gmail and Calendar notes into the store."""
    _stage("sync", _sync)


@app.command()
def reconcile() -> None:
    """Compare schedules and pay periods with the evidence and store the findings."""
    _stage("reconcile", _reconcile)


LiveOption = Annotated[
    bool,
    typer.Option(
        "--live",
        help="Actually send emails for this run. Without it, INVOICE_TRACKING_DRY_RUN decides "
        "(default: dry run).",
    ),
]


PreviewOption = Annotated[
    bool,
    typer.Option("--preview", help="Also print the full email (it names parents and students)."),
]


@app.command()
def remind(live: LiveOption = False, preview: PreviewOption = False) -> None:
    """Email the manager about overdue invoices now, whatever the day of the month. Dry
    run unless told otherwise."""
    dry_run = _settings().dry_run and not live
    typer.echo(
        f"remind: {'DRY RUN, nothing will be sent' if dry_run else 'LIVE, emails will be sent'}"
    )
    _stage("remind", lambda: _remind(dry_run, preview))


@app.command()
def run(live: LiveOption = False) -> None:
    """sync -> reconcile -> remind. Stops at the first failing stage."""
    dry_run = _settings().dry_run and not live
    _stage("sync", _sync)
    _stage("reconcile", _reconcile)
    _stage("remind", lambda: _monthly_remind(dry_run))


def _today() -> date:
    from invoice_tracking.ports.clock import SystemClock

    return SystemClock().today()


def _monthly_remind(dry_run: bool) -> None:
    """``run``'s remind stage: only on ``invoices.reminder_day_of_month`` (or the first
    run after it), once a month. A failed or impossible check isn't recorded, so the
    next run tries again."""
    from invoice_tracking.services.reminders import next_reminder_check, reminder_check_due
    from invoice_tracking.storage.sqlite_repository import SqliteRepository

    config = load_config(_settings())
    day = config.rules.invoices.reminder_day_of_month
    if day is None:
        _remind(dry_run)
        return
    engine = make_engine(config.settings.db_path)
    init_db(engine)
    repository = SqliteRepository(engine)
    today = _today()
    if not reminder_check_due(today, day, repository.get_reminder_check_on(dry_run=dry_run)):
        typer.echo(
            f"remind: skipped. Reminder emails go out once a month; next check "
            f"{next_reminder_check(today, day):%d %b %Y}. "
            "`invoice-tracking remind` checks now."
        )
        return
    _remind(dry_run)
    repository.set_reminder_check_on(today, dry_run=dry_run)


# --------------------------------------------------------------------------- home


@home_app.command("show")
def home_show() -> None:
    """Where the tracker keeps everything, and what is there (no file contents)."""
    settings = _settings()
    for entry in describe_home(settings):
        mark = "ok     " if entry.exists else "missing"
        typer.echo(f"{mark}  {entry.label:<24} {entry.path}")
    unmigrated = unmigrated_files(Path.cwd(), settings)
    if unmigrated:
        typer.secho(unmigrated_message(unmigrated), err=True, fg=typer.colors.YELLOW)


@home_app.command("migrate")
def home_migrate(
    source: Annotated[
        Path, typer.Option("--from", help="The project folder holding data/, config/, .env.")
    ] = Path(),
) -> None:
    """Copy the database, config, secrets and .env from the project folder into the
    home. Copies only: the originals stay. Refuses if the home already has a database."""
    try:
        report = migrate_home(
            source.resolve(), _settings(), defaults_dir=default_config_dir(), home=home_dir()
        )
    except (MigrationError, sqlite3.Error) as exc:
        typer.secho(f"Nothing moved: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    for path in report.copied:
        typer.echo(f"copied   {path}")
    for path in report.kept:
        typer.secho(f"kept     {path} (already there with different contents)", fg="yellow")
    for path in report.missing:
        typer.echo(f"absent   {path} (nothing to copy)")
    seed_home(home_dir(), default_config_dir())  # any config file still missing
    typer.secho(f"\nDone. The tracker now uses {home_dir()}.", fg=typer.colors.GREEN)
    typer.echo(
        "Check with `invoice-tracking home show` and open the dashboard. The originals "
        "in the project folder were not changed; archive them once you're happy."
    )


@home_app.command("update-rules")
def home_update_rules(
    check: Annotated[
        bool, typer.Option("--check", help="Only say what would change; write nothing.")
    ] = False,
) -> None:
    """Replace the home's rules.yaml and matching_rules.yaml with the project's current
    defaults, after a code update. Each file that changes is backed up first. Never
    touches staff.yaml, invoice_schedules.yaml, .env or the database."""
    result = update_rules(_settings().config_dir, default_config_dir(), check=check)
    would = "would " if check else ""
    for i, path in enumerate(result.updated):
        saved = f" (previous copy: {result.backups[i]})" if i < len(result.backups) else ""
        typer.secho(f"{would}update  {path}{saved}", fg=typer.colors.YELLOW)
    for path in result.added:
        typer.echo(f"{would}add     {path}")
    for path in result.unchanged:
        typer.echo(f"same        {path}")
    if not (result.updated or result.added):
        typer.secho("The rules are already up to date.", fg=typer.colors.GREEN)
    elif check:
        typer.echo("Run without --check to update them.")
    else:
        typer.secho("Rules updated. They apply from the next run.", fg=typer.colors.GREEN)


# --------------------------------------------------------------------------- dashboard


@app.command()
def dashboard(
    port: Annotated[int, typer.Option(help="Local port to serve on.")] = 8501,
) -> None:
    """Open the tracker dashboard at http://127.0.0.1:<port> (this Mac only)."""
    if importlib.util.find_spec("streamlit") is None:
        typer.secho('Streamlit is not installed: pip install -e ".[dashboard]"', err=True)
        raise typer.Exit(code=1)
    app_path = Path(__file__).parent / "dashboard" / "app.py"
    command = [
        sys.executable, "-m", "streamlit", "run", str(app_path),
        *as_cli_args({**STREAMLIT_FLAGS, "server.port": str(port)}),
    ]  # fmt: skip
    raise typer.Exit(code=subprocess.call(command))  # noqa: S603 (fixed argv, no shell)


@app.command()
def desktop() -> None:
    """Open the dashboard in its own window (the desktop app, run from the source)."""
    missing = [m for m in ("streamlit", "webview") if importlib.util.find_spec(m) is None]
    if missing:
        typer.secho('Not installed: pip install -e ".[dashboard,desktop]"', err=True)
        raise typer.Exit(code=1)
    from invoice_tracking.desktop.launcher import main as run_app

    raise typer.Exit(code=run_app())


# --------------------------------------------------------------------------- auth


def _gmail_scopes() -> tuple[str, ...]:
    from invoice_tracking.connectors.email.gmail_reader import GMAIL_READ_SCOPES
    from invoice_tracking.connectors.email.gmail_sender import GMAIL_SEND_SCOPES

    return GMAIL_READ_SCOPES + GMAIL_SEND_SCOPES


def _signed_in_account(settings: Settings) -> str:
    """The Gmail address the token belongs to (read with the read-only permission)."""
    from invoice_tracking.connectors.email.gmail_reader import GmailReader

    reader = GmailReader(
        client_secrets_path=settings.gmail_client_secrets, token_path=settings.gmail_token
    )
    return reader.account_email()


def _live_account(settings: Settings) -> str:
    """The signed-in account, with a Gmail login problem reported as a config error."""
    from invoice_tracking.connectors.email.oauth import GmailAuthError

    try:
        return _signed_in_account(settings)
    except GmailAuthError as exc:
        raise ConfigError(str(exc)) from None


def _check_manager_email(settings: Settings, account: str) -> bool:
    """``gmail.send.self`` can only send to the signed-in account, so reminders must be
    addressed to it. Prints a warning and returns False if they differ."""
    from invoice_tracking.domain.households import normalize_email

    if normalize_email(settings.manager_email) == normalize_email(account):
        return True
    typer.secho(
        "  warning: INVOICE_TRACKING_MANAGER_EMAIL in .env "
        + ("is not set" if not settings.manager_email else "is a different address")
        + f". Reminders can only be sent to the signed-in account ({account}); set "
        "INVOICE_TRACKING_MANAGER_EMAIL to it.",
        err=True,
        fg=typer.colors.YELLOW,
    )
    return False


@auth_app.command("gmail")
def auth_gmail() -> None:
    """One Gmail login: read sent mail (gmail.readonly) and send reminders to yourself
    (gmail.send.self). Saves one token."""
    from invoice_tracking.connectors.email.oauth import GmailAuthError, authorize

    settings = _settings()
    try:
        authorize(
            client_secrets_path=settings.gmail_client_secrets,
            token_path=settings.gmail_token,
            scopes=_gmail_scopes(),
        )
        account = _signed_in_account(settings)
    except GmailAuthError as exc:
        typer.secho(f"auth gmail: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    log.info("gmail.authorised")  # no address or token in logs
    typer.echo(
        f"Gmail access authorised for {account}: read sent mail, send email to yourself.\n"
        f"Token saved to {settings.gmail_token} (owner-only; never commit it)."
    )
    _check_manager_email(settings, account)
    typer.echo("Next: `invoice-tracking auth test-email` sends one test email to yourself.")


@auth_app.command("test-email")
def auth_test_email() -> None:
    """Send one short test email to yourself, to check that sending works."""
    from invoice_tracking.connectors.email.gmail_sender import GmailSender
    from invoice_tracking.connectors.email.oauth import GmailAuthError
    from invoice_tracking.domain.models import OutgoingEmail

    settings = _settings()
    try:
        account = _signed_in_account(settings)
        if not _check_manager_email(settings, account):
            raise typer.Exit(code=2)
        sender = GmailSender(
            client_secrets_path=settings.gmail_client_secrets, token_path=settings.gmail_token
        )
        sender.send(
            OutgoingEmail(
                to=account,
                subject="Invoice tracker: test email",
                body_text="This is a test from invoice-tracking. Sending works; "
                "reminders will arrive here.",
            )
        )
    except GmailAuthError as exc:
        typer.secho(f"auth test-email: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    typer.echo(f"Test email sent to {account}. Check that inbox.")


def _developer_email(settings: Settings) -> str:
    """``developer_email`` from ``notes.yaml``; exits with a message if not set."""
    from invoice_tracking.settings import load_developer_email

    try:
        address = load_developer_email(settings.config_dir / "notes.yaml", settings.manager_email)
    except ConfigError as exc:
        typer.secho(f"auth: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    if address is None:
        typer.secho(
            f"auth: set developer_email in {settings.config_dir / 'notes.yaml'} first "
            "(the developer's own Gmail address).",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)
    return address


@auth_app.command("gmail-notes")
def auth_gmail_notes() -> None:
    """Once, on the real tracker's Mac: the developer signs in with their own Google
    account so the Operations tab can email notes to them (gmail.send.self only: it can
    send to the developer's own address and nowhere else, and can't read mail)."""
    from invoice_tracking.connectors.email.gmail_notes_sender import GMAIL_NOTES_LOGIN_SCOPES
    from invoice_tracking.connectors.email.oauth import (
        GmailAuthError,
        authorize,
        email_from_id_token,
        save_token_account,
    )
    from invoice_tracking.domain.households import normalize_email

    settings = _settings()
    expected = _developer_email(settings)
    token = settings.gmail_notes_token
    typer.echo(f"Sign in as the developer ({expected}) in the browser that opens.")
    try:
        credentials = authorize(
            client_secrets_path=settings.gmail_client_secrets,
            token_path=token,
            scopes=GMAIL_NOTES_LOGIN_SCOPES,
        )
    except GmailAuthError as exc:
        typer.secho(f"auth gmail-notes: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    account = email_from_id_token(getattr(credentials, "id_token", None))
    if account is None or normalize_email(account) != normalize_email(expected):
        token.unlink(missing_ok=True)  # never keep a sign-in for the wrong account
        typer.secho(
            "auth gmail-notes: signed in as "
            + (account or "an account Google didn't name")
            + f", not {expected} (developer_email in notes.yaml). Nothing was saved; "
            "run it again and choose the developer's account.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)
    save_token_account(token, account)
    log.info("gmail_notes.authorised")  # no address or token in logs
    typer.echo(
        f"Notes sign-in saved for {account}: the Operations tab can now email notes to "
        f"that address (and only to it).\nToken saved to {token} (owner-only; never "
        "commit it).\nNext: `invoice-tracking auth test-notes` sends one test note."
    )


@auth_app.command("test-notes")
def auth_test_notes() -> None:
    """Send one short test note to the developer, to check the notepad works."""
    from invoice_tracking.connectors.email.gmail_notes_sender import GmailNotesSender
    from invoice_tracking.connectors.email.oauth import GmailAuthError, token_account
    from invoice_tracking.services.notes import NOTE_SUBJECT_PREFIX, notes_problem

    settings = _settings()
    address = _developer_email(settings)
    if problem := notes_problem(address, token_account(settings.gmail_notes_token)):
        typer.secho(f"auth test-notes: {problem}.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)
    sender = GmailNotesSender(token_path=settings.gmail_notes_token, developer_email=address)
    try:
        sender.send(
            f"{NOTE_SUBJECT_PREFIX} Test note",
            "This is a test from invoice-tracking. Notes from the Operations tab will "
            "arrive here.\n",
        )
    except GmailAuthError as exc:
        typer.secho(f"auth test-notes: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from None
    typer.echo(f"Test note sent to {address}. Check that inbox.")


if __name__ == "__main__":
    app()
