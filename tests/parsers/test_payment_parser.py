"""Received Interac emails -> staff payments (docs/PAYMENTS.md sections 4 and 5.1).
Fictional names and subjects only."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.models import RawEmail, Staff
from invoice_tracking.matching.rules import MatchingRules
from invoice_tracking.parsers.payment_parser import (
    STAFF_PAYEE_FOUND,
    STAFF_PAYEE_NOT_FOUND,
    PaymentEmailKind,
    PaymentEmailParser,
    amount_cents,
    payee_issue_key,
)
from invoice_tracking.settings import Settings, load_config

ROSTER = [
    Staff(staff_id="c1", name="Casey Tutor", aliases=("Case",)),
    Staff(staff_id="m1", name="Morgan Teacher", payee_names=("Morgana T Legalname",)),
]
STAFF_SUBJECT = (
    "Interac e-Transfer: Your ${amount} transfer to {name} has been successfully deposited."
)


def _email(subject: str, sender: str = "Beem Credit Union", key: str | None = "K1") -> RawEmail:
    return RawEmail(
        message_id="msg-1",
        sent_at=datetime(2026, 11, 15, 18, 0, tzinfo=UTC),
        subject=subject,
        sender_name=sender,
        payment_key=key,
    )


@pytest.fixture
def parser(settings: Settings) -> PaymentEmailParser:
    rules: MatchingRules = load_config(settings).matching
    assert rules.payments is not None
    return PaymentEmailParser(rules.payments, ROSTER)


@pytest.mark.parametrize(
    ("name", "staff_id"),
    [("CASEY TUTOR", "c1"), ("MORGANA T LEGALNAME", "m1"), ("Morgan  Teacher", "m1")],
)
def test_staff_confirmation_finds_the_staff_member(
    parser: PaymentEmailParser, name: str, staff_id: str
) -> None:
    parsed = parser.parse(_email(STAFF_SUBJECT.format(amount="1,250.50", name=name)))
    assert parsed.kind is PaymentEmailKind.STAFF
    assert parsed.payee == " ".join(name.split())  # spacing tidied
    payment = parsed.payment
    assert payment is not None
    assert payment.amount_cents == 125050
    assert payment.payment_key == "K1"
    assert payment.email_message_id == "msg-1"
    assert payment.paid_on == datetime(2026, 11, 15, 18, 0, tzinfo=UTC).astimezone().date()
    assert payment.match.target_id == staff_id
    assert payment.match.confidence is Confidence.HIGH
    assert payment.match.rule_id == STAFF_PAYEE_FOUND


@pytest.mark.parametrize("name", ["CASE", "SOMEONE ELSE"])  # aliases don't count for money
def test_unknown_payee_goes_to_review(parser: PaymentEmailParser, name: str) -> None:
    parsed = parser.parse(_email(STAFF_SUBJECT.format(amount="80.00", name=name)))
    assert parsed.payment is not None
    assert parsed.payment.match.target_id is None
    assert parsed.payment.match.needs_review
    assert parsed.payment.match.rule_id == STAFF_PAYEE_NOT_FOUND


def test_family_payment_is_not_a_staff_payment(parser: PaymentEmailParser) -> None:
    subject = "Interac e-Transfer: PAT EXAMPLE sent you $150.00. Claim your deposit!"
    parsed = parser.parse(_email(subject, sender="PAT EXAMPLE"))
    assert parsed.kind is PaymentEmailKind.FAMILY
    assert parsed.payment is None
    assert parsed.family_payment is not None  # read in test_family_payments.py


@pytest.mark.parametrize(
    ("subject", "sender"),
    [
        ("Interac e-Transfer: SAM received a request to register for PAT!", "Beem Credit Union"),
        (STAFF_SUBJECT.format(amount="80.00", name="CASEY TUTOR"), "PAT EXAMPLE"),  # not bank
        ("Hello", "PAT EXAMPLE"),
    ],
)
def test_other_emails_are_neither(parser: PaymentEmailParser, subject: str, sender: str) -> None:
    assert parser.parse(_email(subject, sender=sender)).kind is PaymentEmailKind.NEITHER


def test_amount_cents_and_issue_key() -> None:
    assert amount_cents("1,234.56") == 123456
    assert amount_cents("0.10") == 10
    assert payee_issue_key("JORDAN  O'NEIL") == payee_issue_key("jordan o neil")
