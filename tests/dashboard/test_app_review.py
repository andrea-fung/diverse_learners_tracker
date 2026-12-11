"""Click through the review flows on the real dashboard page (Streamlit's test runner),
against a throwaway database. Fictional data only."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from streamlit.proto.SelectWidgetFilterMode_pb2 import FILTER_MODE_CONTAINS
from streamlit.testing.v1 import AppTest

from invoice_tracking.domain.enums import Confidence, LessonStatus, ReviewDecision, Source
from invoice_tracking.domain.models import (
    NOT_A_FAMILY_TARGET,
    FamilyPayment,
    InvoiceSentEvent,
    LessonRecord,
    ParsedMatch,
    RawEmail,
    ReviewItem,
    SourceRef,
    Staff,
    StaffPayment,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.ports.repository import (
    review_ref_family_payment,
    review_ref_invoice_email,
    review_ref_lesson,
    review_ref_parent_name,
    review_ref_staff_payment,
    review_ref_student_invoice,
)
from invoice_tracking.settings import get_settings
from invoice_tracking.storage.db import init_db, make_engine
from invoice_tracking.storage.sqlite_repository import SqliteRepository
from tests.fakes.fixtures import REPO_ROOT

APP = str(REPO_ROOT / "src" / "invoice_tracking" / "dashboard" / "app.py")
ADDRESS = "new.parent@example.test"


def _student(sid: str, name: str, family: str, parent: str, email: str) -> Student:
    return Student(
        student_id=sid,
        display_name=name,
        family_id=family,
        family_name=parent,
        family_email=email,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config_dir: Path) -> SqliteRepository:
    db = tmp_path / "dash.db"
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(db))
    monkeypatch.setenv("INVOICE_TRACKING_CONFIG_DIR", str(config_dir))
    get_settings.cache_clear()
    engine = make_engine(db)
    init_db(engine)
    r = SqliteRepository(engine)
    r.upsert_students(
        [
            _student("s1", "Alex Example", "fam-a", "Pat Example", "pat@example.test"),
            _student("s2", "Jordan Sample", "fam-b", "Sam Sample", "sam@example.test"),
        ]
    )
    match = ParsedMatch(
        target_id=None,
        score=0.0,
        confidence=Confidence.LOW,
        source_text=ADDRESS,
        rule_id="recipient_not_on_file",
    )
    summary = InvoiceSentEvent(
        email_message_id="m1",
        sent_on=date(2026, 11, 2),
        invoice_attachments=1,
        unnamed_invoice_count=0,
        match=match,
    )
    named = StudentInvoiceSent(
        email_message_id="m1",
        attachment_name="Invoice to Alex_October 2026.pdf",
        sent_on=date(2026, 11, 2),
        billing_month=date(2026, 10, 1),
        match=match.model_copy(
            update={
                "target_id": "s1",
                "confidence": Confidence.MEDIUM,
                "score": 1.0,
                "source_text": "Invoice to Alex.pdf",
            }
        ),
    )
    r.upsert_invoice_sent_events([summary])
    r.upsert_student_invoices_sent([named])
    r.upsert_sent_emails(
        [
            RawEmail(
                message_id="m1",
                sent_at=datetime(2026, 11, 2, tzinfo=UTC),
                to=(ADDRESS,),
                subject="Invoice for October",
                attachment_names=("Invoice to Alex_October 2026.pdf",),
            )
        ]
    )
    r.add_review_items(
        [
            ReviewItem(
                review_id="email",
                source=review_ref_invoice_email(summary),
                match=match,
                issue_key=f"email:recipient_not_on_file:{ADDRESS}",
            ),
            ReviewItem(
                review_id="student", source=review_ref_student_invoice(named), match=named.match
            ),
        ]
    )
    return r


def _decisions(repo: SqliteRepository) -> dict[str, tuple[ReviewDecision, str | None]]:
    return {i.review_id: (i.decision, i.decided_target_id) for i in repo.list_review_items(None)}


def test_recipient_not_on_file_three_steps(repo: SqliteRepository) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert not at.tabs[0].selectbox  # no drop-down until "Yes"
    at.button(key="flow-email-yes").click().run()  # 1. it's an invoice
    assert not at.tabs[0].selectbox  # no student drop-down: straight to question 2
    at.button(key="flow-email-addr-yes").click().run()  # 2. the address is right
    at.selectbox(key="flow-email-parent").set_value("fam-a").run()  # 3. parent
    at.button(key="flow-email-confirm").click().run()
    assert not at.exception
    assert _decisions(repo) == {
        "email": (ReviewDecision.REASSIGNED, "fam-a"),
        "student": (ReviewDecision.ACCEPTED, None),
    }


def test_wrong_address_asks_for_the_right_one(repo: SqliteRepository) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-email-yes").click().run()
    at.button(key="flow-email-addr-no").click().run()
    at.text_input(key="flow-email-correct").input("not an address").run()
    at.button(key="flow-email-addr-next").click().run()
    assert any("correct email address" in e.value for e in at.error)
    at.text_input(key="flow-email-correct").input("pat.real@example.test").run()
    at.button(key="flow-email-addr-next").click().run()
    at.selectbox(key="flow-email-parent").set_value("fam-a").run()
    at.button(key="flow-email-confirm").click().run()
    assert _decisions(repo)["email"] == (ReviewDecision.REASSIGNED, "fam-a")


def test_not_an_invoice(repo: SqliteRepository) -> None:
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-email-no").click().run()
    assert {d for d, _ in _decisions(repo).values()} == {ReviewDecision.REJECTED}


def test_student_from_another_family_counts_for_the_recipient_family(
    repo: SqliteRepository,
) -> None:
    """Jordan's (fam-b) invoice sent to Pat (fam-a); answered "not a mistake"."""
    to_pat = ParsedMatch(
        target_id="fam-a",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="pat@example.test",
        rule_id="recipient_email",
    )
    summary = InvoiceSentEvent(
        email_message_id="m2",
        sent_on=date(2026, 11, 4),
        invoice_attachments=1,
        unnamed_invoice_count=0,
        match=to_pat,
    )
    jordan = StudentInvoiceSent(
        email_message_id="m2",
        attachment_name="Invoice to Jordan_October 2026.pdf",
        sent_on=date(2026, 11, 4),
        billing_month=date(2026, 10, 1),
        match=to_pat.model_copy(
            update={
                "target_id": "s2",
                "confidence": Confidence.MEDIUM,
                "rule_id": "student_in_other_family",
            }
        ),
    )
    repo.upsert_invoice_sent_events([summary])
    repo.upsert_student_invoices_sent([jordan])
    repo.add_review_items(
        [
            ReviewItem(
                review_id="other", source=review_ref_student_invoice(jordan), match=jordan.match
            )
        ]
    )
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-other-yes").click().run()
    at.button(key="flow-other-right").click().run()
    assert not at.exception
    credited = {(e.email_message_id, e.match.target_id) for e in repo.list_student_invoices_sent()}
    assert ("m2", "s1") in credited  # Pat's child (fam-a) credited for October
    assert ("m2", "s2") not in credited  # not Jordan


def _which_student_card(repo: SqliteRepository) -> None:
    """A "Which student?" card: "Jordon" in an email to Sam (fam-b), suggested Jordan."""
    to_sam = ParsedMatch(
        target_id="fam-b",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="sam@example.test",
        rule_id="recipient_email",
    )
    summary = InvoiceSentEvent(
        email_message_id="m3",
        sent_on=date(2026, 11, 5),
        invoice_attachments=1,
        unnamed_invoice_count=0,
        match=to_sam,
    )
    jordon = StudentInvoiceSent(
        email_message_id="m3",
        attachment_name="Invoice to Jordon_October 2026.pdf",
        sent_on=date(2026, 11, 5),
        billing_month=date(2026, 10, 1),
        match=to_sam.model_copy(
            update={
                "target_id": "s2",
                "score": 0.8,
                "confidence": Confidence.MEDIUM,
                "source_text": "Jordon",
                "rule_id": "student_name_fuzzy",
            }
        ),
    )
    repo.upsert_invoice_sent_events([summary])
    repo.upsert_student_invoices_sent([jordon])
    repo.add_review_items(
        [
            ReviewItem(
                review_id="which", source=review_ref_student_invoice(jordon), match=jordon.match
            )
        ]
    )


def test_which_student_asks_if_it_is_an_invoice_first(repo: SqliteRepository) -> None:
    _which_student_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not [b for b in at.selectbox if b.key == "flow-which-student"]  # not before "Yes"
    at.button(key="flow-which-yes").click().run()
    assert at.selectbox(key="flow-which-student").value == "s2"  # suggestion pre-selected
    at.button(key="flow-which-confirm").click().run()
    assert not at.exception
    assert _decisions(repo)["which"] == (ReviewDecision.REASSIGNED, "s2")


def test_which_student_not_an_invoice(repo: SqliteRepository) -> None:
    _which_student_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-which-no").click().run()
    assert not at.exception
    assert _decisions(repo)["which"] == (ReviewDecision.REJECTED, None)


def test_dashboard_upgrades_an_older_database(repo: SqliteRepository, tmp_path: Path) -> None:
    """A database from before the latest version (no address_notes table) still opens."""
    import sqlite3

    with sqlite3.connect(tmp_path / "dash.db") as conn:
        conn.execute("DROP TABLE address_notes")
        conn.execute("UPDATE schema_meta SET value = '3' WHERE key = 'schema_version'")
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception


def test_months_checklist(repo: SqliteRepository) -> None:
    from invoice_tracking.ports.repository import review_ref_invoice_months

    to_pat = ParsedMatch(
        target_id="fam-a",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="pat@example.test",
        rule_id="recipient_email",
    )
    event = InvoiceSentEvent(
        email_message_id="m7",
        sent_on=date(2026, 11, 8),
        invoice_attachments=2,
        unnamed_invoice_count=2,
        match=to_pat,
    )
    repo.upsert_invoice_sent_events([event])
    repo.add_review_items(
        [
            ReviewItem(
                review_id="months",
                source=review_ref_invoice_months(event),
                match=to_pat.model_copy(
                    update={"confidence": Confidence.MEDIUM, "rule_id": "months_from_send_date"}
                ),
            )
        ]
    )
    at = AppTest.from_file(APP, default_timeout=30).run()
    boxes = {b.label: b for b in at.checkbox if b.key and b.key.startswith("flow-months-")}
    assert list(boxes) == ["August 2026", "September 2026", "October 2026", "November 2026"]
    assert [label for label, b in boxes.items() if b.value] == ["October 2026"]  # the guess
    boxes["September 2026"].check().run()
    at.button(key="flow-months-confirm").click().run()
    assert not at.exception
    (stored,) = [e for e in repo.list_invoice_sent_events() if e.email_message_id == "m7"]
    assert stored.billing_months == (date(2026, 9, 1), date(2026, 10, 1))
    assert _decisions(repo)["months"] == (ReviewDecision.ACCEPTED, None)


def test_every_drop_down_searches_by_contains(repo: SqliteRepository) -> None:
    """Typing finds options containing the text anywhere (e.g. a last name)."""
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-email-yes").click().run()
    at.button(key="flow-email-addr-yes").click().run()
    boxes = at.selectbox
    assert boxes  # the parent drop-down
    for box in boxes:
        assert box.proto.filter_mode == FILTER_MODE_CONTAINS
        assert box.proto.placeholder == "Type to search"


def _no_attachment_card(repo: SqliteRepository, months: tuple[date, ...]) -> None:
    to_pat = ParsedMatch(
        target_id="fam-a",
        score=1.0,
        confidence=Confidence.LOW,
        source_text="pat@example.test",
        rule_id="no_invoice_attachment",
    )
    event = InvoiceSentEvent(
        email_message_id="m9",
        sent_on=date(2026, 11, 3),
        invoice_attachments=0,
        unnamed_invoice_count=0,
        billing_months=months,
        match=to_pat,
    )
    repo.upsert_invoice_sent_events([event])
    repo.add_review_items(
        [ReviewItem(review_id="none", source=review_ref_invoice_email(event), match=to_pat)]
    )


def _m9(repo: SqliteRepository) -> InvoiceSentEvent:
    return next(
        e for e in repo.list_invoice_sent_events(accepted_only=False) if e.email_message_id == "m9"
    )


def test_no_invoice_attached_nothing_missing_with_months_in_the_subject(
    repo: SqliteRepository,
) -> None:
    _no_attachment_card(repo, (date(2026, 10, 1),))
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-none-yes").click().run()
    at.button(key="flow-none-sent").click().run()
    assert not at.exception
    assert _m9(repo).invoice_attachments == 1  # Pat's one active student x October
    assert _decisions(repo)["none"] == (ReviewDecision.ACCEPTED, None)


def test_no_invoice_attached_nothing_missing_ticks_the_months(repo: SqliteRepository) -> None:
    _no_attachment_card(repo, ())
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-none-yes").click().run()
    at.button(key="flow-none-sent").click().run()
    boxes = {b.label: b for b in at.checkbox if b.key and b.key.startswith("flow-none-")}
    boxes["September 2026"].check().run()  # October is the pre-ticked guess
    at.button(key="flow-none-confirm").click().run()
    assert not at.exception
    stored = _m9(repo)
    assert stored.billing_months == (date(2026, 9, 1), date(2026, 10, 1))
    assert stored.invoice_attachments == 2


def test_no_invoice_attached_attachment_missing(repo: SqliteRepository) -> None:
    _no_attachment_card(repo, (date(2026, 10, 1),))
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-none-yes").click().run()
    at.button(key="flow-none-missing").click().run()
    assert _m9(repo).invoice_attachments == 0  # stays short
    assert _decisions(repo)["none"] == (ReviewDecision.ACCEPTED, None)


def test_no_suggestion_line_when_there_is_nothing_to_suggest(repo: SqliteRepository) -> None:
    _no_attachment_card(repo, ())
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not any("No suggestion" in m.value for m in at.markdown)


def test_tables_autofit_their_contents_plus_two_inches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every table goes through _table: content width, and each column sized to its
    longest value (or header) plus about two inches."""
    import streamlit as st

    from invoice_tracking.dashboard import app

    calls: list[dict[str, Any]] = []
    containers: list[dict[str, Any]] = []
    monkeypatch.setattr(st, "dataframe", lambda data, **kwargs: calls.append(kwargs))

    class _Box:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *args: object) -> None:
            return None

    def container(**kwargs: Any) -> _Box:
        containers.append(kwargs)
        return _Box()

    monkeypatch.setattr(st, "container", container)
    rows = [{"students_due": "Alex Example", "status": "Overdue"}]
    monkeypatch.setattr(app, "_rows", lambda items: rows)
    app._table(["anything"])
    (kwargs,) = calls
    assert kwargs["width"] == "content"
    assert containers == [{"horizontal_alignment": "center"}]  # centred
    widths = {name: column["width"] for name, column in kwargs["column_config"].items()}
    two_inches = app.EXTRA_COLUMN_WIDTH_PX
    assert two_inches == 192
    assert widths["students_due"] == len("Alex Example") * 8 + 24 + two_inches
    assert widths["status"] == len("Overdue") * 8 + 24 + two_inches  # header is shorter
    source = Path(APP).read_text(encoding="utf-8")
    assert source.count("st.dataframe(") == 1  # only inside _table


def test_incomplete_email_is_listed_until_marked_resolved(repo: SqliteRepository) -> None:
    from invoice_tracking.domain.models import InvoiceEmailCheck

    repo.replace_findings(
        [],
        [],
        [
            InvoiceEmailCheck(
                email_message_id="short-1",
                family_id="fam-a",
                sent_on=date(2026, 11, 3),
                billing_months=(date(2026, 10, 1),),
                expected=2,
                found=1,
                missing=(("s1", date(2026, 10, 1)),),
            )
        ],
    )
    at = AppTest.from_file(APP, default_timeout=30).run()
    review = at.tabs[0]
    texts = " ".join(m.value for m in review.markdown)
    assert "Incomplete emails" in texts
    assert "1 of 2 invoices" in texts
    assert "Alex Example (October)" in texts
    at.button(key="resolved-0").click().run()
    assert not at.exception
    assert repo.list_resolved_email_checks() == {"short-1"}
    again = AppTest.from_file(APP, default_timeout=30).run()  # a fresh page load
    assert "Incomplete emails" not in " ".join(m.value for m in again.tabs[0].markdown)


def test_a_decision_recalculates_the_invoices_at_once(repo: SqliteRepository) -> None:
    assert repo.list_invoice_findings() == []  # nothing reconciled yet
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-email-no").click().run()  # any decision
    assert not at.exception
    assert repo.list_invoice_findings()  # reconcile ran and saved findings
    assert not at.warning


def test_decision_is_kept_when_recalculating_fails(
    repo: SqliteRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from invoice_tracking.services.reconciliation import ReconciliationService

    def broken(self: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(ReconciliationService, "run", broken)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key="flow-email-no").click().run()
    assert not at.exception
    assert _decisions(repo)["email"][0] is ReviewDecision.REJECTED  # saved anyway
    assert any("couldn't be updated" in w.value for w in at.warning)


# ---- "Which staff member taught this?" (docs/PAYMENTS.md section 5.3) ----------------


def _lesson_card(repo: SqliteRepository) -> str:
    """A lesson naming a teacher not on file, with its review item; returns its ID."""
    repo.upsert_staff(
        [
            Staff(staff_id="c1", name="Casey Tutor"),
            Staff(staff_id="m1", name="Morgan Teacher"),
        ]
    )
    lesson = LessonRecord(
        event_id="evt-1",
        starts_at=datetime(2026, 11, 3, 21, 0, tzinfo=UTC),
        minutes=45,
        status=LessonStatus.STAFF_UNKNOWN,
        match=ParsedMatch(
            target_id=None,
            score=0.0,
            confidence=Confidence.LOW,
            source_text="Alex Example (Lesson with Robin New)",
            rule_id="lesson_staff_unknown",
        ),
    )
    start = datetime(2026, 11, 1, tzinfo=UTC)
    repo.replace_lessons(start, datetime(2026, 12, 1, tzinfo=UTC), [lesson])
    ref = review_ref_lesson(lesson)
    review_id = f"{ref.source.value}:{ref.source_id}"
    repo.add_review_items([ReviewItem(review_id=review_id, source=ref, match=lesson.match)])
    return review_id


def test_which_teacher_card_shows_the_lesson_and_saves_the_choice(repo: SqliteRepository) -> None:
    review_id = _lesson_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "Alex Example (Lesson with Robin New)" in card
    assert "45 min" in card
    box = at.selectbox(key=f"flow-{review_id}-staff")
    assert list(box.options) == ["Casey Tutor", "Morgan Teacher", "The owner (not paid here)"]
    box.set_value("m1").run()
    at.button(key=f"flow-{review_id}-confirm").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REASSIGNED, "m1")
    (lesson,) = repo.list_lessons()
    assert lesson.counts_toward_pay


def test_which_teacher_owner_or_not_a_lesson(repo: SqliteRepository) -> None:
    review_id = _lesson_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key=f"flow-{review_id}-not-lesson").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REJECTED, None)
    assert list(repo.list_lessons()) == []


# ---- "Staff payment" (docs/PAYMENTS.md section 5.1) ------------------------------------


def _staff_payment_card(repo: SqliteRepository) -> str:
    repo.upsert_staff([Staff(staff_id="c1", name="Casey Tutor")])
    payment = StaffPayment(
        email_message_id="b1",
        paid_on=date(2026, 11, 15),
        amount_cents=5000,
        match=ParsedMatch(
            target_id=None,
            score=0.0,
            confidence=Confidence.LOW,
            source_text="Interac e-Transfer: Your $50.00 transfer to ROBIN NEW has been "
            "successfully deposited.",
            rule_id="staff_payee_not_found",
        ),
    )
    repo.upsert_staff_payments([payment])
    ref = review_ref_staff_payment(payment)
    review_id = f"{ref.source.value}:{ref.source_id}"
    repo.add_review_items(
        [
            ReviewItem(
                review_id=review_id,
                source=ref,
                match=payment.match,
                issue_key="staff_payee:robin new",
            )
        ]
    )
    return review_id


def test_staff_payment_card_saves_who_was_paid(repo: SqliteRepository) -> None:
    review_id = _staff_payment_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "transfer to ROBIN NEW" in card
    assert "Sun 15 Nov 2026" in card
    at.selectbox(key=f"flow-{review_id}-staff").set_value("c1").run()
    at.button(key=f"flow-{review_id}-confirm").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REASSIGNED, "c1")
    assert [p.match.target_id for p in repo.list_staff_payments()] == ["c1"]


def test_not_a_staff_payment(repo: SqliteRepository) -> None:
    review_id = _staff_payment_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key=f"flow-{review_id}-not-staff").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REJECTED, None)
    assert repo.list_staff_payments() == []


# ---- "Payer not on file" / "Payer matches several families" (PAYMENTS.md 6.2) ----------


def _payer_card(repo: SqliteRepository, candidates: tuple[str, ...] = ()) -> str:
    payment = FamilyPayment(
        email_message_id="f1",
        paid_on=date(2026, 11, 15),
        amount_cents=123450,
        payer_name="Lee Newpayer",
        candidates=candidates,
        match=ParsedMatch(
            target_id=None,
            score=0.0,
            confidence=Confidence.MEDIUM if candidates else Confidence.LOW,
            source_text="Interac e-Transfer: You've received $1,234.50 from LEE NEWPAYER and "
            "it has been automatically deposited.",
            rule_id="payer_several_families" if candidates else "payer_not_on_file",
        ),
    )
    repo.upsert_family_payments([payment])
    ref = review_ref_family_payment(payment)
    review_id = f"{ref.source.value}:{ref.source_id}"
    repo.add_review_items(
        [
            ReviewItem(
                review_id=review_id,
                source=ref,
                match=payment.match,
                issue_key="family_payer:lee newpayer",
            )
        ]
    )
    return review_id


def test_payer_card_saves_the_family(repo: SqliteRepository) -> None:
    review_id = _payer_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "Payer not on file" in card
    assert "Is Lee Newpayer paying for a student" in card
    assert "$1,234.50" in card
    assert "Sun 15 Nov 2026" in card
    family = at.selectbox(key=f"flow-{review_id}-family")
    assert len(family.options) == 2  # every family
    family.set_value("fam-b").run()
    at.button(key=f"flow-{review_id}-confirm").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REASSIGNED, "fam-b")
    assert [p.match.target_id for p in repo.list_family_payments()] == ["fam-b"]


def test_several_families_lists_only_the_matches(repo: SqliteRepository) -> None:
    review_id = _payer_card(repo, candidates=("fam-a",))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert "Payer matches several families" in " ".join(m.value for m in at.markdown)
    assert len(at.selectbox(key=f"flow-{review_id}-family").options) == 1


def test_not_a_family_payment(repo: SqliteRepository) -> None:
    review_id = _payer_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key=f"flow-{review_id}-not-family").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REASSIGNED, NOT_A_FAMILY_TARGET)
    assert repo.list_family_payments() == []


# ---- "Parent name missing" ----------------------------------------------------------------


def _parent_name_card(repo: SqliteRepository) -> str:
    repo.upsert_students([_student("s3", "Lou Newkid", "fam-c", "", "lou@example.test")])
    ref = review_ref_parent_name("fam-c")
    review_id = f"{ref.source.value}:{ref.source_id}"
    match = ParsedMatch(
        target_id="fam-c",
        score=0.0,
        confidence=Confidence.LOW,
        source_text="Lou Newkid",
        rule_id="parent_name_missing",
    )
    repo.add_review_items([ReviewItem(review_id=review_id, source=ref, match=match)])
    return review_id


def test_parent_name_missing_card(repo: SqliteRepository) -> None:
    review_id = _parent_name_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "Parent name missing" in card
    assert "Lou Newkid" in card
    assert "Who is the parent?" in card
    at.button(key=f"flow-{review_id}-dismiss").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REJECTED, None)


def test_parent_name_typed_on_the_card_is_used(repo: SqliteRepository) -> None:
    review_id = _parent_name_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.text_input(key=f"flow-{review_id}-name").set_value("  Pat   Newkid ").run()
    at.button(key=f"flow-{review_id}-save").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.ACCEPTED, "fam-c")
    assert repo.list_parent_names() == {"fam-c": "Pat Newkid"}
    (student,) = [s for s in repo.list_students() if s.student_id == "s3"]
    assert student.parent_contact_name == "Pat Newkid"


def test_parent_name_card_needs_a_name(repo: SqliteRepository) -> None:
    review_id = _parent_name_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key=f"flow-{review_id}-save").click().run()
    assert any("Type the parent's name" in e.value for e in at.error)
    assert _decisions(repo)[review_id][0] is ReviewDecision.PENDING
    assert repo.list_parent_names() == {}


def test_months_taken_from_the_email_card(repo: SqliteRepository) -> None:
    """Rule 3b: the months the tracker used are pre-ticked; untick or tick, Confirm."""
    from invoice_tracking.ports.repository import review_ref_invoice_months

    to_pat = ParsedMatch(
        target_id="fam-a",
        score=1.0,
        confidence=Confidence.HIGH,
        source_text="pat@example.test",
        rule_id="recipient_email",
    )
    event = InvoiceSentEvent(
        email_message_id="m8",
        sent_on=date(2026, 11, 8),
        invoice_attachments=2,
        unnamed_invoice_count=2,
        billing_months=(date(2026, 9, 1), date(2026, 10, 1)),
        match=to_pat,
    )
    repo.upsert_invoice_sent_events([event])
    repo.add_review_items(
        [
            ReviewItem(
                review_id="emailmonths",
                source=review_ref_invoice_months(event),
                match=to_pat.model_copy(
                    update={"confidence": Confidence.MEDIUM, "rule_id": "months_from_email"}
                ),
            )
        ]
    )
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert "Months taken from the email" in " ".join(m.value for m in at.markdown)
    boxes = {b.label: b for b in at.checkbox if b.key and b.key.startswith("flow-emailmonths-")}
    assert [label for label, b in boxes.items() if b.value] == ["September 2026", "October 2026"]
    boxes["September 2026"].uncheck().run()
    at.button(key="flow-emailmonths-confirm").click().run()
    assert not at.exception
    (stored,) = [e for e in repo.list_invoice_sent_events() if e.email_message_id == "m8"]
    assert stored.billing_months == (date(2026, 10, 1),)
    assert _decisions(repo)["emailmonths"] == (ReviewDecision.ACCEPTED, None)


def test_email_typo_card_not_a_typo(repo: SqliteRepository) -> None:
    from invoice_tracking.ports.repository import review_ref_email_typo

    a, b = "pat@example.test", "pta@example.test"
    ref = review_ref_email_typo(a, b)
    review_id = f"{ref.source.value}:{ref.source_id}"
    match = ParsedMatch(
        target_id=None,
        score=0.0,
        confidence=Confidence.LOW,
        source_text=f"{a}, {b}",
        rule_id="email_typo",
    )
    repo.add_review_items([ReviewItem(review_id=review_id, source=ref, match=match)])
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "Family email may be mistyped" in card
    assert "pta@example.test" in card
    assert "Pat Example" in card  # the family using the first address
    at.button(key=f"flow-{review_id}-dismiss").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REJECTED, None)


def _former_cash_card(repo: SqliteRepository) -> str:
    """A "Cash/cheque payment" item for fam-b, which isn't on the cash/cheque list (the
    test config has no payment_method.yaml): it was taken off after the item was made."""
    from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment

    ref = review_ref_cash_payment("fam-b", date(2026, 9, 1))
    review_id = f"{ref.source.value}:{ref.source_id}"
    match = ParsedMatch(
        target_id="fam-b",
        score=0.0,
        confidence=Confidence.LOW,
        source_text="Jordan Sample",
        rule_id=CASH_PAYMENT,
    )
    repo.add_review_items([ReviewItem(review_id=review_id, source=ref, match=match)])
    return review_id


def test_former_cash_family_card_not_paid_by_cash(repo: SqliteRepository) -> None:
    review_id = _former_cash_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    card = " ".join(m.value for m in at.markdown)
    assert "Former cash/cheque family" in card
    assert "Sam Sample" in card
    assert "September 2026" in card
    at.button(key=f"flow-{review_id}-dismiss").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.REJECTED, None)
    assert repo.list_cash_payments() == []


def test_former_cash_family_card_paid(repo: SqliteRepository) -> None:
    review_id = _former_cash_card(repo)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.button(key=f"flow-{review_id}-paid").click().run()
    assert not at.exception
    assert _decisions(repo)[review_id] == (ReviewDecision.ACCEPTED, "fam-b")
    assert [(p.household_id, p.billing_month) for p in repo.list_cash_payments()] == [
        ("fam-b", date(2026, 9, 1))
    ]
