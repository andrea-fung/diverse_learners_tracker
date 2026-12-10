"""Staff pay as a running balance (docs/PAYMENTS.md section 5; decided 10 Dec 2026):
lessons x wage, paid off oldest lesson first by bank confirmations. Fictional data only."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from invoice_tracking.domain.enums import Confidence, LessonStatus, Source
from invoice_tracking.domain.models import (
    Attendance,
    LessonRecord,
    ParsedMatch,
    SourceRef,
    Staff,
    StaffBalance,
    StaffPayment,
    StaffWeek,
    Student,
)
from invoice_tracking.services.reconciliation import (
    ReconciliationService,
    owed_cents,
    staff_balance,
)
from invoice_tracking.settings import ReconciliationRules
from tests.fakes import FakeClock, InMemoryRepository

WAGE = Decimal("30.00")
NOV3, NOV4, NOV10 = date(2026, 11, 3), date(2026, 11, 4), date(2026, 11, 10)
WEEK_NOV2, WEEK_NOV9 = date(2026, 11, 2), date(2026, 11, 9)  # Mondays


def _paid(day: date, dollars: str, key: str = "") -> StaffPayment:
    return StaffPayment(
        email_message_id=f"msg-{day}-{dollars}{key}",
        paid_on=day,
        amount_cents=int(Decimal(dollars) * 100),
        match=ParsedMatch(
            target_id="c1", score=1.0, confidence=Confidence.HIGH, source_text="", rule_id="x"
        ),
    )


def _balance(
    lessons: list[tuple[date, int]], payments: list[StaffPayment], wage: Decimal | None = WAGE
) -> StaffBalance | None:
    return staff_balance("c1", wage, lessons, payments, tolerance_cents=100)


def test_owed_is_minutes_times_wage_rounded() -> None:
    assert owed_cents(60, WAGE) == 3000
    assert owed_cents(45, WAGE) == 2250
    assert owed_cents(50, Decimal("31.00")) == 2583  # 2583.33 -> 2583


def test_nothing_to_show_without_lessons_or_payments() -> None:
    assert _balance([], []) is None


def test_payments_pay_the_oldest_lessons_first() -> None:
    b = _balance([(NOV10, 60), (NOV3, 60), (NOV4, 30)], [_paid(NOV4, "40.00")])
    assert b is not None
    assert (b.minutes, b.owed_cents, b.paid_cents, b.balance_cents) == (150, 7500, 4000, 3500)
    assert b.last_paid_on == NOV4
    assert b.weeks == (
        StaffWeek(week_start=WEEK_NOV2, minutes=90, owed_cents=4500, unpaid_cents=500),
        StaffWeek(week_start=WEEK_NOV9, minutes=60, owed_cents=3000, unpaid_cents=3000),
    )
    assert b.unpaid_cents == 3500
    assert [w.paid for w in b.weeks] == [False, False]


def test_payments_add_up_whatever_their_dates() -> None:
    """No periods: two payments, early or late, simply add up against all lessons."""
    b = _balance([(NOV3, 60), (NOV10, 60)], [_paid(NOV10, "20.00"), _paid(NOV3, "40.00", "b")])
    assert b is not None
    assert (b.paid_cents, b.balance_cents, b.unpaid_cents) == (6000, 0, 0)
    assert all(w.paid for w in b.weeks)
    assert b.last_paid_on == NOV10


def test_paying_ahead_is_credit() -> None:
    b = _balance([(NOV3, 60)], [_paid(NOV4, "50.00")])
    assert b is not None
    assert (b.balance_cents, b.unpaid_cents) == (-2000, 0)


def test_payment_with_no_lessons_yet_is_credit() -> None:
    b = _balance([], [_paid(NOV4, "50.00")])
    assert b is not None
    assert (b.owed_cents, b.balance_cents) == (0, -5000)


def test_rounding_within_the_tolerance_counts_as_paid() -> None:
    b = _balance([(NOV3, 60)], [_paid(NOV4, "29.50")])
    assert b is not None
    assert (b.balance_cents, b.unpaid_cents) == (50, 0)
    assert b.weeks[0].paid  # within rounding


def test_no_wage_shows_minutes_and_payments_only() -> None:
    b = _balance([(NOV3, 60)], [_paid(NOV4, "30.00")], wage=None)
    assert b is not None
    assert (b.minutes, b.owed_cents, b.paid_cents, b.balance_cents) == (60, None, 3000, None)
    assert b.weeks == (StaffWeek(week_start=WEEK_NOV2, minutes=60),)
    assert not b.weeks[0].paid  # unknown without a wage


# ---- reconcile: lessons and payments from the store


def _lesson(
    event_id: str,
    starts_at: datetime,
    minutes: int,
    status: LessonStatus,
    students: tuple[str, ...] = ("Alex Example",),
) -> LessonRecord:
    return LessonRecord(
        event_id=event_id,
        starts_at=starts_at,
        minutes=minutes,
        status=status,
        students=students,
        match=ParsedMatch(
            target_id="c1",
            score=1.0,
            confidence=Confidence.HIGH,
            source_text="Casey Tutor",
            rule_id="lesson",
        ),
    )


ALEX = Student(
    student_id="TB-S-1",
    display_name="Alex Example",
    family_id="fam-1",
    source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id="TB-S-1"),
)


def _attendance(day: date, text: str, student_id: str = "TB-S-1") -> Attendance:
    return Attendance(
        event_id=f"evt_{day:%d}", student_id=student_id, event_on=day, attendance=text
    )


def _reconcile(  # type: ignore[no-untyped-def]
    settings,
    lessons: list[LessonRecord],
    payments: list[StaffPayment] = (),  # type: ignore[assignment]
    attendance: list[Attendance] = (),  # type: ignore[assignment]
    start_on: date | None = None,
    charged_minutes: dict[int, int] | None = None,
):
    from invoice_tracking.settings import load_config

    config = load_config(settings)
    pay = config.rules.staff_payments.model_copy(update={"charged_minutes": charged_minutes or {}})
    rules = config.rules.model_copy(
        update={"reconciliation": ReconciliationRules(start_on=start_on), "staff_payments": pay}
    )
    repo = InMemoryRepository()
    repo.upsert_students([ALEX])
    repo.replace_lessons(
        datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), lessons
    )
    repo.replace_attendance(list(attendance))
    repo.upsert_staff_payments(list(payments))
    service = ReconciliationService(
        repository=repo,
        rules=rules,
        schedules=config.invoice_schedules(),
        clock=FakeClock(datetime(2026, 11, 20, 12, 0, tzinfo=UTC)),
        staff_roster=[
            Staff(staff_id="c1", name="Casey Tutor", hourly_wage=WAGE),
            Staff(staff_id="m1", name="Morgan Teacher"),  # no lessons or pay: no row
        ],
    )
    return service.run(), repo


def test_reconcile_uses_stored_lessons_and_payments(settings) -> None:  # type: ignore[no-untyped-def]
    noon = datetime(2026, 11, 3, 18, 0, tzinfo=UTC)
    report, repo = _reconcile(
        settings,
        [
            _lesson("e1", noon, 60, LessonStatus.STAFF),
            _lesson("e2", noon.replace(day=4), 30, LessonStatus.STAFF),
            _lesson("e3", noon.replace(day=25), 60, LessonStatus.STAFF),  # after today
            _lesson("e4", noon.replace(day=6), 60, LessonStatus.OWNER),  # not staff pay
        ],
        [_paid(date(2026, 11, 15), "30.00")],
    )
    (b,) = report.staff_balances
    assert (b.staff_id, b.minutes, b.owed_cents, b.paid_cents) == ("c1", 90, 4500, 3000)
    assert [(w.week_start, w.unpaid_cents) for w in b.weeks] == [(WEEK_NOV2, 1500)]
    assert repo.list_staff_balances() == [b]


def test_reconcile_counts_from_start_on(settings) -> None:  # type: ignore[no-untyped-def]
    """Lessons and payments before ``reconciliation.start_on`` aren't counted."""
    report, _ = _reconcile(
        settings,
        [
            _lesson("old", datetime(2026, 10, 20, 18, tzinfo=UTC), 60, LessonStatus.STAFF),
            _lesson("new", datetime(2026, 11, 3, 18, tzinfo=UTC), 60, LessonStatus.STAFF),
        ],
        [_paid(date(2026, 10, 25), "30.00"), _paid(date(2026, 11, 5), "30.00", "b")],
        start_on=date(2026, 11, 1),
    )
    (b,) = report.staff_balances
    assert (b.minutes, b.owed_cents, b.paid_cents, b.balance_cents) == (60, 3000, 3000, 0)


def _absent_minutes(settings, attendance: list[Attendance], students=("Alex Example",)) -> int:  # type: ignore[no-untyped-def]
    """Minutes owed for a 30-minute lesson plus one 60-minute absent lesson on 5 Nov."""
    report, _ = _reconcile(
        settings,
        [
            _lesson("e1", datetime(2026, 11, 3, 18, tzinfo=UTC), 30, LessonStatus.STAFF),
            _lesson("e3", datetime(2026, 11, 5, 18, tzinfo=UTC), 60, LessonStatus.ABSENT, students),
        ],
        attendance=attendance,
    )
    (b,) = report.staff_balances
    return int(b.minutes)


def test_absent_lesson_is_billable_without_notice(settings) -> None:  # type: ignore[no-untyped-def]
    assert _absent_minutes(settings, []) == 90  # no attendance row: billable
    assert _absent_minutes(settings, [_attendance(date(2026, 11, 5), "Absent")]) == 90
    assert _absent_minutes(settings, [_attendance(date(2026, 11, 5), "Unrecorded")]) == 90


def test_absent_with_notice_isnt_paid(settings) -> None:  # type: ignore[no-untyped-def]
    notice = [_attendance(date(2026, 11, 5), "ABSENT - Notice given")]
    assert _absent_minutes(settings, notice) == 30
    # Another day's notice doesn't apply.
    assert _absent_minutes(settings, [_attendance(date(2026, 11, 6), "Absent, notice given")]) == 90
    # A group lesson isn't paid only if every student gave notice.
    group = ("Alex Example", "Jordan Sample")
    assert _absent_minutes(settings, notice, students=group) == 90


def test_a_50_minute_lesson_is_charged_as_an_hour(settings) -> None:  # type: ignore[no-untyped-def]
    report, _ = _reconcile(
        settings,
        [
            _lesson("e1", datetime(2026, 11, 3, 18, tzinfo=UTC), 50, LessonStatus.STAFF),
            _lesson("e2", datetime(2026, 11, 4, 18, tzinfo=UTC), 45, LessonStatus.STAFF),
        ],
        [_paid(date(2026, 11, 5), "52.50")],
        charged_minutes={50: 60},
    )
    (b,) = report.staff_balances
    assert (b.minutes, b.owed_cents, b.balance_cents) == (105, 5250, 0)  # 60 + 45 minutes


def test_the_repo_rules_charge_50_minutes_as_60(settings) -> None:  # type: ignore[no-untyped-def]
    from invoice_tracking.settings import load_config

    rules = load_config(settings).rules.staff_payments
    assert (rules.minutes_charged(50), rules.minutes_charged(60)) == (60, 60)
