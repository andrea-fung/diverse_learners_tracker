from __future__ import annotations

import pytest

from invoice_tracking.domain.enums import Confidence, Source
from invoice_tracking.domain.models import SourceRef, Student
from invoice_tracking.matching.matcher import (
    FuzzyMatcher,
    confidence_for,
    student_name_candidates,
)
from invoice_tracking.matching.rules import Thresholds
from invoice_tracking.settings import Settings, load_config

T = Thresholds(accept=0.85, review=0.6)


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (1.0, Confidence.HIGH),
        (0.85, Confidence.HIGH),
        (0.84, Confidence.MEDIUM),
        (0.6, Confidence.MEDIUM),
        (0.59, Confidence.LOW),
        (0.0, Confidence.LOW),
    ],
)
def test_confidence_buckets(score: float, expected: Confidence) -> None:
    assert confidence_for(score, T) is expected


def test_score_out_of_range_rejected() -> None:
    with pytest.raises(ValueError, match=r"within 0\.\.1"):
        confidence_for(1.2, T)


def test_alias_match_is_high_confidence(settings: Settings) -> None:
    matcher = FuzzyMatcher(load_config(settings).matching)
    match = matcher.match_name(
        "Mo",
        {"staff-002": ["Morgan Teacher", "Morgan", "Mo"]},
        rule_id="paid_name",
        source_text="paid Mo",
    )
    assert match.target_id == "staff-002"
    assert match.confidence is Confidence.HIGH
    assert not match.needs_review


# ---- match_name, with fictional names


@pytest.fixture
def matcher(settings: Settings) -> FuzzyMatcher:
    return FuzzyMatcher(load_config(settings).matching)


def _student(student_id: str, name: str) -> Student:
    return Student(
        student_id=student_id,
        display_name=name,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
    )


SIBLINGS = student_name_candidates(
    [_student("s-alex", "Alex Example"), _student("s-jamie", "Jamie Example")]
)


def _match(matcher: FuzzyMatcher, fragment: str, candidates: object = SIBLINGS):  # type: ignore[no-untyped-def]
    return matcher.match_name(
        fragment,
        candidates,  # type: ignore[arg-type]
        rule_id="attachment_name",
        source_text=f"Invoice to {fragment}_October 2026.pdf",
    )


def test_student_name_candidates_add_the_first_name() -> None:
    assert SIBLINGS == {
        "s-alex": ("Alex Example", "Alex"),
        "s-jamie": ("Jamie Example", "Jamie"),
    }
    assert student_name_candidates([_student("s1", "  Robin  ")]) == {"s1": ("Robin",)}


@pytest.mark.parametrize("fragment", ["Alex", "alex", " Alex ", "ALEX EXAMPLE", "Example, Alex"])
def test_first_or_full_name_in_any_case_or_order_is_high(
    matcher: FuzzyMatcher, fragment: str
) -> None:
    match = _match(matcher, fragment)
    assert (match.target_id, match.confidence, match.score) == ("s-alex", Confidence.HIGH, 1.0)
    assert match.rule_id == "attachment_name"
    assert match.source_text == f"Invoice to {fragment}_October 2026.pdf"


def test_small_typo_in_a_first_name_is_still_high(matcher: FuzzyMatcher) -> None:
    candidates = student_name_candidates([_student("s-m", "Morgan Sample")])
    assert _match(matcher, "Morgn", candidates).confidence is Confidence.HIGH  # 0.91


def test_bigger_typo_goes_to_review_with_a_suggestion(matcher: FuzzyMatcher) -> None:
    candidates = student_name_candidates([_student("s-j", "Jordan Sample")])
    match = _match(matcher, "Jordon", candidates)  # 0.83 against the first name
    assert (match.target_id, match.confidence) == ("s-j", Confidence.MEDIUM)
    assert match.needs_review


def test_no_close_name_is_no_match(matcher: FuzzyMatcher) -> None:
    match = _match(matcher, "Taylor")
    assert (match.target_id, match.confidence) == (None, Confidence.LOW)
    assert match.needs_review


def test_tie_between_two_people_goes_to_review(matcher: FuzzyMatcher) -> None:
    """The family name alone fits both siblings equally."""
    match = _match(matcher, "Example")
    assert match.confidence is Confidence.MEDIUM
    assert match.score == 1.0
    assert match.needs_review


def test_no_candidates_is_no_match(matcher: FuzzyMatcher) -> None:
    match = _match(matcher, "Alex", {})
    assert (match.target_id, match.confidence, match.score) == (None, Confidence.LOW, 0.0)


def test_empty_fragment_is_no_match(matcher: FuzzyMatcher) -> None:
    assert _match(matcher, "  ").target_id is None
