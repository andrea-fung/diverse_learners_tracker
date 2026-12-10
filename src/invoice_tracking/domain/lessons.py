"""Lessons from the TutorBird calendar, and which staff member taught each
(docs/PAYMENTS.md section 5.3).

TutorBird writes one calendar event per lesson, titled with who was taught and who
taught it (calendar setting changed 9 Dec 2026):

- one student: ``First Last (Lesson with Staff Name)``;
- several students: ``2 Students (Lesson with Staff Name)``, the students in the notes;
- a cancelled lesson starts with a tag: ``(Absent) First Last (Lesson with Staff Name)``.
  An absent lesson is **billable** (it counts toward the staff member's pay) unless
  TutorBird's attendance for its student that day says "Absent, notice given"
  (decided 9 Dec 2026; ``unbillable_absences``).

The staff name is matched to ``staff.yaml`` (``name`` or ``aliases``; case, accents,
punctuation and spacing ignored). The owner's name (``owner_names`` in ``staff.yaml``)
marks the owner's lessons, which aren't paid through the tracker. A group lesson counts
once. Any other title isn't a lesson; neither is an all-day event.

Pure functions, no I/O. Student and staff names are personal data: never log them.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from invoice_tracking.domain.enums import Confidence, LessonStatus
from invoice_tracking.domain.models import (
    OWNER_TARGET,
    Attendance,
    LessonRecord,
    ParsedMatch,
    RawCalendarEvent,
    Staff,
    Student,
)

__all__ = [
    "Lesson",
    "LessonStatus",
    "LessonTitle",
    "MonthlyAttendance",
    "StaffDirectory",
    "attended_months",
    "lesson_record",
    "person_key",
    "place_lesson",
    "read_lesson_title",
    "unbillable_absences",
]

#: ``Who (Lesson with Staff Name)``; the old ``Who (Lesson)``, with no staff name, still
#: counts as a lesson so it can be reviewed.
_LESSON_TITLE = re.compile(
    r"^\s*(?:\(\s*(?P<tag>absent|cancell?ed)\s*\)\s*)?"
    r"(?P<who>.+?)\s*\(\s*lesson(?:\s+with\s+(?P<staff>[^)]*?))?\s*\)\s*$",
    re.IGNORECASE,
)
#: ``2 Students``: a group lesson.
_GROUP = re.compile(r"^\d+\s+students?$", re.IGNORECASE)


def person_key(name: str) -> str:
    """``name`` for comparing: accents removed, case folded, punctuation and spacing
    ignored ("ANA-MARÍA  LÓPEZ" -> "ana maria lopez")."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", plain.casefold()).split())


@dataclass(frozen=True, slots=True)
class LessonTitle:
    """What a lesson event's title says. ``staff_name`` is None in the old format."""

    staff_name: str | None
    group: bool
    #: Starts with ``(Absent)`` (or ``(Cancelled)``): the lesson didn't happen.
    absent: bool = False
    #: The student's name for a one-student lesson; empty for a group.
    student: str = ""


def read_lesson_title(event: RawCalendarEvent) -> LessonTitle | None:
    """The lesson ``event`` is, or None if it isn't a lesson."""
    if event.all_day:
        return None
    found = _LESSON_TITLE.match(event.title or "")
    if found is None:
        return None
    staff = (found.group("staff") or "").strip() or None
    who = found.group("who").strip()
    group = bool(_GROUP.match(who))
    return LessonTitle(
        staff_name=staff,
        group=group,
        absent=found.group("tag") is not None,
        student="" if group else who,
    )


def lesson_students(event: RawCalendarEvent, title: LessonTitle) -> tuple[str, ...]:
    """Who was taught: the title's name, or for a group the notes' names (one per line
    or comma-separated)."""
    if not title.group:
        return (title.student,) if title.student else ()
    parts = re.split(r"[\n,;]+", event.notes or "")
    return tuple(p.strip() for p in parts if p.strip())


class StaffDirectory:
    """Staff (and the owner) findable by the name a lesson title gives."""

    def __init__(self, roster: Sequence[Staff], owner_names: Iterable[str] = ()) -> None:
        self._by_key: dict[str, set[str]] = defaultdict(set)
        for member in roster:
            for name in (member.name, *member.aliases):
                self._by_key[person_key(name)].add(member.staff_id)
        self._owner = {person_key(name) for name in owner_names}

    def find(self, name: str) -> tuple[str, ...]:
        """IDs of the staff members called ``name`` (usually none or one)."""
        return tuple(sorted(self._by_key.get(person_key(name), ())))

    def is_owner(self, name: str) -> bool:
        return person_key(name) in self._owner


@dataclass(frozen=True, slots=True)
class Lesson:
    """One lesson event and who taught it. ``staff_id`` is set for ``STAFF``, and for
    ``ABSENT`` when the title names a staff member."""

    event: RawCalendarEvent
    status: LessonStatus
    group: bool = False
    staff_id: str | None = None

    @property
    def event_id(self) -> str:
        return self.event.event_id

    @property
    def minutes(self) -> int:
        """The lesson's length: the event's end minus its start."""
        return int((self.event.ends_at - self.event.starts_at).total_seconds() // 60)


def place_lesson(event: RawCalendarEvent, staff: StaffDirectory) -> Lesson | None:
    """The lesson ``event`` is, and who taught it; None if it isn't a lesson."""
    title = read_lesson_title(event)
    if title is None:
        return None
    if title.absent:
        found = staff.find(title.staff_name) if title.staff_name else ()
        member = found[0] if len(found) == 1 else None
        return Lesson(event, LessonStatus.ABSENT, title.group, staff_id=member)
    if title.staff_name is None:
        return Lesson(event, LessonStatus.NO_STAFF, title.group)
    if staff.is_owner(title.staff_name):
        return Lesson(event, LessonStatus.OWNER, title.group)
    found = staff.find(title.staff_name)
    if len(found) == 1:
        return Lesson(event, LessonStatus.STAFF, title.group, staff_id=found[0])
    return Lesson(event, LessonStatus.STAFF_UNKNOWN, title.group)


#: ``LessonRecord.match.rule_id`` per status: which rule placed the lesson.
LESSON_RULES = {status: f"lesson_{status.value}" for status in LessonStatus}


def lesson_record(lesson: Lesson) -> LessonRecord:
    """``lesson`` as stored. A lesson to review keeps its whole title (so the manager can
    tell which it is); the others keep only the teacher's name."""
    title = read_lesson_title(lesson.event)
    teacher = (title.staff_name if title else None) or ""
    if lesson.status.needs_review:
        target, confidence, score, text = None, Confidence.LOW, 0.0, lesson.event.title
    else:
        target = OWNER_TARGET if lesson.status is LessonStatus.OWNER else lesson.staff_id
        confidence, score, text = Confidence.HIGH, 1.0, teacher
    return LessonRecord(
        event_id=lesson.event_id,
        starts_at=lesson.event.starts_at,
        minutes=max(lesson.minutes, 0),
        status=lesson.status,
        group=lesson.group,
        students=lesson_students(lesson.event, title) if title else (),
        match=ParsedMatch(
            target_id=target,
            score=score,
            confidence=confidence,
            source_text=text,
            rule_id=LESSON_RULES[lesson.status],
        ),
    )


def unbillable_absences(
    lessons: Iterable[LessonRecord],
    attendance: Iterable[Attendance],
    students: Iterable[Student],
) -> set[str]:
    """Event IDs of absent lessons that **aren't** billable: every student of the
    lesson has an attendance record that day saying "Absent, notice given". Matched by
    the student's name (lesson title or notes vs. the students Table) and the lesson's
    local date. An absent lesson with no such record is billable."""
    notice = _notice_given(attendance, students)
    unbillable: set[str] = set()
    for lesson in lessons:
        if lesson.status is not LessonStatus.ABSENT or not lesson.students:
            continue
        day = lesson.starts_at.astimezone().date()
        if all((person_key(name), day) in notice for name in lesson.students):
            unbillable.add(lesson.event_id)
    return unbillable


@dataclass(frozen=True, slots=True)
class MonthlyAttendance:
    """Who had a lesson in which month, from the calendar (``attended_months``).
    Months are the first day of the month, in local time."""

    #: ``(student ID, month)`` for every billable lesson: taught, or absent without
    #: notice.
    attended: frozenset[tuple[str, date]]
    #: Months with any lesson at all (absent included): the calendar covers them.
    covered: frozenset[date]


def attended_months(
    lessons: Iterable[LessonRecord],
    students: Iterable[Student],
    attendance: Iterable[Attendance] = (),
) -> MonthlyAttendance:
    """Which students had a billable lesson in which month: any lesson not marked
    ``(Absent)``, whoever taught it (owner, or still under review), or an ``(Absent)``
    lesson unless that student's attendance that day says "Absent, notice given" (the
    rule staff pay uses, ``unbillable_absences``, applied per student). Students are
    found by name (lesson title or group notes vs. the students Table)."""
    students = list(students)
    notice = _notice_given(attendance, students)
    ids: dict[str, list[str]] = defaultdict(list)
    for student in students:
        ids[person_key(student.display_name)].append(student.student_id)
    attended: set[tuple[str, date]] = set()
    covered: set[date] = set()
    for lesson in lessons:
        day = lesson.starts_at.astimezone().date()
        month = day.replace(day=1)
        covered.add(month)
        for name in lesson.students:
            key = person_key(name)
            if lesson.status is LessonStatus.ABSENT and (key, day) in notice:
                continue  # absent with notice: not billable
            attended.update((sid, month) for sid in ids.get(key, ()))
    return MonthlyAttendance(frozenset(attended), frozenset(covered))


def _notice_given(
    attendance: Iterable[Attendance], students: Iterable[Student]
) -> set[tuple[str, date]]:
    """``(student name key, day)`` for every "Absent, notice given" record."""
    names = {s.student_id: person_key(s.display_name) for s in students}
    return {
        (names[a.student_id], day)
        for a in attendance
        if a.notice_given and a.student_id in names
        for day in a.lesson_days
    }


def counts_toward_pay(lesson: LessonRecord, unbillable: set[str]) -> bool:
    """Taught by a staff member, or absent with a staff member named and billable."""
    if lesson.match.target_id in (None, OWNER_TARGET):
        return False
    if lesson.status is LessonStatus.ABSENT:
        return lesson.event_id not in unbillable
    return lesson.counts_toward_pay
