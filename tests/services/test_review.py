"""Multi-step review flows (services.review). Fictional data, in-memory repository."""

from __future__ import annotations

from datetime import date

import pytest

from invoice_tracking.domain.enums import Confidence, ReviewDecision, Source
from invoice_tracking.domain.models import (
    NOT_A_FAMILY_TARGET,
    OWNER_TARGET,
    InvoiceSentEvent,
    ParsedMatch,
    ReviewItem,
    SourceRef,
    StudentInvoiceSent,
)
from invoice_tracking.ports.repository import (
    review_ref_invoice_email,
    review_ref_student_invoice,
)
from invoice_tracking.services.review import (
    LinkedStudent,
    reject_not_invoice,
    resolve_family_payer,
    resolve_lesson_teacher,
    resolve_several_families,
    resolve_staff_payment,
    resolve_unknown_recipient,
    resolve_which_student,
)
from tests.fakes import InMemoryRepository

KEY = "email:recipient_not_on_file:new.parent@example.test"


def _match(target: str | None, rule: str, text: str) -> ParsedMatch:
    return ParsedMatch(
        target_id=target, score=0.0, confidence=Confidence.LOW, source_text=text, rule_id=rule
    )


def _summary(
    message: str,
    rule: str = "recipient_not_on_file",
    text: str = "new.parent@example.test",
) -> InvoiceSentEvent:
    return InvoiceSentEvent(
        email_message_id=message,
        sent_on=date(2026, 11, 2),
        invoice_attachments=1,
        unnamed_invoice_count=0,
        match=_match(None, rule, text),
    )


def _student(message: str, student: str = "s1") -> StudentInvoiceSent:
    return StudentInvoiceSent(
        email_message_id=message,
        attachment_name=f"Invoice to {student}_October 2026.pdf",
        sent_on=date(2026, 11, 2),
        billing_month=date(2026, 10, 1),
        match=_match(student, "recipient_not_on_file", "file.pdf").model_copy(
            update={"confidence": Confidence.MEDIUM, "score": 1.0}
        ),
    )


@pytest.fixture
def repo() -> InMemoryRepository:
    """One email to an unknown address, naming student s1 (of household fam-a)."""
    r = InMemoryRepository()
    summary, named = _summary("m1"), _student("m1")
    r.upsert_invoice_sent_events([summary])
    r.upsert_student_invoices_sent([named])
    r.add_review_items(
        [
            ReviewItem(
                review_id="email",
                source=review_ref_invoice_email(summary),
                match=summary.match,
                issue_key=KEY,
            ),
            ReviewItem(
                review_id="student", source=review_ref_student_invoice(named), match=named.match
            ),
        ]
    )
    return r


LINKED = [LinkedStudent(review_id="student", household_id="fam-a")]


def _decisions(repo: InMemoryRepository) -> dict[str, tuple[ReviewDecision, str | None]]:
    return {r.review_id: (r.decision, r.decided_target_id) for r in repo.list_review_items(None)}


def test_not_an_invoice_rejects_the_email_and_its_student(repo: InMemoryRepository) -> None:
    reject_not_invoice(repo, review_id="email", linked_students=LINKED)
    assert _decisions(repo) == {
        "email": (ReviewDecision.REJECTED, None),
        "student": (ReviewDecision.REJECTED, None),
    }
    assert repo.list_invoice_sent_events() == []  # doesn't count


def test_right_address_counts_for_the_parent_and_is_remembered(repo: InMemoryRepository) -> None:
    resolve_unknown_recipient(
        repo,
        review_id="email",
        linked_students=LINKED,
        is_invoice=True,
        household_id="fam-a",
    )
    assert _decisions(repo) == {
        "email": (ReviewDecision.REASSIGNED, "fam-a"),
        "student": (ReviewDecision.ACCEPTED, None),
    }
    assert [e.match.target_id for e in repo.list_invoice_sent_events()] == ["fam-a"]
    assert [e.match.target_id for e in repo.list_student_invoices_sent()] == ["s1"]
    # next month's email to the same address arrives already counted
    later = _summary("m2")
    repo.upsert_invoice_sent_events([later])
    repo.add_review_items(
        [
            ReviewItem(
                review_id="later",
                source=review_ref_invoice_email(later),
                match=later.match,
                issue_key=KEY,
            )
        ]
    )
    assert repo.list_review_items() == []
    assert sorted(e.email_message_id for e in repo.list_invoice_sent_events()) == ["m1", "m2"]


def test_wrong_address_still_counts_but_is_not_remembered(repo: InMemoryRepository) -> None:
    resolve_unknown_recipient(
        repo,
        review_id="email",
        linked_students=LINKED,
        is_invoice=True,
        address_correct=False,
        correct_address=" Real.Parent@Example.test ",
        household_id="fam-a",
    )
    assert _decisions(repo)["email"] == (ReviewDecision.REASSIGNED, "fam-a")
    assert repo.review_rules == {}  # the mistyped address isn't learned


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"address_correct": False, "correct_address": "555-0100"}, "correct email address"),
        ({"household_id": None}, "choose the parent"),
    ],
)
def test_missing_or_bad_answers_write_nothing(
    repo: InMemoryRepository, kwargs: dict[str, object], message: str
) -> None:
    args: dict[str, object] = {"household_id": "fam-a", **kwargs}
    with pytest.raises(ValueError, match=message):
        resolve_unknown_recipient(
            repo,
            review_id="email",
            linked_students=LINKED,
            is_invoice=True,
            **args,  # type: ignore[arg-type]
        )
    assert {d for d, _ in _decisions(repo).values()} == {ReviewDecision.PENDING}


def test_student_picked_from_the_drop_down_is_used(repo: InMemoryRepository) -> None:
    linked = [LinkedStudent(review_id="student", household_id="fam-a", chosen_student_id="s2")]
    resolve_unknown_recipient(
        repo,
        review_id="email",
        linked_students=linked,
        is_invoice=True,
        household_id="fam-a",
    )
    assert _decisions(repo)["student"] == (ReviewDecision.REASSIGNED, "s2")


# ---- sent to several families


@pytest.fixture
def several() -> InMemoryRepository:
    r = InMemoryRepository()
    summary = _summary("m1", "recipient_several_families", "a@example.test, b@example.test")
    r.upsert_invoice_sent_events([summary])
    r.add_review_items(
        [
            ReviewItem(
                review_id="email",
                source=review_ref_invoice_email(summary),
                match=summary.match,
                issue_key="email:recipient_several_families:a@example.test,b@example.test",
            )
        ]
    )
    return r


def test_meant_for_several_families_counts_for_each(several: InMemoryRepository) -> None:
    resolve_several_families(
        several,
        review_id="email",
        households=["fam-b", "fam-a"],
        is_invoice=True,
        intended_for_all=True,
    )
    assert sorted(e.match.target_id or "" for e in several.list_invoice_sent_events()) == [
        "fam-a",
        "fam-b",
    ]
    assert several.review_rules  # remembered for this set of addresses


def test_meant_for_one_family_counts_for_that_one_only(several: InMemoryRepository) -> None:
    resolve_several_families(
        several,
        review_id="email",
        households=[],
        is_invoice=True,
        intended_for_all=False,
        chosen_household="fam-b",
    )
    assert [e.match.target_id for e in several.list_invoice_sent_events()] == ["fam-b"]
    assert several.review_rules == {}  # the extra recipients were a mistake


def test_several_families_needs_an_answer(several: InMemoryRepository) -> None:
    with pytest.raises(ValueError, match="choose the address"):
        resolve_several_families(
            several, review_id="email", households=[], is_invoice=True, intended_for_all=False
        )


# ---- which student?


def test_which_student_confirmed_from_the_drop_down_is_remembered() -> None:
    r = InMemoryRepository()
    named = _student("m1", "s9")
    r.upsert_student_invoices_sent([named])
    r.add_review_items(
        [
            ReviewItem(
                review_id="w",
                source=review_ref_student_invoice(named),
                match=named.match,
                issue_key="student:invoice_to_student_month:jordon",
            )
        ]
    )
    resolve_which_student(r, review_id="w", student_id="s2")
    assert [e.match.target_id for e in r.list_student_invoices_sent()] == ["s2"]
    assert r.review_rules["student:invoice_to_student_month:jordon"][1] == "s2"


def test_which_student_not_an_invoice_is_rejected() -> None:
    r = InMemoryRepository()
    named = _student("m1")
    r.add_review_items(
        [ReviewItem(review_id="w", source=review_ref_student_invoice(named), match=named.match)]
    )
    resolve_which_student(r, review_id="w", student_id=None)
    assert r.list_review_items(None)[0].decision is ReviewDecision.REJECTED


def test_source_is_gmail() -> None:  # the refs used above are email refs
    assert review_ref_invoice_email(_summary("m1")).source is Source.GMAIL
    assert isinstance(review_ref_invoice_email(_summary("m1")), SourceRef)


# ---- student from another family


@pytest.fixture
def other() -> InMemoryRepository:
    """Jordan (s9, another family) named in an email to fam-a (students s1, s2)."""
    r = InMemoryRepository()
    named = _student("m1", "s9").model_copy(
        update={
            "match": _match("s9", "student_in_other_family", "x").model_copy(
                update={"confidence": Confidence.MEDIUM, "score": 1.0}
            )
        }
    )
    r.upsert_student_invoices_sent([named])
    r.add_review_items(
        [
            ReviewItem(
                review_id="o",
                source=review_ref_student_invoice(named),
                match=named.match,
                issue_key="student:student_in_other_family:s9",
            )
        ]
    )
    return r


def test_other_family_right_invoice_credits_the_recipient_family_for_the_month(
    other: InMemoryRepository,
) -> None:
    from invoice_tracking.services.review import resolve_other_family_student

    resolve_other_family_student(
        other,
        review_id="o",
        is_invoice=True,
        wrong_student_attached=False,
        recipient_students=["s2", "s1"],
    )
    credited = sorted(
        (e.match.target_id or "", e.billing_month) for e in other.list_student_invoices_sent()
    )
    assert credited == [("s1", date(2026, 10, 1)), ("s2", date(2026, 10, 1))]
    assert other.review_rules == {}  # not remembered


@pytest.mark.parametrize(("is_invoice", "wrong"), [(False, False), (True, True)])
def test_other_family_not_invoice_or_wrong_attachment_does_not_count(
    other: InMemoryRepository, is_invoice: bool, wrong: bool
) -> None:
    from invoice_tracking.services.review import resolve_other_family_student

    resolve_other_family_student(
        other, review_id="o", is_invoice=is_invoice, wrong_student_attached=wrong
    )
    assert other.list_student_invoices_sent() == []
    assert other.list_review_items(None)[0].decision is ReviewDecision.REJECTED


def test_other_family_needs_students_to_credit(other: InMemoryRepository) -> None:
    from invoice_tracking.services.review import resolve_other_family_student

    with pytest.raises(ValueError, match="no students"):
        resolve_other_family_student(other, review_id="o", is_invoice=True)
    assert other.list_review_items()[0].decision is ReviewDecision.PENDING


# ---- months guessed from send date


def _monthless(message: str = "m5") -> InvoiceSentEvent:
    return InvoiceSentEvent(
        email_message_id=message,
        sent_on=date(2026, 11, 8),
        invoice_attachments=2,
        unnamed_invoice_count=2,
        match=ParsedMatch(
            target_id="fam-a",
            score=1.0,
            confidence=Confidence.HIGH,
            source_text="pat@example.test",
            rule_id="recipient_email",
        ),
    )


@pytest.fixture
def months_repo() -> InMemoryRepository:
    from invoice_tracking.ports.repository import review_ref_invoice_months

    r = InMemoryRepository()
    event = _monthless()
    r.upsert_invoice_sent_events([event])
    r.add_review_items(
        [
            ReviewItem(
                review_id="mo",
                source=review_ref_invoice_months(event),
                match=event.match.model_copy(
                    update={"confidence": Confidence.MEDIUM, "rule_id": "months_from_send_date"}
                ),
            )
        ]
    )
    return r


def test_ticked_months_become_the_emails_months(months_repo: InMemoryRepository) -> None:
    from invoice_tracking.services.review import resolve_guessed_months

    resolve_guessed_months(
        months_repo,
        review_id="mo",
        email_message_id="m5",
        months=[date(2026, 10, 1), date(2026, 9, 1)],
    )
    (event,) = months_repo.list_invoice_sent_events()
    assert event.billing_months == (date(2026, 9, 1), date(2026, 10, 1))
    assert not event.months_unknown
    assert months_repo.list_review_items(None)[0].decision is ReviewDecision.ACCEPTED
    months_repo.upsert_invoice_sent_events([_monthless()])  # a re-sync re-parses it
    assert months_repo.list_invoice_sent_events()[0].billing_months == (
        date(2026, 9, 1),
        date(2026, 10, 1),
    )


def test_no_month_ticked_saves_nothing(months_repo: InMemoryRepository) -> None:
    from invoice_tracking.services.review import resolve_guessed_months

    with pytest.raises(ValueError, match="at least one month"):
        resolve_guessed_months(months_repo, review_id="mo", email_message_id="m5", months=[])
    assert months_repo.list_review_items()[0].decision is ReviewDecision.PENDING
    assert months_repo.list_invoice_sent_events()[0].billing_months == ()


def test_ticked_months_change_what_reconcile_credits(months_repo: InMemoryRepository) -> None:
    """2 month-less invoices for one student: guessed -> all on one due date; ticked
    September + October -> one for each."""
    from invoice_tracking.domain.enums import BillingMonth
    from invoice_tracking.services.reconciliation import count_family_invoices
    from invoice_tracking.services.review import resolve_guessed_months

    due = {date(2026, 10, 1): ("s1",), date(2026, 11, 1): ("s1",)}  # bill Sep, Oct

    def found() -> dict[date, int]:
        findings = count_family_invoices(
            "fam-a",
            due,
            date(2026, 12, 1),
            months_repo.list_invoice_sent_events(),
            billing_month=BillingMonth.PREVIOUS,
            early_days=2,
            today=date(2026, 12, 7),
            reminder_delay_days=7,
        )
        return {f.scheduled_on: f.found for f in findings}

    assert found() == {date(2026, 10, 1): 0, date(2026, 11, 1): 2}  # send-date window
    resolve_guessed_months(
        months_repo,
        review_id="mo",
        email_message_id="m5",
        months=[date(2026, 9, 1), date(2026, 10, 1)],
    )
    assert found() == {date(2026, 10, 1): 1, date(2026, 11, 1): 1}


# ---- no invoice attached


def _empty_email(months: tuple[date, ...] = ()) -> InvoiceSentEvent:
    return InvoiceSentEvent(
        email_message_id="m8",
        sent_on=date(2026, 11, 3),
        invoice_attachments=0,
        unnamed_invoice_count=0,
        billing_months=months,
        match=ParsedMatch(
            target_id="fam-a",
            score=1.0,
            confidence=Confidence.LOW,
            source_text="pat@example.test",
            rule_id="no_invoice_attachment",
        ),
    )


def _no_attachment_repo(months: tuple[date, ...] = ()) -> InMemoryRepository:
    r = InMemoryRepository()
    event = _empty_email(months)
    r.upsert_invoice_sent_events([event])
    r.add_review_items(
        [ReviewItem(review_id="na", source=review_ref_invoice_email(event), match=event.match)]
    )
    return r


def test_no_attachment_not_an_invoice_does_not_count() -> None:
    from invoice_tracking.services.review import resolve_no_attachment

    r = _no_attachment_repo()
    resolve_no_attachment(r, review_id="na", email_message_id="m8", is_invoice=False)
    assert r.list_invoice_sent_events() == []


def test_missing_attachment_counts_as_an_email_with_no_invoices() -> None:
    from invoice_tracking.services.review import resolve_no_attachment

    r = _no_attachment_repo((date(2026, 10, 1),))
    resolve_no_attachment(
        r, review_id="na", email_message_id="m8", is_invoice=True, attachment_missing=True
    )
    (event,) = r.list_invoice_sent_events()
    assert event.invoice_attachments == 0  # still short: the invoice wasn't sent


def test_nothing_missing_counts_one_invoice_per_student_per_named_month() -> None:
    from invoice_tracking.services.review import resolve_no_attachment

    months = (date(2026, 9, 1), date(2026, 10, 1))  # "Invoice for September and October"
    r = _no_attachment_repo(months)
    resolve_no_attachment(
        r,
        review_id="na",
        email_message_id="m8",
        is_invoice=True,
        attachment_missing=False,
        students=2,
        known_months=months,
    )
    (event,) = r.list_invoice_sent_events()
    assert (event.invoice_attachments, event.unnamed_invoice_count) == (4, 4)
    assert event.billing_months == months
    r.upsert_invoice_sent_events([_empty_email(months)])  # a re-sync can't undo it
    assert r.list_invoice_sent_events()[0].invoice_attachments == 4


def test_nothing_missing_without_months_uses_the_ticked_ones() -> None:
    from invoice_tracking.services.review import resolve_no_attachment

    r = _no_attachment_repo()
    with pytest.raises(ValueError, match="at least one month"):
        resolve_no_attachment(
            r,
            review_id="na",
            email_message_id="m8",
            is_invoice=True,
            attachment_missing=False,
            students=1,
        )
    resolve_no_attachment(
        r,
        review_id="na",
        email_message_id="m8",
        is_invoice=True,
        attachment_missing=False,
        students=1,
        ticked_months=[date(2026, 10, 1)],
    )
    (event,) = r.list_invoice_sent_events()
    assert (event.invoice_attachments, event.billing_months) == (1, (date(2026, 10, 1),))


@pytest.mark.parametrize(
    ("taught_by", "decision"),
    [
        ("c1", ReviewDecision.REASSIGNED),
        (OWNER_TARGET, ReviewDecision.REASSIGNED),
        (None, ReviewDecision.REJECTED),
    ],
)
def test_resolve_lesson_teacher(taught_by: str | None, decision: ReviewDecision) -> None:
    r = InMemoryRepository()
    match = _match(None, "lesson_staff_unknown", "Alex Example (Lesson with Robin New)")
    ref = SourceRef(source=Source.CALENDAR, source_id="lesson:evt-1")
    r.add_review_items([ReviewItem(review_id="l", source=ref, match=match)])
    resolve_lesson_teacher(r, review_id="l", taught_by=taught_by)
    item = r.review_items["l"]
    assert (item.decision, item.decided_target_id) == (decision, taught_by)


@pytest.mark.parametrize(
    ("staff_id", "decision"), [("c1", ReviewDecision.REASSIGNED), (None, ReviewDecision.REJECTED)]
)
def test_resolve_staff_payment(staff_id: str | None, decision: ReviewDecision) -> None:
    r = InMemoryRepository()
    match = _match(None, "staff_payee_not_found", "Interac e-Transfer: Your $5.00 transfer")
    ref = SourceRef(source=Source.GMAIL, source_id="staff_payment:b1")
    r.add_review_items([ReviewItem(review_id="p", source=ref, match=match, issue_key="k")])
    resolve_staff_payment(r, review_id="p", staff_id=staff_id)
    item = r.review_items["p"]
    assert (item.decision, item.decided_target_id) == (decision, staff_id)
    assert ("k" in r.review_rules) is (decision is ReviewDecision.REASSIGNED)


@pytest.mark.parametrize(("household", "target"), [("fam-a", "fam-a"), (None, NOT_A_FAMILY_TARGET)])
def test_resolve_family_payer_is_remembered_either_way(household: str | None, target: str) -> None:
    r = InMemoryRepository()
    match = _match(None, "payer_not_on_file", "Interac e-Transfer: You've received $5.00")
    ref = SourceRef(source=Source.GMAIL, source_id="family_payment:f1")
    r.add_review_items([ReviewItem(review_id="p", source=ref, match=match, issue_key="k")])
    resolve_family_payer(r, review_id="p", household_id=household)
    item = r.review_items["p"]
    assert (item.decision, item.decided_target_id) == (ReviewDecision.REASSIGNED, target)
    assert r.review_rules["k"] == (ReviewDecision.REASSIGNED, target)
