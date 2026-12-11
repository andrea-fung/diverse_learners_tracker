"""Saving staff.yaml and payment_method.yaml from the Operations tab
(docs/OPERATIONS_TAB.md sections 3, 4 and 6)."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from invoice_tracking.config_edit import (
    StaleFileError,
    next_staff_id,
    read_cash_families_file,
    read_staff_file,
    save_cash_families_file,
    save_staff_file,
    staff_problems,
)
from invoice_tracking.domain.lessons import StaffDirectory, place_lesson
from invoice_tracking.domain.models import RawCalendarEvent, Staff
from invoice_tracking.settings import ConfigError, load_cash_families
from tests.fakes.fixtures import REPO_ROOT

DEFAULTS = REPO_ROOT / "config"
NOW = datetime(2026, 12, 11, 14, 5)


def _staff(staff_id: str, name: str, **extra: object) -> Staff:
    return Staff.model_validate({"staff_id": staff_id, "name": name, **extra})


@pytest.fixture
def staff_file(tmp_path: Path) -> Path:
    path = tmp_path / "staff.yaml"
    path.write_text((DEFAULTS / "staff.example.yaml").read_text())
    return path


def test_staff_save_round_trips_with_the_header(staff_file: Path) -> None:
    current = read_staff_file(staff_file)
    added = _staff(
        next_staff_id(current.staff),
        'Kim "KJ" Lee',
        aliases=("KJ",),
        hourly_wage=Decimal("27.5"),
        payee_names=("Kim J Lee",),
    )
    roster = [*current.staff, added]
    save_staff_file(
        staff_file,
        current.owner_names,
        roster,
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
        now=NOW,
    )
    again = read_staff_file(staff_file)
    assert again.staff == tuple(roster)
    assert again.owner_names == current.owner_names
    text = staff_file.read_text()
    assert text.startswith("# Staff roster.\n")  # the example's header, not its example note
    assert "FICTIONAL EXAMPLE" not in text
    assert "Copy to config/staff.yaml" not in text
    assert "has_left" in text  # the header explains every field
    assert "hourly_wage: 27.50" in text
    assert "# No wage yet" not in text  # comments between entries aren't kept


def test_a_new_staff_member_gets_the_next_free_id() -> None:
    roster = [_staff("staff-001", "A"), _staff("staff-007", "B"), _staff("custom", "C")]
    assert next_staff_id(roster) == "staff-008"
    assert next_staff_id([]) == "staff-001"


def test_an_edited_member_keeps_their_id(staff_file: Path) -> None:
    current = read_staff_file(staff_file)
    first = current.staff[0]
    renamed = first.model_copy(update={"name": "Andrea Fong-Lee"})
    save_staff_file(
        staff_file,
        current.owner_names,
        [renamed, *current.staff[1:]],
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
    )
    assert read_staff_file(staff_file).staff[0].staff_id == first.staff_id


def test_save_makes_a_backup_and_keeps_the_file_owner_only(staff_file: Path) -> None:
    before = staff_file.read_text()
    current = read_staff_file(staff_file)
    backup = save_staff_file(
        staff_file,
        current.owner_names,
        current.staff,
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
        now=NOW,
    )
    assert backup == staff_file.parent / "backup" / "staff.yaml.20261211-140500"
    assert backup.read_text() == before
    assert stat.S_IMODE(staff_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert not list(staff_file.parent.glob(".*.tmp"))


@pytest.mark.parametrize(
    ("owners", "roster", "message"),
    [
        ((), [_staff("a", "Kim Lee"), _staff("b", "kim  LEE")], "two staff members"),
        ((), [_staff("a", "Kim Lee"), _staff("b", "Jo", aliases=("Kim Lee",))], "two staff"),
        ((), [_staff("a", "Kim"), _staff("b", "Jo", payee_names=("KIM",))], "two staff"),
        (("Pat Owner",), [_staff("a", "Kim", aliases=("pat owner",))], "owner's name"),
    ],
)
def test_a_rejected_roster_writes_nothing(
    staff_file: Path, owners: tuple[str, ...], roster: list[Staff], message: str
) -> None:
    before = staff_file.read_text()
    current = read_staff_file(staff_file)
    assert any(message in p for p in staff_problems(owners, roster))
    with pytest.raises(ConfigError, match=message):
        save_staff_file(
            staff_file, owners, roster, read_mtime_ns=current.mtime_ns, defaults_dir=DEFAULTS
        )
    assert staff_file.read_text() == before
    assert not (staff_file.parent / "backup").exists()


@pytest.mark.parametrize("wage", ["-1", "25.555"])
def test_a_wage_the_model_rejects_never_reaches_the_file(wage: str) -> None:
    with pytest.raises(ValueError, match="hourly_wage"):
        _staff("a", "Kim", hourly_wage=Decimal(wage))


def test_one_persons_name_may_repeat_as_their_own_payee_name() -> None:
    assert staff_problems((), [_staff("a", "Kim Lee", payee_names=("Kim Lee",))]) == []


def test_a_file_changed_since_it_was_read_is_not_overwritten(staff_file: Path) -> None:
    current = read_staff_file(staff_file)
    staff_file.write_text(staff_file.read_text() + "\n# edited by hand\n")
    os.utime(staff_file, ns=(1, 1))  # a different modification time, for sure
    with pytest.raises(StaleFileError, match="changed outside the dashboard"):
        save_staff_file(
            staff_file,
            current.owner_names,
            current.staff,
            read_mtime_ns=current.mtime_ns,
            defaults_dir=DEFAULTS,
        )
    assert staff_file.read_text().endswith("# edited by hand\n")


def test_has_left_is_saved_and_they_still_match_their_lessons(staff_file: Path) -> None:
    current = read_staff_file(staff_file)
    left = current.staff[1].model_copy(update={"has_left": True})
    roster = [current.staff[0], left, *current.staff[2:]]
    save_staff_file(
        staff_file,
        current.owner_names,
        roster,
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
    )
    again = read_staff_file(staff_file)
    assert [m.has_left for m in again.staff] == [False, True, False]
    event = RawCalendarEvent(
        event_id="e1",
        title=f"Alex Example (Lesson with {left.name})",
        starts_at=datetime(2026, 12, 1, 16, tzinfo=UTC),
        ends_at=datetime(2026, 12, 1, 17, tzinfo=UTC),
        calendar_name="Lessons",
    )
    lesson = place_lesson(event, StaffDirectory(again.staff, again.owner_names))
    assert lesson is not None
    assert lesson.staff_id == left.staff_id


@pytest.fixture
def cash_file(tmp_path: Path) -> Path:
    path = tmp_path / "payment_method.yaml"
    path.write_text((DEFAULTS / "payment_method.example.yaml").read_text())
    return path


def test_cash_families_round_trip_with_their_notes(cash_file: Path) -> None:
    current = read_cash_families_file(cash_file)
    assert current.families == (
        ("fml_ABC123", "Example family, pays by cheque"),
        ("fml_XYZ789", "Sample family, pays cash"),
    )
    families = [("fml_ABC123", 'Kamani "K" (Aiden)'), ("fml_NEW", "")]
    save_cash_families_file(
        cash_file, families, read_mtime_ns=current.mtime_ns, defaults_dir=DEFAULTS
    )
    again = read_cash_families_file(cash_file)
    assert again.families == tuple(families)
    assert load_cash_families(cash_file) == ("fml_ABC123", "fml_NEW")
    assert cash_file.read_text().startswith("# Families who pay by cash or cheque.\n")


def test_no_cash_families_is_an_empty_list(cash_file: Path) -> None:
    current = read_cash_families_file(cash_file)
    save_cash_families_file(cash_file, [], read_mtime_ns=current.mtime_ns, defaults_dir=DEFAULTS)
    assert read_cash_families_file(cash_file).families == ()
    assert "cash_or_cheque: []" in cash_file.read_text()


def test_a_missing_cash_file_is_created_without_a_backup(tmp_path: Path) -> None:
    path = tmp_path / "payment_method.yaml"
    current = read_cash_families_file(path)
    assert current == read_cash_families_file(path)
    assert current.mtime_ns is None
    backup = save_cash_families_file(
        path, [("fml_A", "A")], read_mtime_ns=None, defaults_dir=DEFAULTS
    )
    assert backup is None
    assert load_cash_families(path) == ("fml_A",)


def test_a_family_listed_twice_writes_nothing(cash_file: Path) -> None:
    before = cash_file.read_text()
    current = read_cash_families_file(cash_file)
    with pytest.raises(ConfigError, match="twice"):
        save_cash_families_file(
            cash_file,
            [("fml_A", ""), ("fml_A", "again")],
            read_mtime_ns=current.mtime_ns,
            defaults_dir=DEFAULTS,
        )
    assert cash_file.read_text() == before


def test_the_header_falls_back_when_the_example_is_missing(cash_file: Path, tmp_path: Path) -> None:
    current = read_cash_families_file(cash_file)
    save_cash_families_file(
        cash_file, [], read_mtime_ns=current.mtime_ns, defaults_dir=tmp_path / "nowhere"
    )
    assert cash_file.read_text().startswith("# Families who pay by cash or cheque")


def test_two_saves_in_one_second_keep_both_backups(staff_file: Path) -> None:
    first = staff_file.read_text()
    current = read_staff_file(staff_file)
    one = save_staff_file(
        staff_file,
        current.owner_names,
        current.staff[:2],
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
        now=NOW,
    )
    current = read_staff_file(staff_file)
    two = save_staff_file(
        staff_file,
        current.owner_names,
        current.staff[:1],
        read_mtime_ns=current.mtime_ns,
        defaults_dir=DEFAULTS,
        now=NOW,
    )
    assert one is not None
    assert two is not None
    assert two.name == "staff.yaml.20261211-140500-2"
    assert one.read_text() == first
    assert len(read_staff_file(two).staff) == 2
