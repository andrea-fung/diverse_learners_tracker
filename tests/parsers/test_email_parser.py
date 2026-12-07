from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from invoice_tracking.domain.enums import Confidence, Source
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import RawEmail, SourceRef, Student
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.parsers.email_parser import (
    RECIPIENT_EMAIL,
    RECIPIENT_NOT_ON_FILE,
    RECIPIENT_SEVERAL_FAMILIES,
    STUDENT_IN_OTHER_FAMILY,
    EmailInvoiceParser,
    EmailKind,
    billing_month_from,
    subject_months,
)
from invoice_tracking.settings import Settings, load_config
from tests.fakes.fixtures import load_json, load_models

EMAILS = load_models("emails/sent_messages.json", RawEmail)
EXPECTED: dict[str, dict[str, Any]] = load_json("emails/expected.json")


def test_every_fixture_email_has_an_expectation() -> None:
    assert {e.message_id for e in EMAILS} == set(EXPECTED)


@pytest.mark.parametrize("email", EMAILS, ids=lambda e: e.message_id)
def test_attachment_patterns_count_fixture_invoices(settings: Settings, email: RawEmail) -> None:
    rules = load_config(settings).matching.email
    want = EXPECTED[email.message_id]["invoice_attachments"]
    assert rules.count_invoice_attachments(email.attachment_names) == want


@pytest.mark.parametrize(
    ("month", "year", "sent_on", "expected"),
    [
        (10, 2026, date(2026, 11, 3), date(2026, 10, 1)),  # year given
        (9, None, date(2026, 11, 8), date(2026, 9, 1)),  # no year: this year
        (12, None, date(2027, 1, 5), date(2026, 12, 1)),  # no year: December sent in January
        (11, None, date(2026, 11, 30), date(2026, 11, 1)),  # same month
    ],
)
def test_billing_month_from(month: int, year: int | None, sent_on: date, expected: date) -> None:
    assert billing_month_from(month, year, sent_on) == expected


@pytest.mark.parametrize(
    ("subject", "months"),
    [
        ("Invoice for August and September", (8, 9)),
        ("Invoices June and July", (6, 7)),
        ("Invoice for May_Example and Housekeeping", (5,)),
        ("Invoice for September & BC funding changes", (9,)),
        ("October 2026", (10,)),
        ("Marcus Invoice", ()),  # "Mar" inside a name is not March
        ("You may pay by e-transfer", ()),  # lowercase "may" is not May
        ("Invoice for June (resending)", (6,)),
        ("", ()),
    ],
)
def test_subject_months(subject: str, months: tuple[int, ...]) -> None:
    assert subject_months(subject) == months


@pytest.fixture
def parser(settings: Settings) -> EmailInvoiceParser:
    rules = load_config(settings).matching
    return EmailInvoiceParser(rules.email, FuzzyMatcher(rules))


@pytest.mark.parametrize("email", EMAILS, ids=lambda e: e.message_id)
def test_is_invoice_email(parser: EmailInvoiceParser, email: RawEmail) -> None:
    assert parser.is_invoice_email(email) is EXPECTED[email.message_id]["is_invoice_email"]


@pytest.mark.parametrize(
    ("message_id", "kind"),
    [
        ("msg-fake-001", EmailKind.INVOICE),  # invoice attachments
        ("msg-fake-008", EmailKind.INVOICE),  # subject "October 2026": attachment decides
        ("msg-fake-004", EmailKind.MISSING_ATTACHMENT),  # "Invoices for November", none
        ("msg-fake-007", EmailKind.REPLY),  # "Re: Your statement", no attachment
        ("msg-fake-003", EmailKind.OTHER),  # "Lunch on Friday?"
    ],
)
def test_classify_fixture_emails(
    parser: EmailInvoiceParser, message_id: str, kind: EmailKind
) -> None:
    email = next(e for e in EMAILS if e.message_id == message_id)
    assert parser.classify(email) is kind


def _email(subject: str, attachments: tuple[str, ...] = ()) -> RawEmail:
    return RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, tzinfo=UTC),
        subject=subject,
        attachment_names=attachments,
    )


@pytest.mark.parametrize(
    ("subject", "attachments", "kind"),
    [
        ("Re: Invoice for October", ("Invoice to Alex_October 2026.pdf",), EmailKind.INVOICE),
        ("", ("Invoice to Alex_October 2026.pdf",), EmailKind.INVOICE),  # no subject
        ("Re: Invoice for October", (), EmailKind.REPLY),  # reply beats invoice subject
        ("RE:  statement question", (), EmailKind.REPLY),
        ("Your bill for October", (), EmailKind.MISSING_ATTACHMENT),
        ("Invoice for October", ("notes.docx",), EmailKind.MISSING_ATTACHMENT),
        ("Lesson notes", ("notes.pdf",), EmailKind.OTHER),
        ("Fwd: Invoice for October", (), EmailKind.MISSING_ATTACHMENT),  # forward isn't reply
    ],
)
def test_classify_rules(
    parser: EmailInvoiceParser, subject: str, attachments: tuple[str, ...], kind: EmailKind
) -> None:
    assert parser.classify(_email(subject, attachments)) is kind


@pytest.mark.parametrize("email", EMAILS, ids=lambda e: e.message_id)
def test_parse_matches_expected(parser: EmailInvoiceParser, email: RawEmail) -> None:
    students = load_models("tutorbird/students.json", Student)
    want = EXPECTED[email.message_id]
    parsed = parser.parse(email, students)

    got_students = [(e.match.target_id, e.billing_month.isoformat()) for e in parsed.students]
    assert got_students == [(s["student_id"], s["billing_month"]) for s in want["students"]]
    assert all(not e.match.needs_review for e in parsed.students)

    got_family = [
        (
            e.match.target_id,
            e.invoice_attachments,
            e.unnamed_invoice_count,
            [[m.isoformat(), n] for m, n in e.unnamed_by_month],
            [m.isoformat() for m in e.billing_months],
            e.match.needs_review,
        )
        for e in parsed.family
    ]
    f = want["family"]
    expected_family = (
        [
            (
                f["family_id"],
                f["invoice_attachments"],
                f["unnamed_invoice_count"],
                f["unnamed_by_month"],
                f["billing_months"],
                f["needs_review"],
            )
        ]
        if f
        else []
    )
    assert got_family == expected_family


# ---- step 2: the family comes from the To addresses only


FIXTURE_HOUSEHOLDS = HouseholdIndex.build(load_models("tutorbird/students.json", Student))
MANAGER = "manager@example.test"


@pytest.fixture
def own_parser(settings: Settings) -> EmailInvoiceParser:
    rules = load_config(settings).matching
    return EmailInvoiceParser(rules.email, FuzzyMatcher(rules), own_addresses=[MANAGER])


@pytest.mark.parametrize(
    "email", [e for e in EMAILS if EXPECTED[e.message_id]["family"]], ids=lambda e: e.message_id
)
def test_fixture_invoice_emails_find_the_expected_family(
    parser: EmailInvoiceParser, email: RawEmail
) -> None:
    match = parser.find_family(email, FIXTURE_HOUSEHOLDS)
    assert match.target_id == EXPECTED[email.message_id]["family"]["family_id"]
    assert (match.confidence, match.rule_id, match.score) == (
        Confidence.HIGH,
        RECIPIENT_EMAIL,
        1.0,
    )
    assert not match.needs_review


def _to(*addresses: str) -> RawEmail:
    return RawEmail(message_id="m", sent_at=datetime(2026, 11, 3, tzinfo=UTC), to=addresses)


def test_recipient_is_matched_ignoring_case_and_spaces(own_parser: EmailInvoiceParser) -> None:
    match = own_parser.find_family(_to(" Parent.Example@FAMILY.example.test "), FIXTURE_HOUSEHOLDS)
    assert match.target_id == "fam-example"


def test_manager_address_in_to_is_ignored(own_parser: EmailInvoiceParser) -> None:
    email = _to("Manager@Example.test", "parent.example@family.example.test")
    match = own_parser.find_family(email, FIXTURE_HOUSEHOLDS)
    assert match.target_id == "fam-example"
    assert "manager" not in match.source_text.lower()


@pytest.mark.parametrize(
    "to",
    [
        ("someone@unrelated.example.test",),  # not on file (typo, old address, no email)
        ("manager@example.test",),  # only the manager
        (),  # no recipients
    ],
)
def test_no_family_email_in_to_goes_to_review(
    own_parser: EmailInvoiceParser, to: tuple[str, ...]
) -> None:
    match = own_parser.find_family(_to(*to), FIXTURE_HOUSEHOLDS)
    assert match.target_id is None
    assert match.rule_id == RECIPIENT_NOT_ON_FILE
    assert match.confidence is Confidence.LOW
    assert match.needs_review


def test_never_falls_back_to_names(own_parser: EmailInvoiceParser) -> None:
    """Attachment and subject name Alex (fam-example), but To is not on file."""
    email = RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, tzinfo=UTC),
        to=("someone@unrelated.example.test",),
        subject="Invoice for Alex Example",
        attachment_names=("Invoice to Alex_October 2026.pdf",),
    )
    assert own_parser.find_family(email, FIXTURE_HOUSEHOLDS).target_id is None


def test_two_households_in_to_go_to_review(own_parser: EmailInvoiceParser) -> None:
    email = _to("parent.example@family.example.test", "sample.household@family.example.test")
    match = own_parser.find_family(email, FIXTURE_HOUSEHOLDS)
    assert match.target_id is None
    assert match.rule_id == RECIPIENT_SEVERAL_FAMILIES


def test_one_family_plus_an_unknown_address_is_that_family(
    own_parser: EmailInvoiceParser,
) -> None:
    email = _to("parent.example@family.example.test", "tutor@unrelated.example.test")
    assert own_parser.find_family(email, FIXTURE_HOUSEHOLDS).target_id == "fam-example"


def test_split_siblings_addresses_are_one_household(own_parser: EmailInvoiceParser) -> None:
    """Two addresses of one household (siblings TutorBird split) are not "two families"."""
    students = [
        Student(
            student_id=sid,
            display_name=sid,
            family_id=fam,
            family_email=email,
            parent_contact_name="Robin Ashworth",
            source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
        )
        for sid, fam, email in [
            ("s1", "fam-b", "robin.one@example.test"),
            ("s2", "fam-a", "robin.two@example.test"),
        ]
    ]
    households = HouseholdIndex.build(students)
    email = _to("robin.one@example.test", "robin.two@example.test")
    match = own_parser.find_family(email, households)
    assert (match.target_id, match.rule_id) == ("fam-a", RECIPIENT_EMAIL)


# ---- per attachment: the review paths (fictional data)

FIXTURE_STUDENTS = load_models("tutorbird/students.json", Student)
VANCOUVER = ZoneInfo("America/Vancouver")


def _invoice_email(to: str, *attachments: str, sent_at: datetime | None = None) -> RawEmail:
    return RawEmail(
        message_id="m",
        sent_at=sent_at or datetime(2026, 11, 3, 17, 0, tzinfo=UTC),
        to=(to,),
        subject="Invoice",
        attachment_names=attachments,
    )


@pytest.fixture
def local_parser(settings: Settings) -> EmailInvoiceParser:
    rules = load_config(settings).matching
    return EmailInvoiceParser(rules.email, FuzzyMatcher(rules), local_tz=VANCOUVER)


def test_student_from_another_household_goes_to_review_not_credited(
    local_parser: EmailInvoiceParser,
) -> None:
    """Jordan is fam-sample's student, but the email went to fam-example."""
    email = _invoice_email(
        "parent.example@family.example.test", "Invoice to Jordan_October 2026.pdf"
    )
    parsed = local_parser.parse(email, FIXTURE_STUDENTS)
    (item,) = parsed.students
    assert (item.match.target_id, item.match.rule_id) == ("TB-S-0002", STUDENT_IN_OTHER_FAMILY)
    assert item.match.confidence is Confidence.MEDIUM
    assert item.match.needs_review
    (summary,) = parsed.family
    assert (summary.match.target_id, summary.unnamed_invoice_count) == ("fam-example", 0)


def test_unknown_recipient_still_suggests_the_student_for_review(
    local_parser: EmailInvoiceParser,
) -> None:
    email = _invoice_email("someone@unrelated.example.test", "Invoice to Alex_October 2026.pdf")
    parsed = local_parser.parse(email, FIXTURE_STUDENTS)
    (item,) = parsed.students
    assert (item.match.target_id, item.match.rule_id) == ("TB-S-0001", RECIPIENT_NOT_ON_FILE)
    assert item.match.needs_review
    (summary,) = parsed.family
    assert summary.match.target_id is None
    assert summary.match.needs_review


def test_name_with_a_typo_counts_toward_the_family_and_its_month(
    local_parser: EmailInvoiceParser,
) -> None:
    """'Jamee' scores 0.80 for Jamie: below the 0.85 accept threshold, so not credited."""
    email = _invoice_email(
        "parent.example@family.example.test", "Invoice to Jamee_October 2026.pdf"
    )
    parsed = local_parser.parse(email, FIXTURE_STUDENTS)
    assert parsed.students == ()
    (summary,) = parsed.family
    assert summary.unnamed_invoice_count == 1
    assert summary.unnamed_by_month == ((date(2026, 10, 1), 1),)
    assert not summary.match.needs_review  # the family itself is known


def test_send_date_is_the_local_date(local_parser: EmailInvoiceParser) -> None:
    """5 pm in Vancouver on Nov 3 is already Nov 4 in UTC."""
    sent = datetime(2026, 11, 4, 1, 0, tzinfo=UTC)
    email = _invoice_email(
        "parent.example@family.example.test", "Invoice to Alex_October 2026.pdf", sent_at=sent
    )
    parsed = local_parser.parse(email, FIXTURE_STUDENTS)
    assert parsed.students[0].sent_on == date(2026, 11, 3)
    assert parsed.family[0].sent_on == date(2026, 11, 3)


def test_non_invoice_emails_parse_to_nothing(local_parser: EmailInvoiceParser) -> None:
    for message_id in ("msg-fake-003", "msg-fake-007"):  # other, reply
        email = next(e for e in EMAILS if e.message_id == message_id)
        assert local_parser.parse(email, FIXTURE_STUDENTS).is_empty


def test_households_can_be_passed_in(local_parser: EmailInvoiceParser) -> None:
    email = next(e for e in EMAILS if e.message_id == "msg-fake-001")
    a = local_parser.parse(email, FIXTURE_STUDENTS)
    b = local_parser.parse(email, FIXTURE_STUDENTS, FIXTURE_HOUSEHOLDS)
    assert a == b


# ---- emails to yourself are never invoice emails


@pytest.mark.parametrize(
    ("to", "attachments", "kind"),
    [
        (("manager@example.test",), (), EmailKind.OTHER),  # the tracker's own email
        ((" Manager@Example.TEST ",), ("Invoice to Alex_October 2026.pdf",), EmailKind.OTHER),
        (
            ("manager@example.test", "parent.example@family.example.test"),
            ("Invoice to Alex_October 2026.pdf",),
            EmailKind.INVOICE,  # also went to a family
        ),
        ((), (), EmailKind.MISSING_ATTACHMENT),  # no recipients: not "to yourself"
    ],
)
def test_email_to_yourself_only_is_other(
    own_parser: EmailInvoiceParser,
    to: tuple[str, ...],
    attachments: tuple[str, ...],
    kind: EmailKind,
) -> None:
    email = RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, tzinfo=UTC),
        to=to,
        subject="Invoice tracker: 2 invoices overdue",
        attachment_names=attachments,
    )
    assert own_parser.classify(email) is kind


def test_without_own_addresses_nothing_counts_as_to_yourself(parser: EmailInvoiceParser) -> None:
    email = RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, tzinfo=UTC),
        to=("manager@example.test",),
        subject="Invoice tracker: test email",
    )
    assert parser.classify(email) is EmailKind.MISSING_ATTACHMENT


def test_unknown_recipient_stays_the_reason_even_with_nothing_attached(
    local_parser: EmailInvoiceParser,
) -> None:
    """The recipient is settled first, so it groups with that address's other emails."""
    email = RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, 17, tzinfo=UTC),
        to=("someone@unrelated.example.test",),
        subject="Invoice for October",
    )
    (summary,) = local_parser.parse(email, FIXTURE_STUDENTS).family
    assert summary.invoice_attachments == 0
    assert summary.match.rule_id == RECIPIENT_NOT_ON_FILE


def test_known_family_with_nothing_attached_is_flagged_as_such(
    local_parser: EmailInvoiceParser,
) -> None:
    email = RawEmail(
        message_id="m",
        sent_at=datetime(2026, 11, 3, 17, tzinfo=UTC),
        to=("parent.example@family.example.test",),
        subject="Invoice for October",
    )
    (summary,) = local_parser.parse(email, FIXTURE_STUDENTS).family
    assert summary.match.rule_id == "no_invoice_attachment"
    assert summary.match.target_id == "fam-example"
