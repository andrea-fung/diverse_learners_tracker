"""SqliteRepository against a real temporary database. Fictional data only."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import Engine

from invoice_tracking.domain.enums import (
    Confidence,
    InvoiceMatchLevel,
    InvoiceStatus,
    LessonStatus,
    ReminderKind,
    ReminderOutcome,
    ReviewDecision,
)
from invoice_tracking.domain.models import (
    NOT_A_FAMILY_TARGET,
    OWNER_TARGET,
    Attendance,
    FamilyPayment,
    Invoice,
    InvoiceEmailCheck,
    InvoiceFinding,
    InvoiceSentEvent,
    LessonRecord,
    ParsedMatch,
    RawEmail,
    Reminder,
    ReviewItem,
    Staff,
    StaffBalance,
    StaffPayment,
    StaffWeek,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.ports import Repository, ReviewDecisions
from invoice_tracking.ports.repository import (
    review_ref_family_payment,
    review_ref_invoice_email,
    review_ref_lesson,
    review_ref_staff_payment,
    review_ref_student_invoice,
)
from invoice_tracking.storage.sqlite_repository import SqliteRepository
from tests.fakes import InMemoryRepository
from tests.fakes.fixtures import load_models

STUDENTS = load_models("tutorbird/students.json", Student)
INVOICES = load_models("tutorbird/invoices.json", Invoice)
NOV2, NOV3 = date(2026, 11, 2), date(2026, 11, 3)


@pytest.fixture
def sqlite(engine: Engine) -> SqliteRepository:
    return SqliteRepository(engine)


def _match(target: str | None, confidence: Confidence = Confidence.HIGH) -> ParsedMatch:
    return ParsedMatch(
        target_id=target,
        score=1.0 if confidence is Confidence.HIGH else 0.7,
        confidence=confidence,
        source_text="fixture",
        rule_id="test_rule",
    )


def _student_sent(attachment: str, target: str | None, conf: Confidence) -> StudentInvoiceSent:
    return StudentInvoiceSent(
        email_message_id="msg-1",
        attachment_name=attachment,
        sent_on=NOV2,
        billing_month=date(2026, 10, 1),
        match=_match(target, conf),
    )


def _summary(message_id: str, family: str | None, conf: Confidence) -> InvoiceSentEvent:
    return InvoiceSentEvent(
        email_message_id=message_id,
        sent_on=NOV2,
        invoice_attachments=2,
        unnamed_invoice_count=1,
        unnamed_by_month=((date(2026, 10, 1), 1),),
        billing_months=(date(2026, 9, 1), date(2026, 10, 1)),
        match=_match(family, conf),
    )


def _review(ref_source: object, match: ParsedMatch, review_id: str = "r1") -> ReviewItem:
    return ReviewItem(review_id=review_id, source=ref_source, match=match)  # type: ignore[arg-type]


# ---- contract and idempotency


def test_sqlite_meets_both_ports(sqlite: SqliteRepository) -> None:
    assert isinstance(sqlite, Repository)
    assert isinstance(sqlite, ReviewDecisions)


def test_last_sync_round_trip(sqlite: SqliteRepository) -> None:
    assert sqlite.get_last_sync_at() is None
    when = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    sqlite.set_last_sync_at(when)
    assert sqlite.get_last_sync_at() == when


def test_reminder_check_day_is_kept_apart_for_dry_and_live_runs(sqlite: SqliteRepository) -> None:
    assert sqlite.get_reminder_check_on(dry_run=False) is None
    sqlite.set_reminder_check_on(date(2026, 12, 8), dry_run=True)
    assert sqlite.get_reminder_check_on(dry_run=True) == date(2026, 12, 8)
    assert sqlite.get_reminder_check_on(dry_run=False) is None
    sqlite.set_reminder_check_on(date(2027, 1, 8), dry_run=True)
    assert sqlite.get_reminder_check_on(dry_run=True) == date(2027, 1, 8)


def test_last_sync_requires_timezone(sqlite: SqliteRepository) -> None:
    with pytest.raises(ValueError, match="timezone"):
        sqlite.set_last_sync_at(datetime(2026, 11, 12))


def test_in_memory_contract_upsert_is_idempotent() -> None:
    """The contract SqliteRepository must also meet, shown against the fake."""
    repo = InMemoryRepository()
    first = repo.upsert_students(STUDENTS)
    second = repo.upsert_students(STUDENTS)
    assert (first.inserted, first.unchanged) == (4, 0)
    assert (second.inserted, second.unchanged) == (0, 4)


def test_sqlite_upsert_is_idempotent(sqlite: SqliteRepository) -> None:
    first = sqlite.upsert_students(STUDENTS)
    assert (first.inserted, first.updated, first.unchanged) == (4, 0, 0)
    second = sqlite.upsert_students(STUDENTS)
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, 4)


def test_changed_student_is_updated(sqlite: SqliteRepository) -> None:
    sqlite.upsert_students(STUDENTS)
    changed = [STUDENTS[0].model_copy(update={"active": False}), *STUDENTS[1:]]
    result = sqlite.upsert_students(changed)
    assert (result.updated, result.unchanged) == (1, 3)
    stored = {s.student_id: s for s in sqlite.list_students()}
    assert stored[STUDENTS[0].student_id].active is False


@pytest.mark.parametrize(
    ("upsert", "listing", "items"),
    [
        ("upsert_students", "list_students", STUDENTS),
        ("upsert_invoices", "list_invoices", INVOICES),
        (
            "upsert_staff",
            "list_staff",
            [Staff(staff_id="st-1", name="Morgan Teacher", aliases=("Morgan", "Mo"))],
        ),
    ],
)
def test_round_trip_returns_equal_models(
    sqlite: SqliteRepository, upsert: str, listing: str, items: list[object]
) -> None:
    getattr(sqlite, upsert)(items)
    stored = getattr(sqlite, listing)()
    assert sorted(map(repr, stored)) == sorted(map(repr, items))


def test_invoices_since_filters_on_issue_date(sqlite: SqliteRepository) -> None:
    sqlite.upsert_invoices(INVOICES)
    cutoff = date(2026, 11, 1)
    assert {i.invoice_id for i in sqlite.list_invoices(since=cutoff)} == {
        i.invoice_id for i in INVOICES if i.issued_on >= cutoff
    }


# ---- evidence and review decisions


def test_evidence_round_trip_including_months(sqlite: SqliteRepository) -> None:
    summary = _summary("msg-1", "fam-a", Confidence.HIGH)
    sqlite.upsert_invoice_sent_events([summary])
    assert sqlite.list_invoice_sent_events() == [summary]
    assert sqlite.upsert_invoice_sent_events([summary]).unchanged == 1


def test_accepted_only_hides_evidence_awaiting_review(sqlite: SqliteRepository) -> None:
    sure = _student_sent("Invoice to Alex_October 2026.pdf", "TB-S-0001", Confidence.HIGH)
    unsure = _student_sent("Invoice to Jordan_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM)
    sqlite.upsert_student_invoices_sent([sure, unsure])
    assert sqlite.list_student_invoices_sent() == [sure]
    assert len(sqlite.list_student_invoices_sent(accepted_only=False)) == 2


@pytest.mark.parametrize(
    ("decision", "target", "counts_for"),
    [
        (ReviewDecision.PENDING, None, None),
        (ReviewDecision.REJECTED, None, None),
        (ReviewDecision.ACCEPTED, None, "TB-S-0002"),
        (ReviewDecision.REASSIGNED, "TB-S-0004", "TB-S-0004"),
    ],
)
def test_review_decision_decides_whether_evidence_counts(
    sqlite: SqliteRepository,
    decision: ReviewDecision,
    target: str | None,
    counts_for: str | None,
) -> None:
    unsure = _student_sent("Invoice to Jordan_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM)
    sqlite.upsert_student_invoices_sent([unsure])
    sqlite.add_review_items([_review(review_ref_student_invoice(unsure), unsure.match)])
    if decision is not ReviewDecision.PENDING:
        sqlite.decide("r1", decision, target)
    counted = sqlite.list_student_invoices_sent()
    assert [e.match.target_id for e in counted] == ([counts_for] if counts_for else [])
    if counted:
        assert counted[0].match.confidence is Confidence.HIGH


def test_unmatched_email_reassigned_to_a_household_counts(sqlite: SqliteRepository) -> None:
    unmatched = _summary("msg-9", None, Confidence.LOW)
    sqlite.upsert_invoice_sent_events([unmatched])
    sqlite.add_review_items([_review(review_ref_invoice_email(unmatched), unmatched.match)])
    sqlite.decide("r1", ReviewDecision.ACCEPTED)  # accepting "no family" means nothing
    assert sqlite.list_invoice_sent_events() == []
    sqlite.decide("r1", ReviewDecision.REASSIGNED, "fam-a")
    (counted,) = sqlite.list_invoice_sent_events()
    assert counted.match.target_id == "fam-a"


def test_reparsed_email_replaces_its_old_summary(sqlite: SqliteRepository) -> None:
    """Once the household is known, the old 'unmatched' summary must not linger."""
    sqlite.upsert_invoice_sent_events([_summary("msg-9", None, Confidence.LOW)])
    sqlite.upsert_invoice_sent_events([_summary("msg-9", "fam-a", Confidence.HIGH)])
    stored = sqlite.list_invoice_sent_events(accepted_only=False)
    assert [e.match.target_id for e in stored] == ["fam-a"]


def test_staff_payment_review_and_replacement(sqlite: SqliteRepository) -> None:
    unsure = StaffPayment(
        email_message_id="msg-1",
        payment_key="KEY-1",
        paid_on=NOV3,
        amount_cents=123456,
        match=_match("st-1", Confidence.MEDIUM),
    )
    assert sqlite.upsert_staff_payments([unsure]).inserted == 1
    assert sqlite.upsert_staff_payments([unsure]).unchanged == 1
    assert sqlite.list_staff_payments() == []
    assert sqlite.list_staff_payments(accepted_only=False) == [unsure]
    sqlite.add_review_items([_review(review_ref_staff_payment(unsure), unsure.match)])
    sqlite.decide("r1", ReviewDecision.ACCEPTED)
    assert [p.match.target_id for p in sqlite.list_staff_payments()] == ["st-1"]


def _family_payment(
    message_id: str, target: str | None, candidates: tuple[str, ...] = ()
) -> FamilyPayment:
    return FamilyPayment(
        email_message_id=message_id,
        payment_key=f"KEY-{message_id}",
        paid_on=NOV3,
        amount_cents=15000,
        payer_name="Jo Payer",
        candidates=candidates,
        match=_match(target, Confidence.HIGH if target else Confidence.MEDIUM),
    )


def test_family_payments_round_trip_and_review(sqlite: SqliteRepository) -> None:
    known = _family_payment("f1", "fam-a")
    several = _family_payment("f2", None, ("fam-a", "fam-b"))
    unknown = _family_payment("f3", None)
    assert sqlite.upsert_family_payments([known, several, unknown]).inserted == 3
    assert sqlite.upsert_family_payments([known, several, unknown]).unchanged == 3
    assert sqlite.list_family_payments(accepted_only=False) == [known, several, unknown]
    assert sqlite.list_family_payments() == [known]
    assert sqlite.list_family_payments(date(2026, 11, 4)) == []
    sqlite.add_review_items(
        [
            _review(review_ref_family_payment(several), several.match, "r2"),
            _review(review_ref_family_payment(unknown), unknown.match, "r3"),
        ]
    )
    sqlite.decide("r2", ReviewDecision.REASSIGNED, "fam-b")
    sqlite.decide("r3", ReviewDecision.REASSIGNED, NOT_A_FAMILY_TARGET)
    counted = {p.email_message_id: p.match.target_id for p in sqlite.list_family_payments()}
    assert counted == {"f1": "fam-a", "f2": "fam-b"}  # "not a family" never counts


def test_resync_never_duplicates_or_resets_a_review_item(sqlite: SqliteRepository) -> None:
    unsure = _student_sent("Invoice to Jordan_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM)
    item = _review(review_ref_student_invoice(unsure), unsure.match)
    assert sqlite.add_review_items([item]).inserted == 1
    sqlite.decide("r1", ReviewDecision.REJECTED)
    again = sqlite.add_review_items([item, item.model_copy(update={"review_id": "r2"})])
    assert again.unchanged == 2  # same id, and same source under another id
    (stored,) = sqlite.list_review_items(decision=None)
    assert stored.decision is ReviewDecision.REJECTED
    assert sqlite.list_review_items() == []  # nothing pending


def test_decide_validates(sqlite: SqliteRepository) -> None:
    with pytest.raises(ValueError, match="target_id"):
        sqlite.decide("r1", ReviewDecision.REASSIGNED)
    with pytest.raises(KeyError):
        sqlite.decide("missing", ReviewDecision.ACCEPTED)


# ---- findings and reminders


def test_replace_findings_swaps_everything(sqlite: SqliteRepository) -> None:
    finding = InvoiceFinding(
        level=InvoiceMatchLevel.FAMILY,
        family_id="fam-a",
        scheduled_on=date(2026, 11, 1),
        student_ids=("s1", "s2"),
        expected=2,
        found=1,
        status=InvoiceStatus.OVERDUE,
    )
    check = InvoiceEmailCheck(
        email_message_id="msg-1",
        family_id="fam-a",
        sent_on=NOV2,
        billing_months=(date(2026, 10, 1),),
        expected=2,
        found=1,
        missing=(("s2", date(2026, 10, 1)),),
    )
    staff = StaffBalance(
        staff_id="st-1",
        minutes=150,
        owed_cents=7500,
        paid_cents=5000,
        last_paid_on=NOV3,
        weeks=(StaffWeek(week_start=NOV2, minutes=60, owed_cents=3000, unpaid_cents=2500),),
    )
    sqlite.replace_findings([finding], [staff], [check])
    assert sqlite.list_invoice_findings() == [finding]
    assert sqlite.list_invoice_email_checks() == [check]
    assert sqlite.list_staff_balances() == [staff]
    sqlite.replace_findings([], [])
    assert sqlite.list_invoice_findings() == []
    assert sqlite.list_invoice_email_checks() == []


def test_replace_findings_is_all_or_nothing(sqlite: SqliteRepository) -> None:
    first = InvoiceFinding(
        level=InvoiceMatchLevel.STUDENT,
        family_id="fam-a",
        scheduled_on=date(2026, 11, 1),
        student_ids=("s1",),
        expected=1,
        found=1,
        status=InvoiceStatus.SENT_ON_TIME,
    )
    sqlite.replace_findings([first], [])
    with pytest.raises(Exception):  # noqa: B017, PT011 (duplicate primary key)
        sqlite.replace_findings([first, first], [])
    assert sqlite.list_invoice_findings() == [first]  # the old result survived


def _reminder(outcome: ReminderOutcome, minute: int) -> Reminder:
    return Reminder(
        dedupe_key="invoice_not_sent:fam-a:2026-11-01",
        kind=ReminderKind.INVOICE_NOT_SENT,
        subject_id="fam-a",
        due_on=date(2026, 11, 1),
        outcome=outcome,
        attempted_at=datetime(2026, 11, 12, 9, minute, tzinfo=UTC),
    )


def test_reminder_log_sends_a_key_only_once(sqlite: SqliteRepository) -> None:
    sqlite.log_reminder(_reminder(ReminderOutcome.DRY_RUN, 0))
    assert sqlite.last_sent_reminder("invoice_not_sent:fam-a:2026-11-01") is None
    sent = _reminder(ReminderOutcome.SENT, 1)
    sqlite.log_reminder(sent)
    assert sqlite.last_sent_reminder(sent.dedupe_key) == sent
    with pytest.raises(ValueError, match="already sent"):
        sqlite.log_reminder(_reminder(ReminderOutcome.SENT, 2))
    sqlite.log_reminder(_reminder(ReminderOutcome.SKIPPED_DUPLICATE, 3))
    assert [r.outcome for r in sqlite.list_reminders()] == [
        ReminderOutcome.SKIPPED_DUPLICATE,
        ReminderOutcome.SENT,
        ReminderOutcome.DRY_RUN,
    ]
    assert len(sqlite.list_reminders(limit=1)) == 1


@pytest.mark.parametrize(
    "decision", [d for d in ReviewDecision if d is not ReviewDecision.SUPERSEDED]
)
def test_fake_applies_review_decisions_like_sqlite(
    sqlite: SqliteRepository, decision: ReviewDecision
) -> None:
    """Tests that use the in-memory fake must see the same evidence as production."""
    unsure = _student_sent("Invoice to Jordan_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM)
    unmatched = _summary("msg-9", None, Confidence.LOW)
    target = "fam-a" if decision is ReviewDecision.REASSIGNED else None
    results = []
    for repo in (sqlite, InMemoryRepository()):
        repo.upsert_student_invoices_sent([unsure])
        repo.upsert_invoice_sent_events([unmatched])
        repo.add_review_items(
            [
                _review(review_ref_student_invoice(unsure), unsure.match, "r1"),
                _review(review_ref_invoice_email(unmatched), unmatched.match, "r2"),
            ]
        )
        if decision is not ReviewDecision.PENDING:
            repo.decide("r1", decision, target)
            repo.decide("r2", decision, target)
        results.append((repo.list_student_invoices_sent(), repo.list_invoice_sent_events()))
    assert results[0] == results[1]


# ---- superseded review items (closed by the sync)


@pytest.fixture(params=["sqlite", "fake"])
def any_repo(request: pytest.FixtureRequest, sqlite: SqliteRepository) -> Repository:
    return sqlite if request.param == "sqlite" else InMemoryRepository()


def _two_items(repo: Repository) -> tuple[ReviewItem, ReviewItem]:
    a = _student_sent("Invoice to Jordan_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM)
    b = _summary("msg-9", None, Confidence.LOW)
    items = (
        _review(review_ref_student_invoice(a), a.match, "r1"),
        _review(review_ref_invoice_email(b), b.match, "r2"),
    )
    repo.add_review_items(items)
    return items


def test_supersede_closes_only_pending_items(any_repo: Repository) -> None:
    _two_items(any_repo)
    any_repo.decide("r2", ReviewDecision.REJECTED)  # type: ignore[attr-defined]
    assert any_repo.supersede_review_items(["r1", "r2", "missing"]) == 1
    decisions = {r.review_id: r.decision for r in any_repo.list_review_items(decision=None)}
    assert decisions == {"r1": ReviewDecision.SUPERSEDED, "r2": ReviewDecision.REJECTED}
    assert any_repo.list_review_items() == []  # superseded is not pending


def test_superseded_item_reopens_when_offered_again(any_repo: Repository) -> None:
    first, _ = _two_items(any_repo)
    any_repo.supersede_review_items(["r1"])
    newer = first.match.model_copy(update={"score": 0.75})
    result = any_repo.add_review_items([first.model_copy(update={"match": newer})])
    assert (result.inserted, result.updated) == (0, 1)
    (reopened,) = [r for r in any_repo.list_review_items() if r.review_id == "r1"]
    assert reopened.match.score == 0.75
    again = any_repo.add_review_items([first])  # pending now: left as is
    assert again.unchanged == 1


def test_supersede_cannot_be_chosen_as_a_review_decision(any_repo: Repository) -> None:
    _two_items(any_repo)
    with pytest.raises(ValueError, match="sync"):
        any_repo.decide("r1", ReviewDecision.SUPERSEDED)  # type: ignore[attr-defined]


def test_remove_email_evidence(any_repo: Repository) -> None:
    keep = _student_sent("Invoice to Alex_October 2026.pdf", "TB-S-0001", Confidence.HIGH)
    gone = keep.model_copy(update={"email_message_id": "msg-9"})
    any_repo.upsert_student_invoices_sent([keep, gone])
    any_repo.upsert_invoice_sent_events([_summary("msg-9", None, Confidence.LOW)])
    assert any_repo.remove_email_evidence(["msg-9", "missing"]) == 2
    assert [e.email_message_id for e in any_repo.list_student_invoices_sent()] == ["msg-1"]
    assert any_repo.list_invoice_sent_events(accepted_only=False) == []


# ---- identical issues: decided together, accepted answers remembered


def _keyed(review_id: str, event: StudentInvoiceSent, key: str | None) -> ReviewItem:
    return ReviewItem(
        review_id=review_id,
        source=review_ref_student_invoice(event),
        match=event.match,
        issue_key=key,
    )


def _unsure(message_id: str) -> StudentInvoiceSent:
    return _student_sent(
        "Invoice to Jordon_October 2026.pdf", "TB-S-0002", Confidence.MEDIUM
    ).model_copy(update={"email_message_id": message_id})


KEY = "student:invoice_to_student_month:jordon"


def test_deciding_one_item_decides_its_identical_pending_items(any_repo: Repository) -> None:
    a, b, c = _unsure("m1"), _unsure("m2"), _unsure("m3")
    any_repo.add_review_items(
        [_keyed("r1", a, KEY), _keyed("r2", b, KEY), _keyed("r3", c, "student:other:x")]
    )
    any_repo.decide("r1", ReviewDecision.REASSIGNED, "TB-S-0004")  # type: ignore[attr-defined]
    decided = {
        r.review_id: (r.decision, r.decided_target_id) for r in any_repo.list_review_items(None)
    }
    assert decided == {
        "r1": (ReviewDecision.REASSIGNED, "TB-S-0004"),
        "r2": (ReviewDecision.REASSIGNED, "TB-S-0004"),  # same issue
        "r3": (ReviewDecision.PENDING, None),  # a different issue
    }


@pytest.mark.parametrize(
    ("decision", "target"),
    [(ReviewDecision.ACCEPTED, None), (ReviewDecision.REASSIGNED, "TB-S-0004")],
)
def test_accepted_answer_is_used_for_future_identical_issues(
    any_repo: Repository, decision: ReviewDecision, target: str | None
) -> None:
    first, later = _unsure("m1"), _unsure("m9")
    any_repo.upsert_student_invoices_sent([first, later])
    any_repo.add_review_items([_keyed("r1", first, KEY)])
    any_repo.decide("r1", decision, target)  # type: ignore[attr-defined]
    result = any_repo.add_review_items([_keyed("r9", later, KEY)])  # next month's email
    assert result.inserted == 1
    assert any_repo.list_review_items() == []  # never reaches the queue
    counted = [e.email_message_id for e in any_repo.list_student_invoices_sent()]
    assert sorted(counted) == ["m1", "m9"]  # the remembered answer makes it count


def test_rejection_is_not_remembered(any_repo: Repository) -> None:
    first, later = _unsure("m1"), _unsure("m9")
    any_repo.add_review_items([_keyed("r1", first, KEY)])
    any_repo.decide("r1", ReviewDecision.ACCEPTED)  # type: ignore[attr-defined]
    # changing your mind to "reject" forgets the remembered answer
    any_repo.decide("r1", ReviewDecision.REJECTED)  # type: ignore[attr-defined]
    any_repo.add_review_items([_keyed("r9", later, KEY)])
    assert [r.review_id for r in any_repo.list_review_items()] == ["r9"]


def test_items_without_a_key_are_never_grouped_or_remembered(any_repo: Repository) -> None:
    a, b = _unsure("m1"), _unsure("m2")
    any_repo.add_review_items([_keyed("r1", a, None), _keyed("r2", b, None)])
    any_repo.decide("r1", ReviewDecision.ACCEPTED)  # type: ignore[attr-defined]
    assert [r.review_id for r in any_repo.list_review_items()] == ["r2"]


def test_reopened_item_takes_the_remembered_answer(any_repo: Repository) -> None:
    first, other = _unsure("m1"), _unsure("m2")
    any_repo.add_review_items([_keyed("r2", other, KEY)])
    any_repo.supersede_review_items(["r2"])
    any_repo.add_review_items([_keyed("r1", first, KEY)])
    any_repo.decide("r1", ReviewDecision.ACCEPTED)  # type: ignore[attr-defined]
    any_repo.add_review_items([_keyed("r2", other, KEY)])  # its row became uncertain again
    decided = {r.review_id: r.decision for r in any_repo.list_review_items(None)}
    assert decided["r2"] is ReviewDecision.ACCEPTED


def test_an_item_stored_without_a_key_gets_one_and_keeps_its_decision(
    any_repo: Repository,
) -> None:
    event = _unsure("m1")
    any_repo.add_review_items([_keyed("r1", event, None)])  # before issue keys existed
    result = any_repo.add_review_items([_keyed("r1", event, KEY)])
    assert result.unchanged == 1
    (item,) = any_repo.list_review_items()
    assert (item.issue_key, item.decision) == (KEY, ReviewDecision.PENDING)


def test_pending_item_takes_the_latest_reason_but_decided_items_do_not(
    any_repo: Repository,
) -> None:
    a, b = _unsure("m1"), _unsure("m2")
    any_repo.add_review_items([_keyed("r1", a, None), _keyed("r2", b, None)])
    any_repo.decide("r2", ReviewDecision.REJECTED)  # type: ignore[attr-defined]
    newer = a.match.model_copy(update={"rule_id": "recipient_not_on_file"})
    any_repo.add_review_items(
        [
            _keyed("r1", a.model_copy(update={"match": newer}), KEY),
            _keyed("r2", b.model_copy(update={"match": newer}), KEY),
        ]
    )
    items = {r.review_id: r for r in any_repo.list_review_items(None)}
    assert (items["r1"].match.rule_id, items["r1"].issue_key) == ("recipient_not_on_file", KEY)
    assert items["r2"].match.rule_id == "test_rule"  # decided: untouched
    assert items["r2"].decision is ReviewDecision.REJECTED


def test_sent_email_headers_round_trip_and_can_be_forgotten(any_repo: Repository) -> None:
    email = RawEmail(
        message_id="m1",
        sent_at=datetime(2026, 11, 2, 17, tzinfo=UTC),
        to=("a@example.test", "b@example.test"),
        subject="Invoice for October",
        attachment_names=("Invoice to Alex_October 2026.pdf",),
    )
    assert any_repo.upsert_sent_emails([email]).inserted == 1
    assert any_repo.upsert_sent_emails([email]).unchanged == 1
    assert any_repo.get_sent_emails(["m1", "missing"]) == {"m1": email}
    any_repo.forget_sent_emails(["m1"])
    assert any_repo.get_sent_emails(["m1"]) == {}


def test_month_corrections_apply_on_read_and_survive_a_resync(sqlite: SqliteRepository) -> None:
    event = _summary("msg-5", "fam-a", Confidence.HIGH).model_copy(
        update={"billing_months": (), "unnamed_by_month": ()}
    )
    sqlite.upsert_invoice_sent_events([event])
    sqlite.correct_invoice_months("msg-5", [date(2026, 10, 1), date(2026, 9, 1)])
    sqlite.upsert_invoice_sent_events([event])  # re-parsed by a later sync
    (stored,) = sqlite.list_invoice_sent_events()
    assert stored.billing_months == (date(2026, 9, 1), date(2026, 10, 1))
    with pytest.raises(ValueError, match="first days"):
        sqlite.correct_invoice_months("msg-5", [date(2026, 9, 15)])


def test_last_sent_on_round_trips(sqlite: SqliteRepository) -> None:
    finding = InvoiceFinding(
        level=InvoiceMatchLevel.STUDENT,
        family_id="fam-a",
        scheduled_on=date(2026, 11, 1),
        student_ids=("s1",),
        expected=1,
        found=1,
        status=InvoiceStatus.SENT_ON_TIME,
        sent_on=date(2026, 10, 30),
        last_sent_on=date(2026, 11, 4),
    )
    sqlite.replace_findings([finding], [])
    assert sqlite.list_invoice_findings() == [finding]


# ---- lessons (docs/PAYMENTS.md section 5.3), on both repositories -----------------

LESSON_DAY = datetime(2026, 11, 3, 21, 0, tzinfo=UTC)


def _lesson(event_id: str, hours: int, status: LessonStatus, target: str | None) -> LessonRecord:
    review = status.needs_review
    return LessonRecord(
        event_id=event_id,
        starts_at=LESSON_DAY + timedelta(hours=hours),
        minutes=45,
        status=status,
        match=ParsedMatch(
            target_id=None if review else target,
            score=0.0 if review else 1.0,
            confidence=Confidence.LOW if review else Confidence.HIGH,
            source_text="Casey Tutor",
            rule_id=f"lesson_{status.value}",
        ),
    )


def test_lessons_round_trip_and_reupsert_is_unchanged(any_repo: Repository) -> None:
    lessons = [
        _lesson("e1", 0, LessonStatus.STAFF, "c1"),
        _lesson("e2", 1, LessonStatus.OWNER, OWNER_TARGET),
    ]
    start, end = LESSON_DAY - timedelta(days=1), LESSON_DAY + timedelta(days=1)
    assert any_repo.replace_lessons(start, end, lessons).inserted == 2
    assert any_repo.replace_lessons(start, end, lessons).unchanged == 2
    assert list(any_repo.list_lessons()) == lessons
    assert [x.event_id for x in any_repo.list_lessons(LESSON_DAY + timedelta(minutes=30))] == ["e2"]


def test_lessons_missing_from_the_window_are_removed(any_repo: Repository) -> None:
    start, end = LESSON_DAY - timedelta(days=1), LESSON_DAY + timedelta(days=1)
    older = _lesson("old", -48, LessonStatus.STAFF, "c1")  # before the window: kept
    any_repo.replace_lessons(start - timedelta(days=5), end, [older])
    any_repo.replace_lessons(start, end, [_lesson("e1", 0, LessonStatus.STAFF, "c1")])
    any_repo.replace_lessons(start, end, [])
    assert [x.event_id for x in any_repo.list_lessons()] == ["old"]


def test_lesson_under_review_counts_only_once_answered(any_repo: Repository) -> None:
    lesson = _lesson("e9", 0, LessonStatus.STAFF_UNKNOWN, None)
    any_repo.replace_lessons(LESSON_DAY, LESSON_DAY + timedelta(days=1), [lesson])
    ref = review_ref_lesson(lesson)
    review_id = f"{ref.source.value}:{ref.source_id}"
    any_repo.add_review_items([ReviewItem(review_id=review_id, source=ref, match=lesson.match)])
    assert list(any_repo.list_lessons()) == []  # pending
    assert len(any_repo.list_lessons(accepted_only=False)) == 1
    assert isinstance(any_repo, ReviewDecisions)
    any_repo.decide(review_id, ReviewDecision.REASSIGNED, "c1")
    (answered,) = any_repo.list_lessons()
    assert answered.status is LessonStatus.STAFF
    assert answered.match.target_id == "c1"
    assert answered.counts_toward_pay


def test_payments_synced_at_is_stored_apart_from_last_sync(sqlite: SqliteRepository) -> None:
    assert sqlite.get_payments_synced_at() is None
    when = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    sqlite.set_last_sync_at(when)
    assert sqlite.get_payments_synced_at() is None
    sqlite.set_payments_synced_at(when)
    assert sqlite.get_payments_synced_at() == when
    with pytest.raises(ValueError, match="timezone"):
        sqlite.set_payments_synced_at(datetime(2026, 12, 9))


def test_attendance_is_replaced_whole_and_lessons_keep_students(sqlite: SqliteRepository) -> None:
    a = Attendance(
        event_id="evt_1",
        student_id="TB-S-0001",
        event_on=NOV3,
        event_at=datetime(2026, 11, 3, 18, 0, tzinfo=UTC),
        attendance="Absent, notice given",
    )
    b = a.model_copy(update={"event_id": "evt_2", "event_at": None, "attendance": "Present"})
    assert sqlite.replace_attendance([a, b]).inserted == 2
    assert sqlite.list_attendance() == [a, b]
    sqlite.replace_attendance([b])  # a was removed from the Table
    assert sqlite.list_attendance() == [b]
    lesson = LessonRecord(
        event_id="cal-1",
        starts_at=datetime(2026, 11, 3, 18, 0, tzinfo=UTC),
        minutes=60,
        status=LessonStatus.ABSENT,
        students=("Alex Example",),
        match=_match("st-1"),
    )
    sqlite.replace_lessons(
        datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC), [lesson]
    )
    assert sqlite.list_lessons() == [lesson]


def test_family_findings_and_invoice_period_start_round_trip(sqlite: SqliteRepository) -> None:
    from invoice_tracking.domain.enums import FamilyPaymentStatus
    from invoice_tracking.domain.models import FamilyPaymentFinding

    invoice = INVOICES[0].model_copy(update={"period_start": date(2026, 10, 1)})
    sqlite.upsert_invoices([invoice])
    assert sqlite.list_invoices()[0].period_start == date(2026, 10, 1)
    finding = FamilyPaymentFinding(
        family_id="fam-a",
        billing_month=date(2026, 10, 1),
        invoices=2,
        invoiced_cents=30000,
        paid_cents=20000,
        credit_cents=0,
        status=FamilyPaymentStatus.PARTLY_PAID,
        paid_dates=(NOV2, NOV3),
    )
    sqlite.replace_findings([], [], [], [finding])
    assert sqlite.list_family_payment_findings() == [finding]
    sqlite.replace_findings([], [])  # a new reconcile replaces them
    assert sqlite.list_family_payment_findings() == []


def test_cash_payments_mark_replace_and_undo(sqlite: SqliteRepository) -> None:
    from invoice_tracking.domain.enums import ReviewDecision
    from invoice_tracking.domain.models import CashPayment, ReviewItem
    from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment

    oct1 = date(2026, 10, 1)
    ref = review_ref_cash_payment("fam-a", oct1)
    review_id = f"{ref.source.value}:{ref.source_id}"
    sqlite.add_review_items(
        [
            ReviewItem(
                review_id=review_id,
                source=ref,
                match=_match("fam-a", Confidence.LOW).model_copy(update={"rule_id": CASH_PAYMENT}),
            )
        ]
    )
    paid = CashPayment(household_id="fam-a", billing_month=oct1, marked_on=date(2026, 11, 2))
    sqlite.mark_cash_payment(paid)
    fixed = paid.model_copy(update={"marked_on": date(2026, 11, 3)})
    sqlite.mark_cash_payment(fixed)  # a second mark replaces the first
    sqlite.decide(review_id, ReviewDecision.ACCEPTED, "fam-a", remember=False)
    assert sqlite.list_cash_payments() == [fixed]

    sqlite.unmark_cash_payment("fam-a", oct1)
    assert sqlite.list_cash_payments() == []
    (item,) = sqlite.list_review_items(None)
    assert (item.decision, item.decided_target_id) == (ReviewDecision.PENDING, None)
    assert [i.review_id for i in sqlite.list_review_items()] == [review_id]  # back in the queue
