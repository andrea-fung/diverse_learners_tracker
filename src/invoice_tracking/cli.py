"""Command-line entry point and composition root.

This is the only module that constructs connectors and wires them into services.
Each stage runs on its own::

    invoice-tracking init-db        # create/upgrade the SQLite schema
    invoice-tracking config-check   # validate every config file
    invoice-tracking sync           # pull TutorBird, Gmail and Calendar into the store
    invoice-tracking reconcile      # compute on-time / late / overdue findings
    invoice-tracking remind         # email the manager about overdue items (dry run by default)
    invoice-tracking run            # sync -> reconcile -> remind (what launchd runs every 5 days)
    invoice-tracking dashboard      # open the local tracker dashboard (in the browser)
    invoice-tracking desktop        # the same dashboard in its own window
    invoice-tracking auth gmail     # one-time Gmail login (read + send to yourself)
    invoice-tracking auth test-email  # send one test email to yourself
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
from pathlib import Path
from typing import Annotated

import typer

from invoice_tracking.dashboard.flags import STREAMLIT_FLAGS, as_cli_args
from invoice_tracking.domain.enums import InvoiceStatus, ReminderOutcome
from invoice_tracking.domain.models import Reminder, ReminderRequest
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.home import MigrationError, describe_home, migrate_home, update_rules
from invoice_tracking.logging_config import configure_logging, get_logger
from invoice_tracking.ports import EmailSender, Repository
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
            f"{len(roster)} staff, staff pay period {config.rules.staff_payments.pay_period}, "
            f"dry_run={config.settings.dry_run}."
        )

    _stage("config-check", body)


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
}


def _build_sync_service() -> SyncService:
    """Wire the real connectors from settings (the composition root for ``sync``).

    The calendar is not configured yet (the staff side isn't built), so it is passed
    as ``None`` and the sync skips it. Raises ``ConfigError`` naming any missing
    ``.env`` value. The database schema is created if needed (``init_db`` is
    idempotent).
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
            ),
            client_id=settings.zapier_client_id,
            client_secret=settings.zapier_client_secret,
            currency=config.rules.currency,
        ),
        email_reader=GmailReader(
            client_secrets_path=settings.gmail_client_secrets,
            token_path=settings.gmail_token,
        ),
        calendar=None,  # TODO(task: calendar): EventKitCalendarSource once built
        repository=SqliteRepository(engine),
        email_parser=EmailInvoiceParser(
            config.matching.email,
            matcher,
            own_addresses=[settings.manager_email] if settings.manager_email else [],
        ),
        calendar_parser=None,
        staff_roster=config.staff_roster(),
        calendar_names=settings.calendar_names,
        clock=SystemClock(),
    )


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
    typer.echo("sync: reading TutorBird (Zapier) and sent Gmail...")
    report = service.run()
    _print_sync_report(report)
    if not report.ok:
        typer.secho(
            "Sync finished with errors; the last-sync time was not moved, so the next run "
            "re-reads this period.",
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
        repository=repository, rules=config.rules, schedules=schedules, clock=SystemClock()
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
        staff_findings=tuple(repository.list_staff_payment_findings()),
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
    """Email the manager about overdue invoices/staff payments. Dry run unless told otherwise."""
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
    _stage("remind", lambda: _remind(dry_run))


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


if __name__ == "__main__":
    app()
