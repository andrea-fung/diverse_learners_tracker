"""Lessons from the TutorBird calendar (docs/PAYMENTS.md section 5.3). Fictional names."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from invoice_tracking.domain.enums import Confidence, Source
from invoice_tracking.domain.lessons import (
    LessonStatus,
    LessonTitle,
    StaffDirectory,
    attended_months,
    lesson_record,
    person_key,
    place_lesson,
    read_lesson_title,
)
from invoice_tracking.domain.models import (
    Attendance,
    LessonRecord,
    ParsedMatch,
    RawCalendarEvent,
    SourceRef,
    Staff,
    Student,
)

START = datetime(2026, 11, 3, 16, 0, tzinfo=UTC)
ROSTER = [
    Staff(staff_id="t1", name="Casey Tutor", aliases=("Case",)),
    Staff(staff_id="t2", name="Ana-María López"),
    Staff(staff_id="t3", name="Sam Same"),
    Staff(staff_id="t4", name="Other Person", aliases=("Sam Same",)),
]


def _event(title: str, *, minutes: int = 60, all_day: bool = False) -> RawCalendarEvent:
    return RawCalendarEvent(
        event_id="e1",
        calendar_name="Lessons",
        starts_at=START,
        ends_at=START + timedelta(minutes=minutes),
        title=title,
        notes="- Alex Example\n- Jamie Sample",
        all_day=all_day,
    )


@pytest.fixture
def staff() -> StaffDirectory:
    return StaffDirectory(ROSTER, owner_names=["Pat Owner"])


def test_person_key_ignores_case_accents_punctuation_and_spacing() -> None:
    assert person_key("ANA-MARÍA  LÓPEZ") == "ana maria lopez"
    assert person_key(" O'Neil, Pat_ ") == "o neil pat"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "Alex Example (Lesson with Casey Tutor)",
            LessonTitle("Casey Tutor", group=False, student="Alex Example"),
        ),
        (
            "Alex Example (lesson WITH  Casey Tutor ) ",
            LessonTitle("Casey Tutor", group=False, student="Alex Example"),
        ),
        ("2 Students (Lesson with Casey Tutor)", LessonTitle("Casey Tutor", group=True)),
        (
            "(Absent) Alex Example (Lesson with Casey Tutor)",
            LessonTitle("Casey Tutor", group=False, absent=True, student="Alex Example"),
        ),
        ("(Cancelled) 3 Students (Lesson)", LessonTitle(None, group=True, absent=True)),
        ("Alex Example (Lesson)", LessonTitle(None, group=False, student="Alex Example")),
        ("Staff meeting", None),
        ("Alex Example (Lesson with Casey Tutor) moved", None),
        ("", None),
    ],
)
def test_read_lesson_title(title: str, expected: LessonTitle | None) -> None:
    assert read_lesson_title(_event(title)) == expected


def test_all_day_events_are_not_lessons() -> None:
    assert read_lesson_title(_event("Alex Example (Lesson with Casey Tutor)", all_day=True)) is None


@pytest.mark.parametrize(
    "title",
    [
        "Alex Example (Lesson with casey tutor)",
        "Alex Example (Lesson with Case)",  # an alias
        "2 Students (Lesson with Casey Tutor)",  # a group lesson counts once
    ],
)
def test_staff_lesson(staff: StaffDirectory, title: str) -> None:
    lesson = place_lesson(_event(title, minutes=45), staff)
    assert lesson is not None
    assert lesson.status is LessonStatus.STAFF
    assert lesson.staff_id == "t1"
    assert lesson.minutes == 45
    assert lesson.event_id == "e1"


def test_name_matches_without_accents(staff: StaffDirectory) -> None:
    lesson = place_lesson(_event("Alex Example (Lesson with Ana Maria Lopez)"), staff)
    assert lesson is not None
    assert lesson.staff_id == "t2"


def test_owner_lesson(staff: StaffDirectory) -> None:
    lesson = place_lesson(_event("2 Students (Lesson with PAT OWNER)"), staff)
    assert lesson is not None
    assert lesson.status is LessonStatus.OWNER
    assert lesson.group
    assert lesson.staff_id is None


@pytest.mark.parametrize(
    ("title", "status"),
    [
        ("Alex Example (Lesson with Nobody Known)", LessonStatus.STAFF_UNKNOWN),
        ("Alex Example (Lesson with Sam Same)", LessonStatus.STAFF_UNKNOWN),  # two people
        ("Alex Example (Lesson)", LessonStatus.NO_STAFF),
    ],
)
def test_unplaced_lessons_go_to_review(
    staff: StaffDirectory, title: str, status: LessonStatus
) -> None:
    lesson = place_lesson(_event(title), staff)
    assert lesson is not None
    assert lesson.status is status
    assert lesson.staff_id is None


def test_absent_lesson_keeps_the_staff_member_but_isnt_taught(staff: StaffDirectory) -> None:
    lesson = place_lesson(_event("(Absent) Alex Example (Lesson with Casey Tutor)"), staff)
    assert lesson is not None
    assert lesson.status is LessonStatus.ABSENT
    assert lesson.staff_id == "t1"


def test_other_events_are_not_lessons(staff: StaffDirectory) -> None:
    assert place_lesson(_event("Dentist"), staff) is None


@pytest.mark.parametrize(
    ("text", "notice"),
    [
        ("Absent, notice given", True),
        ("ABSENT - NOTICE GIVEN", True),
        ("Absent", False),
        ("Present", False),
        ("Unrecorded", False),
        ("", False),
    ],
)
def test_attendance_notice_given(text: str, notice: bool) -> None:
    row = Attendance(student_id="s1", event_on=date(2026, 11, 5), attendance=text)
    assert row.notice_given is notice


def test_attendance_lesson_days_include_the_localdate() -> None:
    late = datetime(2026, 11, 6, 3, 0, tzinfo=UTC)  # evening of the 5th in the Americas
    row = Attendance(student_id="s1", event_on=date(2026, 11, 6), event_at=late)
    assert row.lesson_days == {date(2026, 11, 6), late.astimezone().date()}


def test_lesson_students_from_title_or_group_notes(staff: StaffDirectory) -> None:
    single = place_lesson(_event("(Absent) Alex Example (Lesson with Casey Tutor)"), staff)
    assert single is not None
    assert lesson_record(single).students == ("Alex Example",)
    group_event = _event("2 Students (Lesson with Casey Tutor)").model_copy(
        update={"notes": "Alex Example\nJordan Sample, "}
    )
    group = place_lesson(group_event, staff)
    assert group is not None
    assert lesson_record(group).students == ("Alex Example", "Jordan Sample")


# ---- attended_months: which students had a lesson in which month


def _lesson(event_id: str, when: datetime, status: LessonStatus, *names: str) -> LessonRecord:
    return LessonRecord(
        event_id=event_id,
        starts_at=when,
        minutes=60,
        status=status,
        group=len(names) > 1,
        students=names,
        match=ParsedMatch(
            target_id=None, score=1.0, confidence=Confidence.HIGH, source_text="", rule_id="t"
        ),
    )


def _student(student_id: str, name: str) -> Student:
    return Student(
        student_id=student_id,
        display_name=name,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
    )


def test_attended_months_counts_billable_lessons() -> None:
    """Any lesson counts, an absent one too unless notice was given."""
    students = [
        _student("s1", "Alex Example"),
        _student("s2", "Jamie Sample"),
        _student("s3", "Riley Test"),
    ]
    later = START + timedelta(days=30)
    lessons = [
        _lesson("e1", START, LessonStatus.OWNER, "ALEX  EXAMPLE"),  # name compared loosely
        _lesson("e2", START, LessonStatus.ABSENT, "Jamie Sample"),  # no notice: billable
        _lesson("e3", START, LessonStatus.ABSENT, "Riley Test"),  # notice given
        _lesson("e4", later, LessonStatus.NO_STAFF, "Riley Test"),
        _lesson("e5", START, LessonStatus.STAFF, "Nobody Known"),
    ]
    notice = Attendance(student_id="s3", event_on=START.date(), attendance="Absent, notice given")
    found = attended_months(lessons, students, [notice])
    assert found.attended == {
        ("s1", date(2026, 11, 1)),
        ("s2", date(2026, 11, 1)),
        ("s3", date(2026, 12, 1)),
    }
    assert found.covered == {date(2026, 11, 1), date(2026, 12, 1)}


def test_attended_months_notice_is_per_student() -> None:
    """In an absent group lesson, only the student who gave notice drops out."""
    students = [_student("s1", "Alex Example"), _student("s2", "Jamie Sample")]
    group = _lesson("g", START, LessonStatus.ABSENT, "Alex Example", "Jamie Sample")
    notice = Attendance(student_id="s1", event_on=START.date(), attendance="Absent, notice given")
    assert attended_months([group], students, [notice]).attended == {("s2", date(2026, 11, 1))}


def test_attended_months_reads_group_lessons() -> None:
    students = [_student("s1", "Alex Example"), _student("s2", "Jamie Sample")]
    group = _lesson("g", START, LessonStatus.STAFF, "Alex Example", "Jamie Sample")
    assert attended_months([group], students).attended == {
        ("s1", date(2026, 11, 1)),
        ("s2", date(2026, 11, 1)),
    }
