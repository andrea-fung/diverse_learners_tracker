from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from invoice_tracking.domain.enums import PayPeriodKind
from invoice_tracking.domain.schedules import (
    EveryNWeeksSchedule,
    InvoiceScheduleBook,
    MonthlySchedule,
    # SemiMonthlySchedule,  (semi-monthly disabled)
    Weekday,
    WeeklySchedule,
    pay_periods,
    scheduled_dates,
)
from tests.todo import todo

BOOK = InvoiceScheduleBook.from_config(
    {
        "defaults": {"cadence": "monthly", "day": 1},
        "students": [
            {"student_id": "A", "cadence": "weekly", "weekday": "fri"},
            {"student_id": "B", "cadence": "every_n_weeks", "n": 2, "anchor": "2026-11-06"},
        ],
    }
)


def test_student_schedule_and_default_fallback() -> None:
    assert BOOK.schedule_for("A") == WeeklySchedule(weekday=Weekday.FRI)
    assert isinstance(BOOK.schedule_for("B"), EveryNWeeksSchedule)
    assert BOOK.schedule_for("unknown") == MonthlySchedule(day=1)


def test_weekday_index_matches_date_weekday() -> None:
    assert Weekday.FRI.weekday_number == date(2026, 11, 13).weekday()


def test_monthly_day_capped_at_28() -> None:
    with pytest.raises(ValidationError):
        MonthlySchedule(day=31)


# SEMI-MONTHLY (disabled Dec 2026, not needed for now). Uncomment to restore.
# def test_semi_monthly_defaults_to_1st_and_15th() -> None:
#     book = InvoiceScheduleBook.from_config(
#         {"defaults": {"cadence": "semi-monthly"}, "students": []}
#     )
#     assert book.schedule_for("anyone") == SemiMonthlySchedule(days=(1, 15))
#
#
# @pytest.mark.parametrize("days", [[15, 1], [10, 10], [1, 29], [0, 15], [1, 15, 28]])
# def test_semi_monthly_rejects_bad_days(days: list[int]) -> None:
#     with pytest.raises(ValidationError):
#         InvoiceScheduleBook.from_config(
#             {"defaults": {"cadence": "semi-monthly", "days": days}, "students": []}
#         )
#
#
# @todo
# def test_scheduled_dates_semi_monthly() -> None:
#     schedule = SemiMonthlySchedule(days=(1, 16))
#     assert scheduled_dates(schedule, date(2026, 11, 10), date(2027, 1, 5)) == [
#         date(2026, 11, 16),
#         date(2026, 12, 1),
#         date(2026, 12, 16),
#         date(2027, 1, 1),
#     ]


def test_semi_monthly_cadence_is_rejected_while_disabled() -> None:
    with pytest.raises(ValidationError):
        InvoiceScheduleBook.from_config({"defaults": {"cadence": "semi-monthly"}, "students": []})


def test_scheduled_dates_monthly() -> None:
    assert scheduled_dates(MonthlySchedule(day=15), date(2026, 10, 1), date(2026, 11, 30)) == [
        date(2026, 10, 15),
        date(2026, 11, 15),
    ]


def test_scheduled_dates_monthly_window_ends_are_inclusive_and_cross_the_year() -> None:
    assert scheduled_dates(MonthlySchedule(day=1), date(2026, 12, 1), date(2027, 2, 1)) == [
        date(2026, 12, 1),
        date(2027, 1, 1),
        date(2027, 2, 1),
    ]


def test_scheduled_dates_monthly_day_outside_a_partial_month_is_skipped() -> None:
    """Window Oct 20 - Nov 10 contains neither Oct 15 nor Nov 15."""
    assert scheduled_dates(MonthlySchedule(day=15), date(2026, 10, 20), date(2026, 11, 10)) == []


def test_scheduled_dates_weekly() -> None:
    """Fridays in a window starting on a Wednesday and crossing the year end."""
    schedule = WeeklySchedule(weekday=Weekday.FRI)
    assert scheduled_dates(schedule, date(2026, 12, 16), date(2027, 1, 8)) == [
        date(2026, 12, 18),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 8),  # end is inclusive
    ]


def test_scheduled_dates_weekly_window_starting_on_the_weekday() -> None:
    schedule = WeeklySchedule(weekday=Weekday.MON)
    assert scheduled_dates(schedule, date(2026, 11, 2), date(2026, 11, 9)) == [
        date(2026, 11, 2),
        date(2026, 11, 9),
    ]


def test_scheduled_dates_every_n_weeks_from_the_anchor() -> None:
    schedule = EveryNWeeksSchedule(n=2, anchor=date(2026, 11, 6))
    assert scheduled_dates(schedule, date(2026, 11, 1), date(2026, 12, 31)) == [
        date(2026, 11, 6),
        date(2026, 11, 20),
        date(2026, 12, 4),
        date(2026, 12, 18),
    ]


def test_scheduled_dates_every_n_weeks_never_before_the_anchor() -> None:
    schedule = EveryNWeeksSchedule(n=2, anchor=date(2026, 11, 6))
    assert scheduled_dates(schedule, date(2026, 9, 1), date(2026, 11, 5)) == []


def test_scheduled_dates_every_n_weeks_window_starting_mid_cycle() -> None:
    """Window starts between two due dates and crosses the year end."""
    schedule = EveryNWeeksSchedule(n=3, anchor=date(2026, 11, 6))
    # due: Nov 6, Nov 27, Dec 18, Jan 8, ...
    assert scheduled_dates(schedule, date(2026, 11, 28), date(2027, 1, 8)) == [
        date(2026, 12, 18),
        date(2027, 1, 8),
    ]


def test_scheduled_dates_empty_window() -> None:
    assert scheduled_dates(MonthlySchedule(day=1), date(2026, 11, 2), date(2026, 11, 1)) == []


@todo
def test_monthly_pay_periods() -> None:
    periods = pay_periods(PayPeriodKind.MONTHLY, date(2026, 10, 1), date(2026, 10, 31))
    assert [(p.start, p.end) for p in periods] == [(date(2026, 10, 1), date(2026, 10, 31))]


@todo
def test_semi_monthly_pay_periods_split_on_the_15th() -> None:
    periods = pay_periods(PayPeriodKind.SEMI_MONTHLY, date(2027, 2, 1), date(2027, 2, 28))
    assert [(p.start, p.end) for p in periods] == [
        (date(2027, 2, 1), date(2027, 2, 15)),
        (date(2027, 2, 16), date(2027, 2, 28)),
    ]
