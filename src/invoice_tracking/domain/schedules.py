"""Invoice schedules and staff pay periods: turning config into expected dates.

Inputs come from ``config/invoice_schedules.yaml`` and ``config/rules.yaml``
(loaded by ``invoice_tracking.settings``). Outputs are plain dates that
reconciliation compares against evidence in the store.
"""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter  # , model_validator  (semi-monthly)

from invoice_tracking.domain.enums import PayPeriodKind
from invoice_tracking.domain.models import DomainModel


class Weekday(StrEnum):
    """Day of week as written in the schedules YAML."""

    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"

    @property
    def weekday_number(self) -> int:
        """Monday = 0, matching ``date.weekday()``."""
        return list(Weekday).index(self)


class MonthlySchedule(DomainModel):
    """Invoice sent once a month on ``day`` (capped at 28 so it exists in every month)."""

    cadence: Literal["monthly"] = "monthly"
    day: int = Field(ge=1, le=28)


# SEMI-MONTHLY (disabled Dec 2026, not needed for now). Uncomment to restore.
# MonthDay = Annotated[int, Field(ge=1, le=28)]
#
#
# class SemiMonthlySchedule(DomainModel):
#     """Invoice sent twice a month, on the two ``days`` (each 1-28, first < second)."""
#
#     cadence: Literal["semi-monthly"] = "semi-monthly"
#     days: tuple[MonthDay, MonthDay] = (1, 15)
#
#     @model_validator(mode="after")
#     def _days_ascending(self) -> SemiMonthlySchedule:
#         first, second = self.days
#         if first >= second:
#             raise ValueError("semi-monthly days must be two different days, earlier first")
#         return self


class WeeklySchedule(DomainModel):
    """Invoice sent every week on ``weekday``."""

    cadence: Literal["weekly"] = "weekly"
    weekday: Weekday


class EveryNWeeksSchedule(DomainModel):
    """Invoice sent every ``n`` weeks, counting from ``anchor``."""

    cadence: Literal["every_n_weeks"] = "every_n_weeks"
    n: int = Field(ge=2, le=12)
    anchor: date


InvoiceSchedule = Annotated[
    MonthlySchedule | WeeklySchedule | EveryNWeeksSchedule,  # | SemiMonthlySchedule
    Field(discriminator="cadence"),
]
_SCHEDULE_ADAPTER: TypeAdapter[InvoiceSchedule] = TypeAdapter(InvoiceSchedule)


class InvoiceScheduleBook(DomainModel):
    """All students' invoice schedules plus the default for unlisted students."""

    defaults: InvoiceSchedule
    students: dict[str, InvoiceSchedule] = Field(default_factory=dict)

    def schedule_for(self, student_id: str) -> InvoiceSchedule:
        """Return the student's own schedule, or the default."""
        return self.students.get(student_id, self.defaults)

    @classmethod
    def from_config(cls, data: dict[str, Any]) -> InvoiceScheduleBook:
        """Build from the YAML structure: ``defaults`` + a list of flat ``students`` entries.

        Raises ``ValueError`` on duplicate student IDs and pydantic ``ValidationError``
        on malformed schedules.
        """
        defaults = _SCHEDULE_ADAPTER.validate_python(data.get("defaults", {}))
        students: dict[str, InvoiceSchedule] = {}
        for entry in data.get("students") or []:
            entry = dict(entry)
            student_id = str(entry.pop("student_id"))
            if student_id in students:
                raise ValueError(f"duplicate student_id in invoice schedules: {student_id}")
            students[student_id] = _SCHEDULE_ADAPTER.validate_python(entry)
        return cls(defaults=defaults, students=students)


def scheduled_dates(schedule: InvoiceSchedule, start: date, end: date) -> list[date]:
    """List every date in ``[start, end]`` on which an invoice is due under ``schedule``.

    Inputs: a schedule and an inclusive date window.
    Output: ascending list of dates (empty if ``end < start``).
    - monthly: ``day`` of every month in the window;
    - weekly: every ``weekday`` in the window;
    - every n weeks: ``anchor``, then every ``n`` weeks after it. **Never before the
      anchor**: it marks when that student's schedule began (start dates are blank in
      TutorBird, so it is the only "not before" a schedule has).
    """
    if end < start:
        return []
    if isinstance(schedule, MonthlySchedule):
        dates: list[date] = []
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            day = date(year, month, schedule.day)
            if start <= day <= end:
                dates.append(day)
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return dates
    if isinstance(schedule, WeeklySchedule):
        first = start + timedelta(days=(schedule.weekday.weekday_number - start.weekday()) % 7)
        return _every(first, timedelta(weeks=1), end)
    step = timedelta(weeks=schedule.n)
    if start <= schedule.anchor:
        first = schedule.anchor
    else:
        cycles = -(-(start - schedule.anchor).days // step.days)  # round up
        first = schedule.anchor + cycles * step
    return _every(first, step, end)


def _every(first: date, step: timedelta, end: date) -> list[date]:
    """``first``, ``first + step``, ... up to and including ``end``."""
    dates: list[date] = []
    while first <= end:
        dates.append(first)
        first += step
    return dates


class PayPeriod(DomainModel):
    """One staff pay period, inclusive of both ends."""

    start: date
    end: date


def pay_periods(kind: PayPeriodKind, start: date, end: date) -> list[PayPeriod]:
    """List the pay periods overlapping ``[start, end]``.

    Inputs: ``kind``: monthly (1st to last day of the month) or semi-monthly
    (1st-15th, then 16th to last day of the month).
    Output: ascending, non-overlapping, whole periods (not clipped to the window).
    """
    raise NotImplementedError(
        "TODO(task: reconciliation): generate monthly/semi-monthly pay periods"
    )
