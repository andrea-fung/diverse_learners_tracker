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

   Families who pay by cash or cheque are checked like everyone else: their invoices
   are still sent by email (decided Dec 2026). Only their payments differ
   (docs/PAYMENTS.md sections 7 and 8).
1. ``family_due_dates`` expands every active sibling's schedule and groups by date:
   ``{due date: students due}``.
   **Only students who had a billable lesson** (``only_attended``, from
   ``invoices.lessons_from``): a due date expects a student only if the synced calendar
   has a lesson for them in the month it bills, taught or absent without notice (an
   absence is billable unless TutorBird's attendance says "Absent, notice given"). A month the
   calendar has no lessons for at all falls back to the schedule, so a calendar that
   isn't synced never hides a missing invoice.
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

   **Deduced months are confirmed with the manager** (3c Dec 2026, 3b 10 Dec 2026). In
   3b and 3c the months come from the subject or other filenames (3b), or the send
   date (3c), not from the invoice's own filename. The sync adds a months question per
   such email ("Months taken from the email" / "Months guessed from send date"); the
   manager's ticked months replace the deduced ones (``correct_invoice_months``). Until
   answered, the deduced months are used, so reminders still go out, and the dashboard
   marks the affected cells "months unconfirmed".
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

Staff (docs/PAYMENTS.md section 5, ``staff_balance``): a **running balance** per staff
member, not pay periods (decided 10 Dec 2026). From ``reconciliation.start_on`` (all
history if unset) to today:

- **owed** = every lesson they taught (the lessons table, answered reviews included;
  owner lessons don't count; an absent lesson counts unless its attendance says
  "Absent, notice given": ``unbillable_absences``), each worth minutes charged x
  ``hourly_wage``, rounded to the cent. Minutes charged are the lesson's length, unless
  ``charged_minutes`` says otherwise (50 -> 60). No wage: owed is unknown.
- **paid** = every accepted bank confirmation to them. Payments pay off the **oldest
  unpaid lessons first**; what's left over is credit.
- The balance is owed - paid, kept per week (Monday to Sunday): what each week's
  lessons are worth and what's still unpaid. A balance within ``amount_tolerance`` of
  zero counts as fully paid. There is no due date, no
  overdue status and no staff reminder (decided 10 Dec 2026).

The rules depend only on dates, never on how often the job runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from invoice_tracking.domain.enums import (
    BillingMonth,
    Confidence,
    FamilyPaymentStatus,
    InvoiceMatchLevel,
    InvoiceStatus,
)
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.lessons import (
    MonthlyAttendance,
    attended_months,
    counts_toward_pay,
    unbillable_absences,
)
from invoice_tracking.domain.models import (
    FamilyPayment,
    FamilyPaymentFinding,
    Invoice,
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    ParsedMatch,
    ReviewItem,
    Staff,
    StaffBalance,
    StaffPayment,
    StaffWeek,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.domain.schedules import InvoiceScheduleBook, scheduled_dates
from invoice_tracking.ports import Clock, Repository
from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment
from invoice_tracking.settings import LatenessRules

#: A sent invoice, on time or late.
_SENT = frozenset({InvoiceStatus.SENT_ON_TIME, InvoiceStatus.SENT_LATE})


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    """Findings from one reconcile run."""

    invoice_findings: tuple[InvoiceFinding, ...]
    staff_balances: tuple[StaffBalance, ...] = ()
    email_checks: tuple[InvoiceEmailCheck, ...] = ()
    family_findings: tuple[FamilyPaymentFinding, ...] = ()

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


def only_attended(
    due: Mapping[date, tuple[str, ...]],
    attendance: MonthlyAttendance,
    *,
    billing_month: BillingMonth,
    lessons_from: date | None,
) -> dict[date, tuple[str, ...]]:
    """Rule 1b: keep only the students who had a lesson (not marked absent) in the
    month each due date bills. Months before ``lessons_from``, and months the calendar
    has no lessons for at all (not synced, or a failed sync), keep everyone the
    schedule expects. A due date left with nobody is dropped."""
    if lessons_from is None:
        return dict(due)
    first = lessons_from.replace(day=1)
    kept: dict[date, tuple[str, ...]] = {}
    for day, ids in due.items():
        month = billing_month_for(day, billing_month)
        if month >= first and month in attendance.covered:
            ids = tuple(s for s in ids if (s, month) in attendance.attended)
        if ids:
            kept[day] = ids
    return kept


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


def owed_cents(minutes: int, wage: Decimal) -> int:
    """``minutes`` at ``wage`` per hour, in cents, rounded half up."""
    cents = Decimal(minutes) * wage * 100 / 60
    return int(cents.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def staff_balance(
    staff_id: str,
    wage: Decimal | None,
    lessons: Sequence[tuple[date, int]],
    payments: Sequence[StaffPayment],
    tolerance_cents: int,
) -> StaffBalance | None:
    """One staff member's running balance: ``lessons`` as ``(day taught, minutes)``,
    ``payments`` theirs (accepted). Payments pay the oldest lessons first; the result
    has each week's worth and what's still unpaid. None when there's nothing to show
    (no lessons and no payments). See the module docstring, "Staff"."""
    if not lessons and not payments:
        return None
    paid = sum(p.amount_cents for p in payments)
    last_paid = max((p.paid_on for p in payments), default=None)
    weeks: dict[date, list[int]] = {}  # Monday -> [minutes, owed, unpaid]
    left = paid
    for day, m in sorted(lessons):
        week = weeks.setdefault(day - timedelta(days=day.weekday()), [0, 0, 0])
        week[0] += m
        if wage is not None:
            cents = owed_cents(m, wage)
            used = min(left, cents)
            left -= used
            week[1] += cents
            week[2] += cents - used
    owed = sum(w[1] for w in weeks.values()) if wage is not None else None
    settled = owed is not None and owed - paid <= tolerance_cents  # within rounding
    return StaffBalance(
        staff_id=staff_id,
        minutes=sum(w[0] for w in weeks.values()),
        owed_cents=owed,
        paid_cents=paid,
        last_paid_on=last_paid,
        weeks=tuple(
            StaffWeek(
                week_start=monday,
                minutes=m,
                owed_cents=cents if wage is not None else None,
                unpaid_cents=0 if settled else unpaid,
            )
            for monday, (m, cents, unpaid) in sorted(weeks.items())
        ),
    )


@dataclass(slots=True)
class _Unspent:
    """What's left of one payment while it's shared out."""

    paid_on: date
    cents: int


@dataclass(slots=True)
class _MonthTotals:
    """One billing month's invoices while payments are shared out."""

    invoices: int = 0
    invoiced: int = 0
    paid: int = 0
    covered: bool = True
    dates: set[date] = field(default_factory=set)


def first_invoice_due(month: date, mode: BillingMonth) -> date:
    """When the invoice for billing ``month`` is due to go out: the inverse of
    ``billing_month_for`` (``previous``: the 1st of the next month; ``same``: the 1st)."""
    if mode is BillingMonth.SAME:
        return month
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def invoice_billing_month(invoice: Invoice, mode: BillingMonth) -> date:
    """The month a TutorBird invoice bills: its "Start date"'s month, else from its due
    date (``invoices.billing_month``), else from its create date the same way."""
    if invoice.period_start is not None:
        return invoice.period_start.replace(day=1)
    return billing_month_for(invoice.due_on or invoice.issued_on, mode)


def family_pay_findings(
    family_id: str,
    invoices: Sequence[Invoice],
    payments: Sequence[FamilyPayment],
    *,
    billing_month: BillingMonth,
    tolerance_cents: int,
    early_days: int = 0,
    first_emailed: Mapping[date, date] | None = None,
) -> list[FamilyPaymentFinding]:
    """One household's findings, one per billing month with an invoice
    (docs/PAYMENTS.md section 6.3).

    ``payments`` (theirs, accepted) pay ``invoices`` (theirs, not void) oldest billing
    month first, by amount: an invoice is paid once its amount is covered to within
    ``tolerance_cents``; a payment can pay several. A month is PAID when all its
    invoices are, PARTLY_PAID when something went to it, else UNPAID. What's left after
    the newest month is credit, shown there.

    Payments dated before the family's first tracked month was invoiced are ignored:
    they paid bills from before the tracker's data (TutorBird invoices exist only from
    when the invoices Zap started). "Invoiced" is the day that month's invoice was
    emailed (``first_emailed``: billing month -> earliest send date of the household's
    invoice emails for it), since families pay on or after the email, often for
    several older months at once; counting from the due date spent a late payment for
    older months on the tracked ones (checked on real data, 9 Dec 2026). With no email
    found for that month, it's the month's due date (``first_invoice_due``: the 1st of
    the next month with ``billing_month: previous``) minus ``early_days``. Never the
    Zapier "Create date", which can be weeks late.
    """
    if not invoices:
        return []
    ordered = sorted(
        invoices, key=lambda i: (invoice_billing_month(i, billing_month), i.issued_on, i.invoice_id)
    )
    first_month = invoice_billing_month(ordered[0], billing_month)
    emailed = (first_emailed or {}).get(first_month)
    counts_from = (
        emailed
        if emailed is not None
        else first_invoice_due(first_month, billing_month) - timedelta(days=early_days)
    )
    queue = [
        _Unspent(p.paid_on, p.amount_cents)
        for p in sorted(payments, key=lambda p: (p.paid_on, p.email_message_id))
        if p.paid_on >= counts_from
    ]
    months: dict[date, _MonthTotals] = {}
    for invoice in ordered:
        month = months.setdefault(invoice_billing_month(invoice, billing_month), _MonthTotals())
        owed = invoice.amount_cents
        paid = 0
        for entry in queue:
            if owed - paid <= tolerance_cents:
                break
            if entry.cents <= 0:
                continue
            used = min(entry.cents, owed - paid)
            entry.cents -= used
            paid += used
            month.dates.add(entry.paid_on)
        month.invoices += 1
        month.invoiced += owed
        month.paid += paid
        month.covered = month.covered and owed - paid <= tolerance_cents
    credit = sum(entry.cents for entry in queue)
    newest = max(months)
    findings = []
    for month_start, m in sorted(months.items()):
        if m.covered:
            status = FamilyPaymentStatus.PAID
        elif m.paid > 0:
            status = FamilyPaymentStatus.PARTLY_PAID
        else:
            status = FamilyPaymentStatus.UNPAID
        findings.append(
            FamilyPaymentFinding(
                family_id=family_id,
                billing_month=month_start,
                invoices=m.invoices,
                invoiced_cents=m.invoiced,
                paid_cents=m.paid,
                credit_cents=credit if month_start == newest else 0,
                status=status,
                paid_dates=tuple(sorted(m.dates)),
            )
        )
    return findings


def _first_emailed(
    students: Sequence[Student],
    named: Sequence[StudentInvoiceSent],
    events_by_household: Mapping[str, Sequence[InvoiceSentEvent]],
) -> dict[tuple[str, date], date]:
    """(household, billing month) -> the earliest accepted invoice email for it: a named
    attachment (its student's household) or a family email listing the month."""
    index = HouseholdIndex.build(students)
    household_of = {
        s.student_id: h
        for s in students
        if s.family_id and (h := index.household_for_family(s.family_id)) is not None
    }
    first: dict[tuple[str, date], date] = {}

    def note(household: str, month: date, sent_on: date) -> None:
        key = (household, month)
        if key not in first or sent_on < first[key]:
            first[key] = sent_on

    for item in named:
        household = household_of.get(item.match.target_id or "")
        if household is not None:
            note(household, item.billing_month, item.sent_on)
    for household, events in events_by_household.items():
        for event in events:
            for month in event.billing_months:
                note(household, month, event.sent_on)
    return first


class ReconciliationService:
    """Computes findings from the store and saves them back.

    Inputs: repository, lateness rules, invoice schedules, the staff roster from
    ``staff.yaml`` (wages are kept only there) and a clock.
    Output: ``ReconciliationReport`` (also persisted via ``replace_findings``).
    """

    def __init__(
        self,
        *,
        repository: Repository,
        rules: LatenessRules,
        schedules: InvoiceScheduleBook,
        clock: Clock,
        staff_roster: Sequence[Staff] = (),
        cash_families: Sequence[str] = (),
    ) -> None:
        self._repo = repository
        self._rules = rules
        self._schedules = schedules
        self._clock = clock
        self._staff_roster = staff_roster
        self._cash_families = cash_families

    def run(self) -> ReconciliationReport:
        """Recompute every finding from the store and save them (``replace_findings``).

        Window: due dates from ``today - lookback_days`` (never before
        ``reconciliation.start_on``) to today. Per household
        (docs/adr/0015): ``family_due_dates`` -> ``match_student_invoices`` ->
        ``count_family_invoices`` on what's left -> ``check_invoice_email`` for each of
        its invoice emails sent in the window. Only accepted evidence counts (confident,
        or accepted / reassigned in review). The result depends only on the store and
        today's date, so running it twice gives the same findings.

        Staff: ``_staff_balances`` (module docstring, "Staff").
        """
        today = self._clock.today()
        start = self._rules.reconciliation.window_start(today)
        invoice_rules = self._rules.invoices

        students = list(self._repo.list_students())
        households = HouseholdIndex.build(students).group(students)
        attendance = attended_months(
            self._repo.list_lessons(accepted_only=False),
            students,
            self._repo.list_attendance(),
        )

        def expected(due: Mapping[date, tuple[str, ...]]) -> dict[date, tuple[str, ...]]:
            return only_attended(
                due,
                attendance,
                billing_month=invoice_rules.billing_month,
                lessons_from=invoice_rules.lessons_from,
            )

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
            due = expected(family_due_dates(members, self._schedules, start, today))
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
                    self._due_by_month(members, event.billing_months, expected),
                )
                if check is not None:
                    checks.append(check)

        findings.sort(key=lambda f: (f.family_id, f.scheduled_on, f.level.value, f.subject_id))
        checks = _only_still_short(checks, findings, invoice_rules.billing_month)
        checks.sort(key=lambda c: (c.sent_on, c.email_message_id))
        staff_balances = self._staff_balances(today)
        index = HouseholdIndex.build(students)
        family_findings = self._family_findings(
            index, _first_emailed(students, named, events_by_household)
        )
        self._repo.replace_findings(findings, staff_balances, checks, family_findings)
        self._cash_payment_reviews(index, households, findings, family_findings)
        return ReconciliationReport(
            invoice_findings=tuple(findings),
            staff_balances=tuple(staff_balances),
            email_checks=tuple(checks),
            family_findings=tuple(family_findings),
        )

    def _family_findings(
        self, index: HouseholdIndex, first_emailed: Mapping[tuple[str, date], date]
    ) -> list[FamilyPaymentFinding]:
        """Every household's paid / unpaid months (``family_pay_findings``). Invoices of
        a TutorBird family with no known student can't be placed and are left out.
        ``first_emailed``: (household, billing month) -> first invoice email for it."""
        invoices: dict[str, list[Invoice]] = {}
        for invoice in self._repo.list_invoices():
            household = index.household_for_family(invoice.family_id)
            if household is not None and not invoice.void:
                invoices.setdefault(household, []).append(invoice)
        payments: dict[str, list[FamilyPayment]] = {}
        for payment in self._repo.list_family_payments():  # accepted, families only
            if payment.match.target_id is not None:
                payments.setdefault(payment.match.target_id, []).append(payment)
        rules = self._rules.invoices
        return [
            finding
            for household in sorted(invoices)
            for finding in family_pay_findings(
                household,
                invoices[household],
                payments.get(household, []),
                billing_month=rules.billing_month,
                tolerance_cents=int(rules.payment_tolerance * 100),
                early_days=rules.early_days,
                first_emailed={
                    month: sent_on
                    for (owner, month), sent_on in first_emailed.items()
                    if owner == household
                },
            )
        ]

    def _cash_payment_reviews(
        self,
        index: HouseholdIndex,
        households: Mapping[str, Sequence[Student]],
        findings: Sequence[InvoiceFinding],
        family_findings: Sequence[FamilyPaymentFinding],
    ) -> None:
        """ "Cash/cheque payment" review items (docs/PAYMENTS.md section 8): one per
        cash/cheque family (``payment_method.yaml``) and invoice month that is sent
        but not paid, from ``dashboard.first_month``. Items no longer needed (marked
        paid, paid by e-transfer) are closed.

        A family taken off the list keeps its still-pending items (asked 11 Dec 2026):
        those months were sent while it paid by cash or cheque, and closing them would
        leave a month paid in cash showing unpaid with no way to mark it. The dashboard
        labels them "Former cash/cheque family"; they close when answered or paid by
        e-transfer. The family's later months get no item."""
        cash = {
            household
            for family_id in self._cash_families
            if (household := index.household_for_family(family_id)) is not None
        }
        mode = self._rules.invoices.billing_month
        floor = self._rules.dashboard.first_month
        settled = {(p.household_id, p.billing_month) for p in self._repo.list_cash_payments()}
        settled |= {
            (f.family_id, f.billing_month)
            for f in family_findings
            if f.status is FamilyPaymentStatus.PAID
        }
        wanted: set[tuple[str, date]] = set()
        for finding in findings:
            if finding.family_id not in cash or finding.status not in _SENT:
                continue
            month = billing_month_for(finding.scheduled_on, mode)
            if floor is not None and month < floor.replace(day=1):
                continue
            if (finding.family_id, month) not in settled:
                wanted.add((finding.family_id, month))
        items = []
        for household, month in sorted(wanted):
            ref = review_ref_cash_payment(household, month)
            items.append(
                ReviewItem(
                    review_id=f"{ref.source.value}:{ref.source_id}",
                    source=ref,
                    match=ParsedMatch(
                        target_id=household,
                        score=0.0,
                        confidence=Confidence.LOW,
                        source_text=", ".join(
                            s.display_name for s in households.get(household, ())
                        ),
                        rule_id=CASH_PAYMENT,
                    ),
                )
            )
        if items:
            self._repo.add_review_items(items)
        keep = {review_ref_cash_payment(h, m) for h, m in wanted}
        self._repo.supersede_review_items(
            item.review_id
            for item in self._repo.list_review_items()  # pending only
            if item.source.source_id.startswith("cash_payment:")
            and item.source not in keep
            and not _former_cash_month(item, index, cash, settled)
        )

    def _staff_balances(self, today: date) -> list[StaffBalance]:
        """Every staff member's running balance (``staff_balance``): lessons and payments
        from ``reconciliation.start_on`` (all history if unset) to today."""
        since = self._rules.reconciliation.start_on or date.min
        rules = self._rules.staff_payments
        lessons = self._repo.list_lessons()  # answered reviews included
        unbillable = unbillable_absences(
            lessons, self._repo.list_attendance(), self._repo.list_students()
        )
        taught: dict[str, list[tuple[date, int]]] = {}
        for lesson in lessons:
            if not counts_toward_pay(lesson, unbillable) or lesson.match.target_id is None:
                continue
            day = lesson.starts_at.astimezone().date()
            if since <= day <= today:
                charged = rules.minutes_charged(lesson.minutes)
                taught.setdefault(lesson.match.target_id, []).append((day, charged))
        payments: dict[str, list[StaffPayment]] = {}
        for payment in self._repo.list_staff_payments():  # accepted only
            if payment.match.target_id is not None and since <= payment.paid_on <= today:
                payments.setdefault(payment.match.target_id, []).append(payment)
        tolerance = int(rules.amount_tolerance * 100)
        balances = (
            staff_balance(
                member.staff_id,
                member.hourly_wage,
                taught.get(member.staff_id, []),
                payments.get(member.staff_id, []),
                tolerance,
            )
            for member in self._staff_roster
        )
        return [b for b in balances if b is not None]

    def _following_due(self, members: Sequence[Student], today: date) -> date | None:
        """The household's first due date after today (closes the last send window)."""
        upcoming = family_due_dates(
            members, self._schedules, today + timedelta(days=1), today + timedelta(days=400)
        )
        return min(upcoming, default=None)

    def _due_by_month(
        self,
        members: Sequence[Student],
        months: Sequence[date],
        expected: Callable[[Mapping[date, tuple[str, ...]]], dict[date, tuple[str, ...]]],
    ) -> dict[date, tuple[str, ...]]:
        """Who was due for each of ``months``: their due dates can fall in the month
        itself or the month after (``billing_month`` "same" / "previous")."""
        first, last = min(months), max(months)
        end = _month_start(last, +2) - timedelta(days=1)
        due = expected(family_due_dates(members, self._schedules, first, end))
        grouped = due_by_billing_month(due, self._rules.invoices.billing_month)
        return {m: grouped[m] for m in months if m in grouped}


def cash_item_month(item: ReviewItem) -> tuple[str, date]:
    """(household, invoice month) of a "Cash/cheque payment" item, from its ID
    (``review_ref_cash_payment``)."""
    _, household, month = item.source.source_id.rsplit(":", 2)
    return household, date.fromisoformat(f"{month}-01")


def _former_cash_month(
    item: ReviewItem, index: HouseholdIndex, cash: set[str], settled: set[tuple[str, date]]
) -> bool:
    """A pending "Cash/cheque payment" item of a family no longer on the cash/cheque
    list, for a month not yet paid: it stays open (``_cash_payment_reviews``). Not one
    whose household ID is no longer a household's (merged into another, e.g. a sibling
    with a smaller family ID joined): that household's own items replace it."""
    household, month = cash_item_month(item)
    return (
        household not in cash
        and index.household_for_family(household) == household
        and (household, month) not in settled
    )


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
