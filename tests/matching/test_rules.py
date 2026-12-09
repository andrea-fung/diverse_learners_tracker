"""The real config/matching_rules.yaml: valid, and its patterns catch the fixture notes."""

from __future__ import annotations

import pytest

from invoice_tracking.matching.rules import MatchingRules, PatternRule, Thresholds
from invoice_tracking.settings import Settings, load_config


@pytest.fixture
def rules(settings: Settings) -> MatchingRules:
    return load_config(settings).matching


def test_thresholds_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="lower than"):
        Thresholds(accept=0.5, review=0.7)


def test_rule_ids_must_be_unique(rules: MatchingRules) -> None:
    dup = rules.calendar.staff_paid_patterns[0]
    data = rules.model_dump(mode="json")
    data["email"]["invoice_subject_patterns"].append({"id": dup.id, "pattern": "x"})
    with pytest.raises(ValueError, match="duplicate"):
        MatchingRules.model_validate(data)


@pytest.mark.parametrize(
    ("text", "expected_name"),
    [("paid Casey", "Casey"), ("Paid Mo and Sammy", "Mo and Sammy")],
)
def test_paid_name_pattern_captures_name(
    rules: MatchingRules, text: str, expected_name: str
) -> None:
    rule = next(r for r in rules.calendar.staff_paid_patterns if r.id == "paid_name")
    m = rule.compile().search(text)
    assert m is not None
    assert m.group("name").strip() == expected_name


def test_generic_phrase_is_recognised(rules: MatchingRules) -> None:
    assert any(r.compile().search("staff member paid") for r in rules.calendar.generic_paid_phrases)


def test_pattern_rule_is_case_insensitive() -> None:
    assert PatternRule(id="x", pattern="invoice").compile().search("INVOICE #1")


def test_invoice_attachment_patterns_count_only_invoice_files(rules: MatchingRules) -> None:
    names = ["Invoice_1001.pdf", "INVOICE-7.PDF", "lesson-notes.docx", "invoice.png"]
    assert rules.email.count_invoice_attachments(names) == 2


# Fictional names in the filename formats seen in real sent emails (docs/adr/0014).
@pytest.mark.parametrize(
    ("filename", "name", "month", "year"),
    [
        ("Invoice to Alex_October 2026.pdf", "Alex", 10, 2026),
        ("Invoice to Alex_May2026.pdf", "Alex", 5, 2026),
        ("Invoice to Alex_ June 2026 (1).pdf", "Alex", 6, 2026),
        ("Invoice to Jordan Sample_September.pdf", "Jordan Sample", 9, None),
        ("Invoice Jordan Sample_ August 2026.pdf", "Jordan Sample", 8, 2026),
        ("INVOICE TO ALEX_SEPT 2026.PDF", "ALEX", 9, 2026),
        ("_Invoice to Alex_September 2026.pdf", "Alex", 9, 2026),  # stray leading "_"
        (" - Invoice to Alex_July 2026.pdf", "Alex", 7, 2026),
    ],
)
def test_invoice_attachment_names_student_and_month(
    rules: MatchingRules, filename: str, name: str, month: int, year: int | None
) -> None:
    found = rules.email.describe_invoice_attachment(filename)
    assert found is not None
    assert (found.student_name, found.month, found.year) == (name, month, year)
    assert found.names_student_and_month


@pytest.mark.parametrize("filename", ["Invoice_1002.pdf", "Invoice to Alex_notes.pdf"])
def test_unnamed_invoice_attachment_counts_only_for_the_family(
    rules: MatchingRules, filename: str
) -> None:
    found = rules.email.describe_invoice_attachment(filename)
    assert found is not None
    assert not found.names_student_and_month


@pytest.mark.parametrize("filename", ["lesson-notes.docx", "resume.pdf", "RenderedImage.jpeg"])
def test_non_invoice_attachment_is_ignored(rules: MatchingRules, filename: str) -> None:
    assert rules.email.describe_invoice_attachment(filename) is None


def test_plural_invoices_subject_is_an_invoice_email(rules: MatchingRules) -> None:
    patterns = [r.compile() for r in rules.email.invoice_subject_patterns]
    assert any(p.search("Invoices for November") for p in patterns)


@pytest.mark.parametrize(
    ("subject", "is_reply"),
    [
        ("Re: Invoice for July", True),
        ("RE: Invoice for July", True),
        ("Re:", True),
        ("Invoice for July", False),
        ("Invoices for October_Example", False),
        ("Fwd: Invoice", False),
    ],
)
def test_reply_subjects(rules: MatchingRules, subject: str, is_reply: bool) -> None:
    assert rules.email.is_reply(subject) is is_reply


def test_only_invoice_pdfs_are_invoices(rules: MatchingRules) -> None:
    """Invoice detection is ``^[\\s_-]*invoice.*\\.pdf$`` alone (stray spaces, underscores
    or dashes before "invoice" allowed); name patterns only read names."""
    assert [r.pattern for r in rules.email.invoice_attachment_patterns] == [
        r"^[\s_-]*invoice.*\.pdf$"
    ]
    assert rules.email.describe_invoice_attachment("My invoice to Alex_October 2026.pdf") is None
