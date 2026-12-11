"""Reminders: turn overdue findings into emails to the manager, safely (docs/adr/0007).

Safety guarantees, all enforced by ``ReminderDispatcher`` (implemented now,
because they are foundations rather than features):

1. **Dry run by default.** Nothing is sent unless ``dry_run=False`` is passed
   explicitly (from ``INVOICE_TRACKING_DRY_RUN=false`` or ``remind --live``).
2. **Deduplicated.** A request whose ``dedupe_key`` already has a SENT reminder is
   skipped. The database also enforces "sent at most once" with a partial unique index.
3. **Every attempt logged.** DRY_RUN, SENT, FAILED and SKIPPED_DUPLICATE all go to
   ``reminder_log``, one row per request.
4. **One email per run** (decided Dec 2026): all new requests of a run go out together
   in a single summary email; each is still logged (and deduplicated) on its own, and
   they share the email's message ID.

Which findings warrant a reminder: ``requests_from_findings``. The email content is
built in ``notifications``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from typing import NoReturn, Protocol

from invoice_tracking.domain.enums import (
    InvoiceStatus,
    ReminderKind,
    ReminderOutcome,
)
from invoice_tracking.domain.models import OutgoingEmail, Reminder, ReminderRequest
from invoice_tracking.logging_config import get_logger
from invoice_tracking.ports import Clock, EmailSender, Repository
from invoice_tracking.services.reconciliation import ReconciliationReport

log = get_logger(__name__)

#: Builds the one summary email for a run's new requests (never empty). Injected so
#: the dispatcher stays content-agnostic.
ReminderRenderer = Callable[[Sequence[ReminderRequest]], OutgoingEmail]


class RefusingSender:
    """``EmailSender`` for dry runs: raises if anything tries to send."""

    def send(self, message: OutgoingEmail) -> NoReturn:
        raise RuntimeError("RefusingSender: sending is disabled (dry run)")


class SentReminders(Protocol):
    """The part of ``Repository`` needed to decide on repeat reminders."""

    def last_sent_reminder(self, dedupe_key: str) -> Reminder | None: ...


def requests_from_findings(
    report: ReconciliationReport,
    *,
    re_remind_after_days: int | None = None,
    sent: SentReminders | None = None,
    today: date | None = None,
) -> list[ReminderRequest]:
    """Which reminders are warranted, oldest due date first.

    - One request per OVERDUE invoice finding: ``subject_id`` is the student (student
      level) or the household (family level); ``student_ids`` and ``missing`` (the
      shortfall) say what the email is about. DUE (grace period), sent and late
      findings get none.
    - Staff pay gets **no** reminder: it's a running balance with no due date (decided
      10 Dec 2026). ``STAFF_NOT_PAID`` stays for reminders already logged.
    - Incomplete email checks get **no** reminder of their own: their gap is already
      an OVERDUE finding above.

    Repeats: with ``re_remind_after_days`` None (the default), each missed invoice gets
    one reminder ever (round 1; the dispatcher skips it once sent). With a number, a
    new round is requested once that many days have passed since the last round was
    sent; ``sent`` (the repository) and ``today`` are then required. A round that was
    never sent (dry run, failure) is requested again as the same round.
    """
    requests: list[ReminderRequest] = []
    for finding in report.invoice_findings:
        if finding.status is InvoiceStatus.OVERDUE:
            requests.append(
                ReminderRequest(
                    kind=ReminderKind.INVOICE_NOT_SENT,
                    subject_id=finding.subject_id,
                    due_on=finding.scheduled_on,
                    student_ids=finding.student_ids,
                    missing=finding.shortfall or None,
                )
            )
    requests.sort(key=lambda r: (r.due_on, r.kind.value, r.subject_id))
    if re_remind_after_days is None:
        return requests
    if sent is None or today is None:
        raise ValueError("re_remind_after_days needs the sent-reminder log and today")
    if re_remind_after_days < 1:
        raise ValueError("re_remind_after_days must be >= 1")
    due: list[ReminderRequest] = []
    for request in requests:
        next_round = _next_round(request, sent, today, timedelta(days=re_remind_after_days))
        if next_round is not None:
            due.append(request.model_copy(update={"round": next_round}))
    return due


def _next_round(
    request: ReminderRequest, sent: SentReminders, today: date, wait: timedelta
) -> int | None:
    """The round to request now, or None if the last one was sent too recently."""
    last_round, last = 0, None
    while True:
        candidate = request.model_copy(update={"round": last_round + 1})
        reminder = sent.last_sent_reminder(candidate.dedupe_key)
        if reminder is None:
            break
        last_round, last = last_round + 1, reminder
    if last is None:
        return 1
    if today - last.attempted_at.date() >= wait:
        return last_round + 1
    return None


def reminder_check_due(today: date, day_of_month: int | None, last_done_on: date | None) -> bool:
    """Whether ``invoice-tracking run`` checks for reminders today: on or after this
    month's ``day_of_month``, unless that was already done this month. ``None``: always."""
    if day_of_month is None:
        return True
    if today.day < day_of_month:
        return False
    return last_done_on is None or last_done_on < today.replace(day=day_of_month)


def next_reminder_check(today: date, day_of_month: int) -> date:
    """The next monthly reminder day after ``today`` (for messages)."""
    if today.day < day_of_month:
        return today.replace(day=day_of_month)
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return date(year, month, day_of_month)


class ReminderDispatcher:
    """Applies dedupe + dry-run, sends through the injected sender, logs every attempt.

    Inputs: repository, sender, renderer, clock and the ``dry_run`` flag.
    Output of ``dispatch``: the ``Reminder`` log entries written, in order.
    """

    def __init__(
        self,
        *,
        repository: Repository,
        sender: EmailSender,
        renderer: ReminderRenderer,
        clock: Clock,
        dry_run: bool = True,
    ) -> None:
        self._repo = repository
        self._sender = sender
        self._render = renderer
        self._clock = clock
        self._dry_run = dry_run

    @property
    def dry_run(self) -> bool:
        return self._dry_run

    def render(self, requests: Sequence[ReminderRequest]) -> OutgoingEmail:
        """The email these requests would be sent as (used for the CLI preview)."""
        return self._render(requests)

    def dispatch(self, requests: Iterable[ReminderRequest]) -> list[Reminder]:
        """Skip requests already sent; send the rest as one email (or a dry run).

        Output: one ``Reminder`` log entry per request, duplicates first, then the new
        ones with the email's outcome. Nothing new means no email at all.
        """
        unique = list({r.dedupe_key: r for r in requests}.values())
        duplicates = [r for r in unique if self._repo.last_sent_reminder(r.dedupe_key)]
        new = [r for r in unique if r not in duplicates]
        attempts = [self._log(r, ReminderOutcome.SKIPPED_DUPLICATE, None) for r in duplicates]
        if not new:
            return attempts
        outcome, message_id = self._send(self._render(new), len(new))
        attempts.extend(self._log(r, outcome, message_id) for r in new)
        return attempts

    def _send(self, message: OutgoingEmail, count: int) -> tuple[ReminderOutcome, str | None]:
        if self._dry_run:
            return ReminderOutcome.DRY_RUN, None
        try:
            return ReminderOutcome.SENT, self._sender.send(message)
        except Exception as exc:  # any provider failure is logged as FAILED, not fatal
            log.error("reminder.send_failed", reminders=count, error=type(exc).__name__)
            return ReminderOutcome.FAILED, None

    def _log(
        self, request: ReminderRequest, outcome: ReminderOutcome, message_id: str | None
    ) -> Reminder:
        reminder = Reminder(
            dedupe_key=request.dedupe_key,
            kind=request.kind,
            subject_id=request.subject_id,
            due_on=request.due_on,
            outcome=outcome,
            attempted_at=self._clock.now(),
            message_id=message_id,
        )
        self._repo.log_reminder(reminder)
        log.info(
            "reminder.attempt",
            kind=request.kind.value,
            subject_id=request.subject_id,
            due_on=request.due_on.isoformat(),
            outcome=outcome.value,
        )
        return reminder
