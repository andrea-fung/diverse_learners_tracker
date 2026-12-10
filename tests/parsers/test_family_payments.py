"""Family e-transfer emails -> the paying family (docs/PAYMENTS.md section 6.1).
Fictional names, addresses and subjects only."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from invoice_tracking.domain.enums import Confidence, Source
from invoice_tracking.domain.models import RawEmail, SourceRef, Student
from invoice_tracking.matching.rules import MatchingRules
from invoice_tracking.parsers.payment_parser import (
    PAYER_NAME,
    PAYER_NOT_ON_FILE,
    PAYER_REPLY_TO,
    PAYER_SEVERAL_FAMILIES,
    PaymentEmailKind,
    PaymentEmailParser,
    payer_issue_key,
)
from invoice_tracking.settings import Settings, load_config


def _student(
    sid: str,
    family: str,
    *,
    parent: str | None = None,
    family_name: str | None = None,
    email: str | None = None,
) -> Student:
    return Student(
        student_id=sid,
        display_name=f"Student {sid}",
        family_id=family,
        family_name=family_name,
        family_email=email,
        parent_contact_name=parent,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


STUDENTS = [
    _student("s1", "fam-ex", parent="Pat Example", email="pat@family.example.test"),
    _student("s2", "fam-ex", parent="Pat Example"),  # sibling: same household
    _student("s3", "fam-sa", parent="Sam Sample", email="sam@family.example.test"),
    _student("s4", "fam-ps", parent="Pat Sample"),
    _student("s5", "fam-ac", family_name="José Ácento"),  # family account name only
    _student("s6", "fam-one", parent="Robin"),  # one word: too weak to match
]
AUTO = "Interac e-Transfer: You've received ${amount} from {name} and it has been "
AUTO += "automatically deposited."
CLAIM = "Interac e-Transfer: {name} sent you ${amount}. Claim your deposit!"


def _email(
    name: str,
    amount: str = "150.00",
    *,
    template: str = AUTO,
    reply_to: tuple[str, ...] = (),
    key: str | None = "K1",
) -> RawEmail:
    return RawEmail(
        message_id="msg-1",
        sent_at=datetime(2026, 11, 15, 18, 0, tzinfo=UTC),
        subject=template.format(amount=amount, name=name.upper()),
        sender_name=name,
        reply_to=reply_to,
        payment_key=key,
    )


@pytest.fixture
def parser(settings: Settings) -> PaymentEmailParser:
    rules: MatchingRules = load_config(settings).matching
    assert rules.payments is not None
    return PaymentEmailParser(rules.payments, [], STUDENTS)


def test_family_payment_is_read(parser: PaymentEmailParser) -> None:
    parsed = parser.parse(_email("Pat  Example", "1,234.50", template=CLAIM))
    assert parsed.kind is PaymentEmailKind.FAMILY
    assert parsed.payment is None  # not a staff payment
    payment = parsed.family_payment
    assert payment is not None
    assert payment.amount_cents == 123450
    assert payment.payment_key == "K1"
    assert payment.payer_name == "Pat Example"  # spacing tidied
    assert payment.paid_on == datetime(2026, 11, 15, 18, 0, tzinfo=UTC).astimezone().date()
    assert payment.match.target_id == "fam-ex"
    assert payment.match.rule_id == PAYER_NAME
    assert payment.match.confidence is Confidence.HIGH
    assert "CLAIM YOUR DEPOSIT" in payment.match.source_text.upper()


def test_reply_to_on_file_wins_over_the_name(parser: PaymentEmailParser) -> None:
    payment = parser.parse(
        _email("Pat Example", reply_to=("SAM@family.example.test",))
    ).family_payment
    assert payment is not None
    assert (payment.match.target_id, payment.match.rule_id) == ("fam-sa", PAYER_REPLY_TO)


@pytest.mark.parametrize(
    ("payer", "household"),
    [
        ("PAT Q EXAMPLE", "fam-ex"),  # a middle name doesn't stop a match
        ("Example Pat", "fam-ex"),  # any order
        ("JOSE ACENTO", "fam-ac"),  # accents ignored, family account name
        ("Sam-Sample", "fam-sa"),  # punctuation ignored
    ],
)
def test_payer_name_contains_a_family_name(
    parser: PaymentEmailParser, payer: str, household: str
) -> None:
    payment = parser.parse(_email(payer)).family_payment
    assert payment is not None
    assert payment.match.target_id == household
    assert not payment.match.needs_review


def test_name_matching_several_families_lists_them(parser: PaymentEmailParser) -> None:
    payment = parser.parse(_email("Sam Pat Sample")).family_payment
    assert payment is not None
    assert payment.match.target_id is None
    assert payment.match.rule_id == PAYER_SEVERAL_FAMILIES
    assert payment.match.confidence is Confidence.MEDIUM
    assert payment.candidates == ("fam-ps", "fam-sa")


@pytest.mark.parametrize("payer", ["Robin", "Pat Someone", "Robin Other"])
def test_unknown_payer_goes_to_review(parser: PaymentEmailParser, payer: str) -> None:
    payment = parser.parse(_email(payer)).family_payment
    assert payment is not None
    assert payment.match.target_id is None
    assert payment.match.rule_id == PAYER_NOT_ON_FILE
    assert payment.match.needs_review
    assert payment.candidates == ()


def test_reply_to_not_on_file_falls_back_to_the_name(parser: PaymentEmailParser) -> None:
    payment = parser.parse(
        _email("Pat Example", reply_to=("someone@elsewhere.example.test",))
    ).family_payment
    assert payment is not None
    assert payment.match.rule_id == PAYER_NAME


def test_no_students_means_every_payer_is_reviewed(settings: Settings) -> None:
    rules = load_config(settings).matching.payments
    assert rules is not None
    payment = PaymentEmailParser(rules, []).parse(_email("Pat Example")).family_payment
    assert payment is not None
    assert payment.match.rule_id == PAYER_NOT_ON_FILE


def test_payer_issue_key_ignores_case_and_spacing() -> None:
    assert payer_issue_key("PAT  O'EXAMPLE") == payer_issue_key("pat o example")
    assert payer_issue_key("Pat Example").startswith("family_payer:")
