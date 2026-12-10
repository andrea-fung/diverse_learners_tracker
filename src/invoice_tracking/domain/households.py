"""Group students into households by email address and parent name (docs/adr/0015).

TutorBird sometimes puts siblings in separate family accounts (different
``TutorBird Family ID``) even though they share a parent. Invoices go to the parent's
email address, so the email is the better grouping key. Students are linked into one
household when they share:
- a family email address (compared lower-case, trimmed), or
- a Parent Contact 1 name, first *and* last (compared lower-case, spaces collapsed;
  only when both parts are filled in), or
- a TutorBird family ID.
Links are transitive. Students with no usable email or parent name stay grouped by
family ID alone. Two unrelated parents with exactly the same name would be merged:
accepted, because name and email typos split real siblings far more often.

Each household is identified by its **smallest TutorBird family ID** (or, with no
family ID at all, its smallest student ID). The ID is never the email address itself,
so addresses stay out of database keys, reminder dedupe keys and logs. Everywhere the
pipeline says "family" or ``family_id`` after grouping, it means this household ID.

Typos split households silently (two siblings with ``...macaulay@`` and
``...macualay@`` stay apart), so ``near_duplicate_emails`` finds addresses that are
almost identical, for the manager to review and fix in TutorBird.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations

from rapidfuzz.distance import DamerauLevenshtein

from invoice_tracking.domain.models import Student

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_name(value: str | None) -> str | None:
    """Lower-case name with whitespace collapsed, or None if fewer than two words.

    A single word (first name only, or last name only) is too weak to link families.
    """
    if value is None:
        return None
    words = value.lower().split()
    return " ".join(words) if len(words) >= 2 else None


def normalize_email(value: str | None) -> str | None:
    """Lower-case, trimmed address, or None if it doesn't look like an email.

    TutorBird doesn't validate contact fields (an ``Email`` cell may hold a phone
    number), so anything without ``name@domain.tld`` shape is treated as missing.
    """
    if value is None:
        return None
    email = value.strip().lower()
    return email if _EMAIL.match(email) else None


@dataclass(frozen=True, slots=True)
class HouseholdIndex:
    """Lookups from students, TutorBird family IDs and emails to household IDs."""

    by_student: dict[str, str] = field(default_factory=dict)
    by_family: dict[str, str] = field(default_factory=dict)
    by_email: dict[str, str] = field(default_factory=dict)
    members: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def build(cls, students: Sequence[Student]) -> HouseholdIndex:
        """Union students that share an email or a family ID; name each group."""
        parent: dict[str, str] = {}

        def find(node: str) -> str:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a: str, b: str) -> None:
            parent.setdefault(a, a)
            parent.setdefault(b, b)
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)

        for s in students:
            node = f"s:{s.student_id}"
            parent.setdefault(node, node)
            if s.family_id:
                union(node, f"f:{s.family_id}")
            email = normalize_email(s.family_email)
            if email:
                union(node, f"e:{email}")
            parent_name = normalize_name(s.parent_contact_name)
            if parent_name:
                union(node, f"n:{parent_name}")

        groups: dict[str, list[Student]] = {}
        for s in students:
            groups.setdefault(find(f"s:{s.student_id}"), []).append(s)

        index = cls()
        for group in groups.values():
            family_ids = sorted({s.family_id for s in group if s.family_id})
            household = family_ids[0] if family_ids else min(s.student_id for s in group)
            index.members[household] = tuple(sorted(s.student_id for s in group))
            for s in group:
                index.by_student[s.student_id] = household
                if s.family_id:
                    index.by_family[s.family_id] = household
                email = normalize_email(s.family_email)
                if email:
                    index.by_email[email] = household
        return index

    def household_for_email(self, address: str) -> str | None:
        """Household whose family email is ``address`` (any case), else None."""
        email = normalize_email(address)
        return self.by_email.get(email) if email else None

    def household_for_family(self, family_id: str) -> str | None:
        """Household of a TutorBird family ID (e.g. from a Zapier invoice), else None.

        None means no known student has that family ID (a family with no students in
        the students Table yet): report it, don't guess.
        """
        return self.by_family.get(family_id)

    def group(self, students: Iterable[Student]) -> dict[str, tuple[Student, ...]]:
        """``{household ID: its students}``, both sorted, for the students given.

        ``students`` must be ones this index was built from; an unknown student raises
        ``KeyError`` (the index is stale: rebuild it).
        """
        grouped: dict[str, list[Student]] = {}
        for s in students:
            grouped.setdefault(self.by_student[s.student_id], []).append(s)
        return {
            household: tuple(sorted(members, key=lambda s: s.student_id))
            for household, members in sorted(grouped.items())
        }


#: Local parts shorter than this are never compared: "ann@" / "anna@" are likely
#: different people, and short names differ by one letter all the time.
MIN_LOCAL_LENGTH = 6


def near_duplicate_emails(
    emails: Iterable[str | None], *, max_edits: int = 2
) -> list[tuple[str, str]]:
    """Pairs of different addresses that are probably the same one mistyped.

    Two addresses count when they have the same domain, both local parts (before
    ``@``) are at least ``MIN_LOCAL_LENGTH`` long, and the local parts differ by at
    most ``max_edits`` single-letter edits, a swap of two neighbouring letters counting
    as one (``macaulay`` / ``macualay``). Returns sorted pairs of normalised addresses,
    for review only: they are never merged automatically.
    """
    unique = sorted({e for e in map(normalize_email, emails) if e})
    pairs: list[tuple[str, str]] = []
    for a, b in combinations(unique, 2):
        local_a, _, domain_a = a.partition("@")
        local_b, _, domain_b = b.partition("@")
        if domain_a != domain_b or min(len(local_a), len(local_b)) < MIN_LOCAL_LENGTH:
            continue
        if DamerauLevenshtein.distance(local_a, local_b, score_cutoff=max_edits) <= max_edits:
            pairs.append((a, b))
    return pairs


def has_parent_name(student: Student) -> bool:
    """True if TutorBird gives a parent's name: the "Parent" field or Parent Contact 1."""
    return any((name or "").strip() for name in (student.family_name, student.parent_contact_name))


def apply_parent_names(students: Sequence[Student], names: Mapping[str, str]) -> list[Student]:
    """``students`` with the parent names the manager typed in review (``{household
    ID: name}``) filled in as Parent Contact 1, for every member of a household that
    TutorBird gives no parent name for. A household TutorBird names keeps its own."""
    if not names:
        return list(students)
    index = HouseholdIndex.build(students)
    named = {index.by_student[s.student_id] for s in students if has_parent_name(s)}
    filled: list[Student] = []
    for s in students:
        household = index.by_student[s.student_id]
        name = (names.get(household) or "").strip()
        if name and household not in named:
            s = s.model_copy(update={"parent_contact_name": name})
        filled.append(s)
    return filled


def parent_names_replaced(students: Sequence[Student], names: Mapping[str, str]) -> set[str]:
    """Households in ``names`` (typed in review) that TutorBird now gives a parent name
    for: TutorBird's name replaces the typed one, which can be deleted. ``students``
    must be as TutorBird gives them (no typed names applied)."""
    if not names or not students:
        return set()
    index = HouseholdIndex.build(students)
    named = {index.by_student[s.student_id] for s in students if has_parent_name(s)}
    return set(names) & named


def households_missing_parent_name(students: Sequence[Student]) -> dict[str, tuple[Student, ...]]:
    """``{household ID: its active students}`` for households with an active student and
    no parent name on any member. The dashboard and reminders then fall back to the
    students' names, and e-transfers from the parent can't be matched by name."""
    if not students:
        return {}
    return {
        household: tuple(s for s in members if s.active)
        for household, members in HouseholdIndex.build(students).group(students).items()
        if any(s.active for s in members) and not any(has_parent_name(s) for s in members)
    }
