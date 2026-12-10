"""Grouping students into households by family email (docs/adr/0015). Fictional data."""

from __future__ import annotations

import pytest

from invoice_tracking.domain.enums import Source
from invoice_tracking.domain.households import (
    HouseholdIndex,
    apply_parent_names,
    households_missing_parent_name,
    near_duplicate_emails,
    normalize_email,
    normalize_name,
    parent_names_replaced,
)
from invoice_tracking.domain.models import SourceRef, Student
from tests.fakes.fixtures import load_models


def _student(
    student_id: str, family_id: str | None, email: str | None, parent: str | None = None
) -> Student:
    return Student(
        student_id=student_id,
        display_name=f"Student {student_id}",
        family_id=family_id,
        family_email=email,
        parent_contact_name=parent,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Parent@Example.TEST ", "parent@example.test"),
        ("555-0100", None),  # TutorBird lets a phone number into the Email field
        ("", None),
        (None, None),
        ("no-domain@", None),
    ],
)
def test_normalize_email(raw: str | None, expected: str | None) -> None:
    assert normalize_email(raw) == expected


def test_siblings_split_across_family_ids_are_joined_by_email() -> None:
    index = HouseholdIndex.build(
        [
            _student("s1", "fam-b", "pat@example.test"),
            _student("s2", "fam-a", "PAT@example.test"),  # same address, other case
        ]
    )
    assert index.by_student == {"s1": "fam-a", "s2": "fam-a"}  # smallest family ID
    assert index.by_family == {"fam-a": "fam-a", "fam-b": "fam-a"}
    assert index.members == {"fam-a": ("s1", "s2")}


def test_shared_family_id_still_groups_when_emails_differ() -> None:
    index = HouseholdIndex.build(
        [_student("s1", "fam-a", "one@example.test"), _student("s2", "fam-a", None)]
    )
    assert index.members == {"fam-a": ("s1", "s2")}
    assert index.household_for_email("ONE@example.test") == "fam-a"


def test_links_are_transitive() -> None:
    """s1-s2 share an email, s2-s3 share a family ID: all one household."""
    index = HouseholdIndex.build(
        [
            _student("s1", "fam-c", "pat@example.test"),
            _student("s2", "fam-b", "pat@example.test"),
            _student("s3", "fam-b", "other@example.test"),
        ]
    )
    assert index.members == {"fam-b": ("s1", "s2", "s3")}


def test_students_without_email_stay_with_their_family_id() -> None:
    index = HouseholdIndex.build(
        [_student("s1", "fam-a", None), _student("s2", "fam-b", "555-0100")]
    )
    assert index.members == {"fam-a": ("s1",), "fam-b": ("s2",)}
    assert index.by_email == {}


def test_student_with_no_family_id_and_no_email_is_its_own_household() -> None:
    index = HouseholdIndex.build([_student("s9", None, None)])
    assert index.by_student == {"s9": "s9"}


def test_unknown_email_has_no_household() -> None:
    index = HouseholdIndex.build([_student("s1", "fam-a", "pat@example.test")])
    assert index.household_for_email("someone@example.test") is None
    assert index.household_for_email("not an email") is None


def test_fixture_siblings_form_one_household() -> None:
    students = load_models("tutorbird/students.json", Student)
    index = HouseholdIndex.build(students)
    assert index.by_student["TB-S-0001"] == index.by_student["TB-S-0004"]


def test_household_ids_are_never_email_addresses() -> None:
    index = HouseholdIndex.build([_student("s1", None, "pat@example.test")])
    assert all("@" not in household for household in index.members)


def test_near_duplicate_finds_swapped_letters() -> None:
    emails = ["robin.ashworth@example.test", "robin.ashowrth@example.test"]
    assert near_duplicate_emails(emails) == [
        ("robin.ashowrth@example.test", "robin.ashworth@example.test")
    ]


@pytest.mark.parametrize(
    "emails",
    [
        ["robin.ashworth@example.test", "ROBIN.ashworth@example.test "],  # same address
        ["robin.ashworth@example.test", "robin.ashworth@example.org"],  # other domain
        ["ann@example.test", "anna@example.test"],  # too short to judge
        ["robin.ashworth@example.test", "casey.lindqvist@example.test"],  # unrelated
        ["robin.ashworth@example.test", None, "555-0100"],  # nothing to compare
    ],
)
def test_near_duplicate_ignores(emails: list[str | None]) -> None:
    assert near_duplicate_emails(emails) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Robin   ASHWORTH ", "robin ashworth"),
        ("Robin", None),  # one word: too weak to link families
        ("", None),
        (None, None),
    ],
)
def test_normalize_name(raw: str | None, expected: str | None) -> None:
    assert normalize_name(raw) == expected


def test_same_parent_name_joins_families_with_different_emails() -> None:
    """The real case: a mistyped email split siblings, but the parent name matches."""
    index = HouseholdIndex.build(
        [
            _student("s1", "fam-b", "robin.ashworth@example.test", "Robin Ashworth"),
            _student("s2", "fam-a", "robin.ashowrth@example.test", "robin  ashworth"),
        ]
    )
    assert index.members == {"fam-a": ("s1", "s2")}


def test_first_name_alone_does_not_join_families() -> None:
    index = HouseholdIndex.build(
        [_student("s1", "fam-a", None, "Robin"), _student("s2", "fam-b", None, "Robin")]
    )
    assert index.members == {"fam-a": ("s1",), "fam-b": ("s2",)}


def test_different_parent_names_stay_apart() -> None:
    index = HouseholdIndex.build(
        [
            _student("s1", "fam-a", None, "Robin Ashworth"),
            _student("s2", "fam-b", None, "Casey Lindqvist"),
        ]
    )
    assert len(index.members) == 2


def test_group_returns_each_households_students_sorted() -> None:
    students = [
        _student("s3", "fam-c", None),
        _student("s2", "fam-b", "pat@example.test"),
        _student("s1", "fam-a", "pat@example.test"),
    ]
    grouped = HouseholdIndex.build(students).group(students)
    assert {h: [s.student_id for s in members] for h, members in grouped.items()} == {
        "fam-a": ["s1", "s2"],
        "fam-c": ["s3"],
    }


def test_group_rejects_a_student_the_index_has_not_seen() -> None:
    index = HouseholdIndex.build([_student("s1", "fam-a", None)])
    with pytest.raises(KeyError):
        index.group([_student("s9", "fam-z", None)])


def test_zapier_invoice_family_id_maps_to_its_household() -> None:
    index = HouseholdIndex.build(
        [_student("s1", "fam-b", "pat@example.test"), _student("s2", "fam-a", "pat@example.test")]
    )
    assert index.household_for_family("fam-b") == "fam-a"  # split sibling's account
    assert index.household_for_family("fam-unknown") is None


def _kid(sid: str, family: str, *, parent: str | None = None, active: bool = True) -> Student:
    return Student(
        student_id=sid,
        display_name=f"Kid {sid}",
        family_id=family,
        parent_contact_name=parent,
        active=active,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


def test_households_missing_parent_name() -> None:
    students = [
        _kid("a1", "fam-a"),
        _kid("a2", "fam-a", parent="Pat Example"),  # a sibling's name covers the family
        _kid("b1", "fam-b", parent="  "),  # blank counts as missing
        _kid("b2", "fam-b", active=False),
        _kid("c1", "fam-c", active=False),  # no active student: not asked
    ]
    missing = households_missing_parent_name(students)
    assert list(missing) == ["fam-b"]
    assert [s.student_id for s in missing["fam-b"]] == ["b1"]  # active students only
    assert households_missing_parent_name([]) == {}


# ---- parent names typed in review (apply_parent_names)


def test_typed_parent_name_fills_every_sibling() -> None:
    students = [_student("s1", "f1", "a@example.test"), _student("s2", "f2", "a@example.test")]
    filled = apply_parent_names(students, {"f1": "Pat Parent"})
    assert [s.parent_contact_name for s in filled] == ["Pat Parent", "Pat Parent"]
    assert households_missing_parent_name(filled) == {}


def test_tutorbird_parent_name_wins_over_a_typed_one() -> None:
    students = [
        _student("s1", "f1", "a@example.test", "From Tutorbird"),
        _student("s2", "f1", None),
        _student("s3", "f3", None),
    ]
    filled = apply_parent_names(students, {"f1": "Typed Name", "f3": "Other Parent"})
    assert [s.parent_contact_name for s in filled] == ["From Tutorbird", None, "Other Parent"]


def test_no_typed_names_changes_nothing() -> None:
    students = [_student("s1", "f1", None)]
    assert apply_parent_names(students, {}) == students
    assert apply_parent_names(students, {"f1": "   "}) == students


def test_parent_names_replaced_once_tutorbird_has_one() -> None:
    students = [
        _student("s1", "f1", None, "From Tutorbird"),
        _student("s2", "f2", None),
    ]
    typed = {"f1": "Typed One", "f2": "Typed Two", "gone": "No Such Family"}
    assert parent_names_replaced(students, typed) == {"f1"}
    assert parent_names_replaced(students, {}) == set()
