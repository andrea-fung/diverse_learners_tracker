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
    dup = rules.email.invoice_subject_patterns[0]
    data = rules.model_dump(mode="json")
    data["email"]["invoice_subject_patterns"].append({"id": dup.id, "pattern": "x"})
    with pytest.raises(ValueError, match="duplicate"):
        MatchingRules.model_validate(data)


def test_old_calendar_block_is_accepted_and_ignored(rules: MatchingRules) -> None:
    data = rules.model_dump(mode="json")
    data["calendar"] = {"staff_paid_patterns": [{"id": "paid_name", "pattern": "paid"}]}
    assert "calendar" not in MatchingRules.model_validate(data).model_dump()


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


# ---- payments (docs/PAYMENTS.md sections 3.2 and 4); fictional subjects only


def _match(rules: tuple[PatternRule, ...], subject: str) -> tuple[str, str, str] | None:
    for rule in rules:
        found = rule.compile().search(subject)
        if found:
            return rule.id, found.group("amount"), found.group("name")
    return None


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        (
            "Interac e-Transfer: You've received $1,250.00 from PAT Q EXAMPLE and it has "
            "been automatically deposited.",
            ("family_auto_deposited", "1,250.00", "PAT Q EXAMPLE"),
        ),
        (
            "Interac e-Transfer: JANE SAMPLE sent you $150.00. Claim your deposit!",
            ("family_claim", "150.00", "JANE SAMPLE"),
        ),
    ],
)
def test_family_subjects(rules: MatchingRules, subject: str, expected: tuple[str, ...]) -> None:
    assert rules.payments is not None
    assert _match(rules.payments.family_subjects, subject) == expected
    assert _match(rules.payments.staff_subjects, subject) is None


def test_staff_subject(rules: MatchingRules) -> None:
    assert rules.payments is not None
    subject = (
        "Interac e-Transfer: Your $500.00 transfer to SAM TUTOR has been successfully deposited."
    )
    assert _match(rules.payments.staff_subjects, subject) == (
        "staff_deposited",
        "500.00",
        "SAM TUTOR",
    )
    assert _match(rules.payments.family_subjects, subject) is None


def test_other_interac_notices_match_nothing(rules: MatchingRules) -> None:
    assert rules.payments is not None
    subject = "Interac e-Transfer: SAM TUTOR received a request to register for PAT EXAMPLE!"
    assert _match(rules.payments.family_subjects, subject) is None
    assert _match(rules.payments.staff_subjects, subject) is None


def test_staff_bank_sender_ignores_case_and_spacing(rules: MatchingRules) -> None:
    assert rules.payments is not None
    assert rules.payments.is_staff_bank("BEEM  credit union")
    assert not rules.payments.is_staff_bank("PAT Q EXAMPLE")


def test_payment_subject_needs_amount_and_name(rules: MatchingRules) -> None:
    data = rules.model_dump(mode="json")
    data["payments"]["family_subjects"][0]["pattern"] = r"received \$(?P<amount>\S+)"
    with pytest.raises(ValueError, match="name"):
        MatchingRules.model_validate(data)


def test_payment_rule_ids_must_be_unique(rules: MatchingRules) -> None:
    data = rules.model_dump(mode="json")
    data["payments"]["staff_subjects"][0]["id"] = "family_claim"
    with pytest.raises(ValueError, match="duplicate"):
        MatchingRules.model_validate(data)


def test_payments_block_is_optional(rules: MatchingRules) -> None:
    data = rules.model_dump(mode="json")
    del data["payments"]
    assert MatchingRules.model_validate(data).payments is None
