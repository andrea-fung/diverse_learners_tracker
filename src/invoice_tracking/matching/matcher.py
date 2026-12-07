"""Fuzzy matcher: maps a messy name fragment to a known student or staff member.

Uses rapidfuzz for scoring. Thresholds and patterns come from ``MatchingRules``.
The matcher never decides acceptance on its own terms: ``confidence_for`` turns a
score into a ``Confidence`` bucket, and anything below HIGH is flagged for review.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from rapidfuzz import fuzz, utils

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.models import ParsedMatch, Student
from invoice_tracking.matching.rules import MatchingRules, Thresholds


def student_name_candidates(students: Iterable[Student]) -> dict[str, tuple[str, ...]]:
    """``{student_id: (full name, first name)}`` for ``match_name``.

    The first name is its own candidate because filenames usually use first names
    only, and a misspelled first name scores well against the first name alone but
    badly against the full name ("Jordon": 0.83 vs "Jordan", 0.53 vs "Jordan Sample").
    """
    candidates: dict[str, tuple[str, ...]] = {}
    for student in students:
        full = " ".join(student.display_name.split())
        first = full.split(" ", 1)[0]
        candidates[student.student_id] = (full, first) if first != full else (full,)
    return candidates


def confidence_for(score: float, thresholds: Thresholds) -> Confidence:
    """Bucket a 0..1 similarity score using the configured thresholds."""
    if not 0.0 <= score <= 1.0:
        raise ValueError(f"score must be within 0..1, got {score}")
    if score >= thresholds.accept:
        return Confidence.HIGH
    if score >= thresholds.review:
        return Confidence.MEDIUM
    return Confidence.LOW


class FuzzyMatcher:
    """Matches free text against a set of candidate names.

    Inputs: ``MatchingRules`` (thresholds) at construction. ``match_name`` takes the
    text fragment and the candidates.
    Output: a ``ParsedMatch`` whose ``needs_review`` tells callers whether to route it
    to the review queue.
    """

    def __init__(self, rules: MatchingRules) -> None:
        self._rules = rules

    @property
    def thresholds(self) -> Thresholds:
        return self._rules.thresholds

    def match_name(
        self,
        fragment: str,
        candidates: Mapping[str, Sequence[str]],
        *,
        rule_id: str,
        source_text: str,
    ) -> ParsedMatch:
        """Find the best candidate for ``fragment``.

        Args:
            fragment: the name-ish text captured by a pattern, e.g. ``"Sarah"``.
            candidates: ``{entity_id: [full name, *aliases]}``.
            rule_id: ID of the pattern rule that captured ``fragment``.
            source_text: the full original text, kept for audit and review.

        Returns:
            ``ParsedMatch`` with ``target_id=None`` (LOW) if no candidate scores at
            least ``thresholds.review``. Otherwise the best candidate, HIGH or MEDIUM by
            ``confidence_for``; a tie between different candidates at the top score is
            downgraded to MEDIUM (review) and ``target_id`` is the first by ID, as a
            suggestion only. ``score`` is the best score, for audit.
        """
        scores = {
            entity_id: max((_similarity(fragment, name) for name in names), default=0.0)
            for entity_id, names in candidates.items()
        }
        best = max(scores.values(), default=0.0)
        top = sorted(entity_id for entity_id, score in scores.items() if score == best)
        confidence = confidence_for(best, self.thresholds)
        if confidence is Confidence.LOW or not top:
            return ParsedMatch(
                target_id=None,
                score=best,
                confidence=Confidence.LOW,
                source_text=source_text,
                rule_id=rule_id,
            )
        if len(top) > 1:  # a tie between different people: never pick one silently
            confidence = Confidence.MEDIUM
        return ParsedMatch(
            target_id=top[0],
            score=best,
            confidence=confidence,
            source_text=source_text,
            rule_id=rule_id,
        )


def _similarity(fragment: str, name: str) -> float:
    """0..1 similarity, ignoring case, punctuation and word order.

    rapidfuzz ``token_set_ratio``: a fragment whose words are all in the name scores 1.0
    ("Alex" vs "Alex Example"), which is why ties must go to review ("Example" matches
    every sibling).
    """
    return fuzz.token_set_ratio(fragment, name, processor=utils.default_process) / 100
