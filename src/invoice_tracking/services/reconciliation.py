"""Reconciliation: compare what *should* have happened with the evidence in the store.

Invoices are matched **per student first, then counted per family** (docs/adr/0014,
building on docs/adr/0013). TutorBird issues one invoice per student per billing month.
The Zapier Table only names the family, but the invoice attachments are named like
``"Invoice to <student>_<Month> <Year>.pdf"``, so most invoices can be tied to one
student and one billing month. Only attachments that don't name a known student fall
back to counting against the family.

**"Family" means household** (docs/adr/0015): students are grouped by shared family
email address, Parent Contact 1 name, or TutorBird family ID (``domain/households.py``,
``HouseholdIndex``), because TutorBird sometimes splits siblings into separate family
accounts. A household's ID is its smallest TutorBird family ID, so every ``family_id``
below (findings, email checks, evidence targets) is a household ID. Zapier invoices
carry a TutorBird family ID: map it with ``HouseholdIndex.by_family``.

For each family (household) F, over the lookback window:

0. Only **active** students count: ``Student.was_active_on(d)``. Start/inactive dates
   are normally blank, so the Status decides (Active counts, inactive doesn't).

   TODO(feature: cash families): families who pay by cash. Their invoice may be handed
   over in person or not emailed at all, so the email-based rules below would flag
   every due date as OVERDUE and send false reminders. Later feature:
   - mark a family as paying by cash: a list of family IDs in ``config/rules.yaml``
     (e.g. ``invoices.cash_families``), or a TutorBird field if one exists (check the
     students Table and the Zap);
   - decide what "invoice sent" means for them: excluded from invoice checks; or
     checked against TutorBird's own record (the invoices Table's ``Emailed`` flag or
     ``Create date``) instead of Gmail; or confirmed by the manager on the dashboard;
   - show them on the dashboard as "cash, not checked by email" rather than leaving
     them out silently.
1. ``family_due_dates`` expands every active sibling's schedule and groups by date:
   ``{due date: students due}``.
2. **Per student first** (``match_student_invoices``). Each due date ``d`` bills for
   ``billing_month_for(d)`` (config ``invoices.billing_month``; "previous": due Nov 1
   bills October). Student ``s`` is resolved for ``d`` if an accepted
   ``StudentInvoiceSent`` names ``s`` and that billing month, whenever it was sent.
   This credits multi-month emails ("Invoice for August and September") correctly,
   because each attachment names its own month. Status: ``SENT_ON_TIME`` if the first
   such attachment was sent on or before ``d``, else ``SENT_LATE``. One finding per
   student, ``level=STUDENT``.
   **One invoice per student per billing month** (decided Dec 2026): if a student
   has several due dates billing the same month (weekly, every n weeks), that month's
   invoice covers all of them, so a missing *second* invoice in a month isn't flagged.
   TODO(feature: several due dates per month): match the k-th due date in a month to
   the k-th attachment for that month (by send date). The code is commented out in
   ``match_student_invoices`` (search ``SEVERAL-DUE-DATES``).
3. **Family fallback** (``count_family_invoices``), only for students left unresolved
   by step 2. It credits the unnamed invoices (attachments that named no known student)
   of the family's accepted ``InvoiceSentEvent``, in this order:
   a. **Unnamed but with a month** (``unnamed_by_month``, e.g.
      ``"Invoice to Taylor_October 2026.pdf"`` with no student Taylor): count toward
      the due date(s) billing that month. Never toward another month.
   b. **No month at all**, in an email with known ``billing_months`` (from the subject
      or other filenames): fill the due dates billing those months that are still
      short after (a), oldest month first. "Invoices for August and September" with 4
      such invoices for 2 siblings completes both months; with 3, August is complete
      and September is 1 short. The October due date gets nothing from this email.
   c. **No month anywhere** (the email's ``billing_months`` is empty): count toward
      the due date whose window ``[d - early_days, next_d - early_days)`` it was sent
      in (``next_d`` = the family's next due date; windows never overlap). **Also put
      up for review** (decided Dec 2026): the sync adds a "months guessed from the send
      date" review item for every such email (``InvoiceSentEvent.months_unknown``), so
      the manager can confirm or correct it. Counting doesn't wait for the answer.
   Then, per remaining due date: ``found == 0`` means nothing ambiguous was credited,
   so the missing students are known exactly: one ``level=STUDENT`` finding each
   (``OVERDUE`` or ``DUE``). ``found > 0`` gives one ``level=FAMILY`` finding
   for the remaining students, ``expected`` = how many, status as in step 4. Extra
   invoices never carry over to a month they don't name.

   TODO(task: reconciliation/dashboard): confirm deduced months with the manager.
   In 3b and 3c the months are *deduced*: from the subject or other filenames (3b),
   or from the send date (3c), not from the invoice's own filename. **3c is done**
   (Dec 2026): the sync creates a "months guessed" review item and the manager ticks
   the months on the dashboard (``correct_invoice_months``). 3b still has no review
   item. The original plan, for 3b:
   - Review item asking: "This email to <family> had N invoices without a
     month. We counted them as: August 2, September 1. Is that right?" Show the
     subject and the attachment filenames, not the PDFs.
   - Correct -> record it, and stop asking about this email.
   - Wrong -> let the manager enter the real count per month. Save it as a manual
     correction on the email's ``InvoiceSentEvent`` (move those invoices into
     ``unnamed_by_month``, source ``MANUAL_REVIEW``), so the next sync can't overwrite
     it. Then re-run reconcile so ``invoice_findings`` and ``invoice_email_checks``
     reflect the corrected counts.
   - While a question is unanswered, keep using the deduced months so reminders
     still go out, but mark those findings "months unconfirmed" on the dashboard.
4. Status when counting: found >= expected -> ``SENT_ON_TIME`` if the first event is
   on or before ``d``, else ``SENT_LATE``; found < expected -> ``OVERDUE`` once
   ``today >= d + reminder_delay_days``, else ``DUE``.

5. **Each invoice email is complete** (``check_invoice_email``). For an email with
   known ``billing_months``: ``expected`` = for each month, the active students due on
   the date(s) billing it (``due_by_billing_month``), summed; that is *active students
   x months* when nobody started or left in between. ``found`` = its invoice
   attachments. If ``found < expected`` or a due (student, month) pair isn't named by
   any of its attachments, the ``InvoiceEmailCheck`` is incomplete and is shown on the
   dashboard. It sends no reminder of its own: the missing (student, month) is already
   OVERDUE from steps 2-4, so this only explains *which email* was short.
   **Only gaps that still need action are shown** (decided Dec 2026): after every
   email is counted, an incomplete email is kept only if a month it covers is still
   not fully sent, and its ``missing`` list is trimmed to what is still unresolved. A
   follow-up email that sends the forgotten invoice clears both emails.

Reminders then name the student ("Alex (Example Family): October invoice due 1 Nov not
sent") or, for family findings, the family and the students left
("Example Family (Alex, Jamie): 1 of 2 invoices due 1 Nov not sent").

TODO(task: reconciliation): an unnamed multi-month email whose subject names no month
is still credited only to the window it was sent in. Real samples (Nov 2026) all named
the student and month, so this is expected to be rare.

Staff: for each staff member and pay period, due = period_end +
``due_days_after_period_end``. Status comes from accepted staff-payment evidence in
``(period_end, ...]``, using the same on-time / late / overdue / not-yet-due logic.

The rules depend only on dates, never on how often the job runs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from invoice_tracking.domain.enums import BillingMonth, InvoiceMatchLevel, InvoiceStatus
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import (
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    StaffPaymentFinding,
    Student,
)
from invoice_tracking.domain.schedules import InvoiceScheduleBook, scheduled_dates
from invoice_tracking.ports import Clock, Repository
from invoice_tracking.settings import LatenessRules


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    """Findings from one reconcile run."""

    invoice_findings: tuple[InvoiceFinding, ...]
    staff_findings: tuple[StaffPaymentFinding, ...]
    email_checks: tuple[InvoiceEmailCheck, ...] = ()

    @property
    def overdue_invoices(self) -> tuple[InvoiceFinding, ...]:
        return tuple(f for f in self.invoice_findings if f.status is InvoiceStatus.OVERDUE)

    @property
    def incomplete_emails(self) -> tuple[InvoiceEmailCheck, ...]:
        return tuple(c for c in self.email_checks if not c.complete)


def billing_month_for(due: date, mode: BillingMonth) -> date:
    """First day of the month an invoice due on ``due`` bills for.

    >>> billing_month_for(date(2026, 11, 1), BillingMonth.PREVIOUS)
    datetime.date(2026, 10, 1)
    >>> billing_month_for(date(2026, 1, 16), BillingMonth.PREVIOUS)
    datetime.date(2025, 12, 1)
    """
    if mode is BillingMonth.SAME:
        return due.replace(day=1)
    if due.month == 1:
        return date(due.year - 1, 12, 1)
    return date(due.year, due.month - 1, 1)


def due_by_billing_month(
    due_dates: Mapping[date, Sequence[str]], mode: BillingMonth
) -> dict[date, tuple[str, ...]]:
    """Regroup ``family_due_dates`` output by the month each due date bills for.

    Output: ``{billing month: student IDs}``, ascending. Each student appears once per
    month, even with several due dates billing it (weekly, every n weeks): one invoice
    per student per billing month (decided Dec 2026).
    """
    grouped: dict[date, set[str]] = {}
    for due, students in sorted(due_dates.items()):
        grouped.setdefault(billing_month_for(due, mode), set()).update(students)
    return {month: tuple(sorted(ids)) for month, ids in sorted(grouped.items())}
    # SEVERAL-DUE-DATES (disabled Dec 2026, a later feature). Uncomment to restore:
    # a student due twice in one billing month appears once per due date, because two
    # invoices are expected.
    # grouped: dict[date, list[str]] = {}
    # for due, students in sorted(due_dates.items()):
    #     grouped.setdefault(billing_month_for(due, mode), []).extend(students)
    # return {month: tuple(sorted(ids)) for month, ids in grouped.items()}


def check_invoice_email(
    family_id: str,
    event: InvoiceSentEvent,
    named: Sequence[tuple[str, date]],
    due_by_month: Mapping[date, Sequence[str]],
) -> InvoiceEmailCheck | None:
    """Rule 5: does one invoice email carry active students x months invoices?

    Inputs: the email's family-level ``event``; ``named``, the ``(student_id, billing
    month)`` of its accepted ``StudentInvoiceSent`` items; ``due_by_month`` from
    ``due_by_billing_month`` for the family.
    Output: an ``InvoiceEmailCheck`` (``expected`` = sum of ``len(due_by_month[m])``
    over ``event.billing_months``; ``found`` = ``event.invoice_attachments``;
    ``missing`` = due pairs not in ``named``, only when the email has no unnamed
    attachments), or None when ``event.billing_months`` is empty.

    A month the email covers but nobody was due for (e.g. a student who had already
    left) adds 0 to ``expected``. With unnamed attachments, which student is missing
    can't be known, so the check is by count only and ``missing`` stays empty.
    """
    if not event.billing_months:
        return None
    due = {
        (student, month)
        for month in event.billing_months
        for student in due_by_month.get(month, ())
    }
    missing: tuple[tuple[str, date], ...] = ()
    if event.unnamed_invoice_count == 0:
        missing = tuple(sorted(due - set(named), key=lambda pair: (pair[1], pair[0])))
    return InvoiceEmailCheck(
        email_message_id=event.email_message_id,
        family_id=family_id,
        sent_on=event.sent_on,
        billing_months=event.billing_months,
        expected=len(due),
        found=event.invoice_attachments,
        missing=missing,
    )


def classify_invoice(
    scheduled_on: date,
    first_sent_on: date | None,
    complete: bool,
    today: date,
    reminder_delay_days: int,
) -> InvoiceStatus:
    """Status of one due date (rule 4 in the module docstring).

    ``complete`` is ``found >= expected``; ``first_sent_on`` is the earliest evidence
    (None if there was none).
    - complete -> ``SENT_ON_TIME`` if first sent on or before ``scheduled_on`` (an
      invoice sent a few days early counts), else ``SENT_LATE``;
    - not complete -> ``OVERDUE`` once ``today >= scheduled_on + reminder_delay_days``,
      else ``DUE``. Partly sent (some of the siblings' invoices) is still
      incomplete, so it becomes OVERDUE too.
    Raises ``ValueError`` for ``complete`` with no send date (it can't be complete
    without evidence) or a negative delay.
    """
    if reminder_delay_days < 0:
        raise ValueError("reminder_delay_days must be >= 0")
    if complete:
        if first_sent_on is None:
            raise ValueError("a complete due date needs the date it was first sent")
        if first_sent_on <= scheduled_on:
            return InvoiceStatus.SENT_ON_TIME
        return InvoiceStatus.SENT_LATE
    if today >= scheduled_on + timedelta(days=reminder_delay_days):
        return InvoiceStatus.OVERDUE
    return InvoiceStatus.DUE


def family_due_dates(
    siblings: Sequence[Student],
    schedules: InvoiceScheduleBook,
    start: date,
    end: date,
) -> dict[date, tuple[str, ...]]:
    """Rules 0-1: every due date in ``[start, end]`` for one family's active siblings.

    Inputs: the family's students, the schedule book and the window.
    Output: ``{due date: student IDs due}``, ascending by date, student IDs sorted. A
    date where no sibling was active is left out.

    ``siblings`` are one household's students (``HouseholdIndex.members``), not one
    TutorBird family ID: TutorBird can split siblings across family accounts
    (docs/adr/0015).
    """
    due: dict[date, list[str]] = {}
    for student in siblings:
        for day in scheduled_dates(schedules.schedule_for(student.student_id), start, end):
            if student.was_active_on(day):
                due.setdefault(day, []).append(student.student_id)
    return {day: tuple(sorted(ids)) for day, ids in sorted(due.items())}


def match_student_invoices(
    family_id: str,
    due_dates: Mapping[date, Sequence[str]],
    sent: Mapping[tuple[str, date], Sequence[date]],
    *,
    billing_month: BillingMonth,
) -> tuple[list[InvoiceFinding], dict[date, tuple[str, ...]]]:
    """Rule 2: resolve each (due date, student) from attachments naming the student.

    Inputs: the output of ``family_due_dates``; ``sent``,
    ``{(student_id, billing month): [sent_on, ...]}`` from the accepted
    ``StudentInvoiceSent`` evidence; the ``billing_month`` setting.
    Output: ``(findings, remaining)``. ``findings`` are ``level=STUDENT``, SENT_ON_TIME
    or SENT_LATE, ascending by (date, student). ``remaining`` is ``{due date: students
    still unresolved}`` for the family fallback; dates with none left are dropped.

    One invoice per student per billing month: the student's earliest attachment for
    the month resolves **every** due date billing that month (several only for weekly
    or every-n-weeks students). A due date with no attachment for its month stays
    unresolved. Extra attachments (e.g. the same invoice re-sent) never count toward
    another month. Matching the k-th due date to the k-th attachment is a later feature
    (commented out below, ``SEVERAL-DUE-DATES``).
    """
    dues_by_key: dict[tuple[str, date], list[date]] = {}
    for due in sorted(due_dates):
        month = billing_month_for(due, billing_month)
        for student in due_dates[due]:
            dues_by_key.setdefault((student, month), []).append(due)

    findings: list[InvoiceFinding] = []
    remaining: dict[date, list[str]] = {}
    for key, dues in dues_by_key.items():
        student = key[0]
        first_sent = min(sent.get(key, ()), default=None)
        last_sent = max(sent.get(key, ()), default=None)
        for due in dues:
            if first_sent is None:
                remaining.setdefault(due, []).append(student)
                continue
            findings.append(
                InvoiceFinding(
                    level=InvoiceMatchLevel.STUDENT,
                    family_id=family_id,
                    scheduled_on=due,
                    student_ids=(student,),
                    expected=1,
                    found=1,
                    status=classify_invoice(due, first_sent, True, due, 0),
                    sent_on=first_sent,
                    last_sent_on=last_sent,
                )
            )
    # SEVERAL-DUE-DATES (disabled Dec 2026, a later feature). Uncomment to restore.
    # The k-th due date in a month takes the k-th attachment for that month:
    # for key, dues in dues_by_key.items():
    #     student = key[0]
    #     sends = sorted(sent.get(key, ()))
    #     for k, due in enumerate(dues):
    #         if k >= len(sends):
    #             remaining.setdefault(due, []).append(student)
    #             continue
    #         findings.append(
    #             InvoiceFinding(
    #                 level=InvoiceMatchLevel.STUDENT,
    #                 family_id=family_id,
    #                 scheduled_on=due,
    #                 student_ids=(student,),
    #                 expected=1,
    #                 found=1,
    #                 status=classify_invoice(due, sends[k], True, due, 0),
    #                 sent_on=sends[k],
    #             )
    #         )
    findings.sort(key=lambda f: (f.scheduled_on, f.student_ids))
    return findings, {due: tuple(sorted(remaining[due])) for due in sorted(remaining)}


def count_family_invoices(
    family_id: str,
    due_dates: Mapping[date, Sequence[str]],
    following_due: date | None,
    evidence: Sequence[InvoiceSentEvent],
    *,
    billing_month: BillingMonth,
    early_days: int,
    today: date,
    reminder_delay_days: int,
) -> list[InvoiceFinding]:
    """Rules 3-4: the family fallback for students that ``match_student_invoices`` left.

    Inputs: ``remaining`` from ``match_student_invoices``; ``following_due``, the
    family's first due date after the window (closes the last window; None = open until
    today); ``evidence``, the family's accepted ``InvoiceSentEvent``. Only their
    unnamed invoices are credited: ``unnamed_by_month`` to their own month, then
    ``unnamed_without_month`` across ``billing_months`` oldest first, else by send
    window (rule 3 a-c).
    Output: findings ascending by date: per date, one ``level=FAMILY`` finding if any
    unnamed attachment was credited to it, else one ``level=STUDENT`` finding per
    remaining student.

    Details:
    - (a) and (b) fill the due dates billing a month oldest first, up to how many
      students are due; invoices beyond that stay on the month's first (a) or the last
      covered month's (b) due date. They are never moved to a month the email doesn't
      cover, and are dropped if no due date in ``due_dates`` bills that month.
    - (c) is used only when the email names no month at all. Such an email is also put
      up for review by the sync ("months guessed from the send date",
      ``InvoiceSentEvent.months_unknown``); it is counted here meanwhile, so reminders
      still go out. An email sent before the first window is ignored (it belongs to an
      earlier due date).
    - Windows are built from ``due_dates`` (the dates still unresolved after step 2).
    """
    dues = sorted(due_dates)
    if not dues:
        return []
    expected = {d: len(due_dates[d]) for d in dues}
    credit = dict.fromkeys(dues, 0)
    first_sent: dict[date, date] = {}
    last_sent: dict[date, date] = {}

    def give(due: date, count: int, sent_on: date) -> None:
        credit[due] += count
        first_sent[due] = min(first_sent.get(due, sent_on), sent_on)
        last_sent[due] = max(last_sent.get(due, sent_on), sent_on)

    def fill(month_dues: Sequence[date], count: int, sent_on: date) -> int:
        """Fill ``month_dues`` oldest first up to their expected count; return the rest."""
        for due in month_dues:
            take = min(count, max(expected[due] - credit[due], 0))
            if take:
                give(due, take, sent_on)
                count -= take
        return count

    by_month: dict[date, list[date]] = {}
    for due in dues:
        by_month.setdefault(billing_month_for(due, billing_month), []).append(due)
    events = sorted(evidence, key=lambda e: (e.sent_on, e.email_message_id))

    # (a) unnamed invoices whose filename gives the month: only that month
    for event in events:
        for month, count in event.unnamed_by_month:
            month_dues = by_month.get(month)
            if month_dues:
                left = fill(month_dues, count, event.sent_on)
                if left:
                    give(month_dues[0], left, event.sent_on)

    # (b) no month in the filename, but the email covers known months: oldest first
    for event in events:
        count = event.unnamed_without_month
        covered = [m for m in event.billing_months if m in by_month]
        if not count or not event.billing_months or not covered:
            continue
        for month in covered:
            count = fill(by_month[month], count, event.sent_on)
        if count:
            give(by_month[covered[-1]][0], count, event.sent_on)

    # (c) no month anywhere: the due date whose window the email was sent in
    windows = []
    for i, due in enumerate(dues):
        nxt = dues[i + 1] if i + 1 < len(dues) else following_due
        start = due - timedelta(days=early_days)
        end = nxt - timedelta(days=early_days) if nxt is not None else None
        windows.append((due, start, end))
    for event in events:
        if not event.months_unknown:
            continue
        for due, start, end in windows:
            if start <= event.sent_on and (end is None or event.sent_on < end):
                give(due, event.unnamed_without_month, event.sent_on)
                break

    findings: list[InvoiceFinding] = []
    for due in dues:
        students = tuple(sorted(due_dates[due]))
        if credit[due] == 0:  # nothing ambiguous credited: the missing students are known
            status = classify_invoice(due, None, False, today, reminder_delay_days)
            findings.extend(
                InvoiceFinding(
                    level=InvoiceMatchLevel.STUDENT,
                    family_id=family_id,
                    scheduled_on=due,
                    student_ids=(student,),
                    expected=1,
                    found=0,
                    status=status,
                )
                for student in students
            )
            continue
        complete = credit[due] >= expected[due]
        findings.append(
            InvoiceFinding(
                level=InvoiceMatchLevel.FAMILY,
                family_id=family_id,
                scheduled_on=due,
                student_ids=students,
                expected=expected[due],
                found=credit[due],
                status=classify_invoice(due, first_sent[due], complete, today, reminder_delay_days),
                sent_on=first_sent[due],
                last_sent_on=last_sent[due],
            )
        )
    return findings


class ReconciliationService:
    """Computes findings from the store and saves them back.

    Inputs: repository, lateness rules, invoice schedules and a clock.
    Output: ``ReconciliationReport`` (also persisted via ``replace_findings``).
    """

    def __init__(
        self,
        *,
        repository: Repository,
        rules: LatenessRules,
        schedules: InvoiceScheduleBook,
        clock: Clock,
    ) -> None:
        self._repo = repository
        self._rules = rules
        self._schedules = schedules
        self._clock = clock

    def run(self) -> ReconciliationReport:
        """Recompute every finding from the store and save them (``replace_findings``).

        Window: due dates from ``today - lookback_days`` to today. Per household
        (docs/adr/0015): ``family_due_dates`` -> ``match_student_invoices`` ->
        ``count_family_invoices`` on what's left -> ``check_invoice_email`` for each of
        its invoice emails sent in the window. Only accepted evidence counts (confident,
        or accepted / reassigned in review). The result depends only on the store and
        today's date, so running it twice gives the same findings.

        TODO(task: staff): staff findings are empty until ``pay_periods`` and the
        calendar side are built; then compare pay periods with accepted
        ``StaffPayment`` evidence (module docstring, "Staff").
        """
        today = self._clock.today()
        start = today - timedelta(days=self._rules.reconciliation.lookback_days)
        invoice_rules = self._rules.invoices

        students = list(self._repo.list_students())
        households = HouseholdIndex.build(students).group(students)
        named = self._repo.list_student_invoices_sent()  # accepted only
        sent: dict[tuple[str, date], list[date]] = {}
        named_by_email: dict[str, list[tuple[str, date]]] = {}
        for item in named:
            if item.match.target_id is None:
                continue
            key = (item.match.target_id, item.billing_month)
            sent.setdefault(key, []).append(item.sent_on)
            named_by_email.setdefault(item.email_message_id, []).append(key)
        events_by_household: dict[str, list[InvoiceSentEvent]] = {}
        for event in self._repo.list_invoice_sent_events():  # accepted only
            if event.match.target_id in households:
                events_by_household.setdefault(event.match.target_id, []).append(event)

        findings: list[InvoiceFinding] = []
        checks: list[InvoiceEmailCheck] = []
        for household, members in households.items():
            events = events_by_household.get(household, [])
            due = family_due_dates(members, self._schedules, start, today)
            student_findings, remaining = match_student_invoices(
                household, due, sent, billing_month=invoice_rules.billing_month
            )
            findings.extend(student_findings)
            findings.extend(
                count_family_invoices(
                    household,
                    remaining,
                    self._following_due(members, today),
                    events,
                    billing_month=invoice_rules.billing_month,
                    early_days=invoice_rules.early_days,
                    today=today,
                    reminder_delay_days=invoice_rules.reminder_delay_days,
                )
            )
            for event in events:
                if event.sent_on < start or not event.billing_months:
                    continue
                check = check_invoice_email(
                    household,
                    event,
                    named_by_email.get(event.email_message_id, []),
                    self._due_by_month(members, event.billing_months),
                )
                if check is not None:
                    checks.append(check)

        findings.sort(key=lambda f: (f.family_id, f.scheduled_on, f.level.value, f.subject_id))
        checks = _only_still_short(checks, findings, invoice_rules.billing_month)
        checks.sort(key=lambda c: (c.sent_on, c.email_message_id))
        self._repo.replace_findings(findings, [], checks)
        return ReconciliationReport(
            invoice_findings=tuple(findings), staff_findings=(), email_checks=tuple(checks)
        )

    def _following_due(self, members: Sequence[Student], today: date) -> date | None:
        """The household's first due date after today (closes the last send window)."""
        upcoming = family_due_dates(
            members, self._schedules, today + timedelta(days=1), today + timedelta(days=400)
        )
        return min(upcoming, default=None)

    def _due_by_month(
        self, members: Sequence[Student], months: Sequence[date]
    ) -> dict[date, tuple[str, ...]]:
        """Who was due for each of ``months``: their due dates can fall in the month
        itself or the month after (``billing_month`` "same" / "previous")."""
        first, last = min(months), max(months)
        end = _month_start(last, +2) - timedelta(days=1)
        due = family_due_dates(members, self._schedules, first, end)
        grouped = due_by_billing_month(due, self._rules.invoices.billing_month)
        return {m: grouped[m] for m in months if m in grouped}


def _month_start(month: date, shift: int) -> date:
    """First day of the month ``shift`` months after ``month``."""
    index = month.year * 12 + month.month - 1 + shift
    return date(index // 12, index % 12 + 1, 1)


def _only_still_short(
    checks: Sequence[InvoiceEmailCheck],
    findings: Sequence[InvoiceFinding],
    billing_month: BillingMonth,
) -> list[InvoiceEmailCheck]:
    """Drop incomplete email checks whose gap a later email filled (rule 5).

    A due date not sent (``OVERDUE`` / ``DUE``) leaves its students' month
    unresolved. An incomplete check is kept only if one of its months is unresolved for
    its household; its ``missing`` pairs are cut down to the unresolved ones (if they all
    got sent later, the check is dropped). Complete checks are kept as they are.
    """
    unsent = {InvoiceStatus.OVERDUE, InvoiceStatus.DUE}
    pairs: set[tuple[str, str, date]] = set()  # (household, student, month) still unsent
    months: set[tuple[str, date]] = set()
    for f in findings:
        if f.status in unsent:
            month = billing_month_for(f.scheduled_on, billing_month)
            months.add((f.family_id, month))
            pairs.update((f.family_id, s, month) for s in f.student_ids)
    kept: list[InvoiceEmailCheck] = []
    for check in checks:
        if check.complete:
            kept.append(check)
            continue
        if not any((check.family_id, m) in months for m in check.billing_months):
            continue  # every month it covers was completed by another email
        if check.missing:
            still = tuple(p for p in check.missing if (check.family_id, *p) in pairs)
            if not still:
                continue
            check = check.model_copy(update={"missing": still})
        kept.append(check)
    return kept
