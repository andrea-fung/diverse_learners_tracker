"""Cash/cheque families: a "Cash/cheque payment" review item per sent, unpaid invoice
month, marked Paid (or undone) from the Review queue (docs/PAYMENTS.md sections 7, 8)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from invoice_tracking.domain.enums import Confidence, ReviewDecision, Source
from invoice_tracking.domain.models import (
    CashPayment,
    ParsedMatch,
    SourceRef,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.ports.repository import CASH_PAYMENT, review_ref_cash_payment
from invoice_tracking.services.reconciliation import ReconciliationService
from invoice_tracking.services.review import (
    dismiss_cash_payment,
    mark_cash_paid,
    undo_cash_paid,
)
from invoice_tracking.settings import ConfigError, Settings, load_cash_families, load_config
from tests.fakes import FakeClock, InMemoryRepository
from tests.services.test_family_pay import _invoice, _paid

AUG, SEP, OCT, NOV = date(2026, 8, 1), date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)

Reconcile = Callable[[InMemoryRepository], object]


@pytest.fixture
def reconcile(settings: Settings) -> Callable[..., object]:
    """Reconcile on 9 Dec 2026 with the repo's rules, minus the lessons rule (these
    tests have no calendar), and ``fam-cash`` paying by cash or cheque."""

    def run(repo: InMemoryRepository, cash: tuple[str, ...] = ("fam-cash",)) -> object:
        config = load_config(settings)
        rules = config.rules.model_copy(
            update={"invoices": config.rules.invoices.model_copy(update={"lessons_from": None})}
        )
        return ReconciliationService(
            repository=repo,
            rules=rules,
            schedules=config.invoice_schedules(),
            clock=FakeClock(datetime(2026, 12, 9, 12, 0, tzinfo=UTC)),
            cash_families=cash,
        ).run()

    return run


def _student(sid: str, family: str) -> Student:
    return Student(
        student_id=sid,
        display_name=f"Kid {sid}",
        family_id=family,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


def _sent(sid: str, month: date, on: date) -> StudentInvoiceSent:
    return StudentInvoiceSent(
        email_message_id=f"e-{sid}-{month:%m}",
        attachment_name=f"Invoice to {sid}_{month:%B %Y}.pdf",
        sent_on=on,
        billing_month=month,
        match=ParsedMatch(
            target_id=sid,
            score=1.0,
            confidence=Confidence.HIGH,
            source_text=f"Invoice to {sid}",
            rule_id="attachment_student",
        ),
    )


def _repo() -> InMemoryRepository:
    """``fam-cash`` (s1) and ``fam-etr`` (s2): August to October sent on the 1st of the
    next month; November (due 1 Dec) not sent yet."""
    repo = InMemoryRepository()
    repo.upsert_students([_student("s1", "fam-cash"), _student("s2", "fam-etr")])
    repo.upsert_student_invoices_sent(
        [
            _sent(sid, month, date(month.year, month.month + 1, 1))
            for sid in ("s1", "s2")
            for month in (AUG, SEP, OCT)
        ]
    )
    return repo


def _cards(repo: InMemoryRepository) -> dict[tuple[str, str], ParsedMatch]:
    return {
        tuple(item.source.source_id.split(":")[1:]): item.match  # type: ignore[misc]
        for item in repo.list_review_items()
        if item.source.source_id.startswith("cash_payment:")
    }


def test_one_card_per_sent_month_of_a_cash_family_from_the_first_month(
    reconcile: Callable[..., object],
) -> None:
    repo = _repo()
    reconcile(repo)
    cards = _cards(repo)
    # August is before dashboard.first_month; November isn't sent; fam-etr pays by
    # e-transfer.
    assert set(cards) == {("fam-cash", "2026-09"), ("fam-cash", "2026-10")}
    match = cards["fam-cash", "2026-09"]
    assert match.target_id == "fam-cash"
    assert match.source_text == "Kid s1"
    assert match.rule_id == CASH_PAYMENT


def test_running_reconcile_twice_gives_the_same_cards(reconcile: Callable[..., object]) -> None:
    repo = _repo()
    reconcile(repo)
    reconcile(repo)
    assert len(_cards(repo)) == 2


def test_paid_closes_the_card_and_undo_brings_it_back(reconcile: Callable[..., object]) -> None:
    repo = _repo()
    reconcile(repo)
    ref = review_ref_cash_payment("fam-cash", OCT)
    review_id = f"{ref.source.value}:{ref.source_id}"
    mark_cash_paid(
        repo,
        review_id=review_id,
        household_id="fam-cash",
        billing_month=OCT,
        marked_on=date(2026, 12, 8),
    )
    reconcile(repo)
    assert set(_cards(repo)) == {("fam-cash", "2026-09")}
    assert repo.list_cash_payments() == [
        CashPayment(
            household_id="fam-cash",
            billing_month=OCT,
            marked_on=date(2026, 12, 8),
        )
    ]
    assert repo.review_items[review_id].decision is ReviewDecision.ACCEPTED

    undo_cash_paid(repo, household_id="fam-cash", billing_month=OCT)
    reconcile(repo)
    assert set(_cards(repo)) == {("fam-cash", "2026-09"), ("fam-cash", "2026-10")}
    assert repo.list_cash_payments() == []


def test_unanswered_cards_stay_when_the_family_leaves_the_list(
    reconcile: Callable[..., object],
) -> None:
    """Those months were sent while the family paid by cash or cheque: closing the
    cards would leave a month paid in cash showing unpaid with no way to mark it. The
    family's later months get no card."""
    repo = _repo()
    reconcile(repo)
    reconcile(repo, ())
    assert set(_cards(repo)) == {("fam-cash", "2026-09"), ("fam-cash", "2026-10")}
    repo.upsert_student_invoices_sent([_sent("s1", NOV, date(2026, 12, 1))])
    reconcile(repo, ())
    assert set(_cards(repo)) == {("fam-cash", "2026-09"), ("fam-cash", "2026-10")}


def test_a_former_family_card_closes_when_paid_by_e_transfer(
    reconcile: Callable[..., object],
) -> None:
    repo = _repo()
    reconcile(repo)
    repo.upsert_invoices([_invoice("i-sep", SEP, 10000, family="fam-cash")])
    repo.upsert_family_payments([_paid("p-sep", date(2026, 12, 3), 10000, family="fam-cash")])
    reconcile(repo, ())
    assert set(_cards(repo)) == {("fam-cash", "2026-10")}


def test_not_paid_by_cash_closes_a_former_family_card_for_good(
    reconcile: Callable[..., object],
) -> None:
    repo = _repo()
    reconcile(repo)
    reconcile(repo, ())
    ref = review_ref_cash_payment("fam-cash", OCT)
    review_id = f"{ref.source.value}:{ref.source_id}"
    dismiss_cash_payment(repo, review_id=review_id)
    reconcile(repo, ())
    assert set(_cards(repo)) == {("fam-cash", "2026-09")}
    assert repo.review_items[review_id].decision is ReviewDecision.REJECTED
    assert repo.list_cash_payments() == []


def test_undo_brings_back_a_former_family_card(reconcile: Callable[..., object]) -> None:
    repo = _repo()
    reconcile(repo)
    ref = review_ref_cash_payment("fam-cash", OCT)
    review_id = f"{ref.source.value}:{ref.source_id}"
    mark_cash_paid(
        repo,
        review_id=review_id,
        household_id="fam-cash",
        billing_month=OCT,
        marked_on=date(2026, 12, 8),
    )
    reconcile(repo, ())
    undo_cash_paid(repo, household_id="fam-cash", billing_month=OCT)
    reconcile(repo, ())
    assert set(_cards(repo)) == {("fam-cash", "2026-09"), ("fam-cash", "2026-10")}


def test_cards_of_a_merged_household_id_move_to_the_new_id(
    reconcile: Callable[..., object],
) -> None:
    """A sibling with a smaller family ID joins (same family email): the household's ID
    changes, its old cards close and the new ID gets them; none are kept as "former"."""
    repo = _repo()
    reconcile(repo)
    joined = [
        _student("s1", "fam-cash").model_copy(update={"family_email": "p@example.com"}),
        _student("s0", "fam-a").model_copy(update={"family_email": "p@example.com"}),
    ]
    repo.upsert_students(joined)
    reconcile(repo)
    assert set(_cards(repo)) == {("fam-a", "2026-09"), ("fam-a", "2026-10")}


def test_a_month_paid_by_e_transfer_needs_no_card(reconcile: Callable[..., object]) -> None:
    repo = _repo()
    repo.upsert_invoices([_invoice("i-sep", SEP, 10000, family="fam-cash")])
    repo.upsert_family_payments([_paid("p-sep", date(2026, 10, 3), 10000, family="fam-cash")])
    reconcile(repo)
    assert set(_cards(repo)) == {("fam-cash", "2026-10")}


def test_load_cash_families(tmp_path: Path) -> None:
    path = tmp_path / "payment_method.yaml"
    assert load_cash_families(path) == ()  # no file: everyone pays by e-transfer
    path.write_text(
        "cash_or_cheque:\n"
        "  - family_id: fml_A\n    note: Smith\n"
        "  - family_id: ' fml_B '\n"
        "  - family_id: fml_A\n"
    )
    assert load_cash_families(path) == ("fml_A", "fml_B")
    path.write_text("cash_or_cheque: []\n")
    assert load_cash_families(path) == ()
    path.write_text("cash_or_cheque:\n  - note: no id\n")
    with pytest.raises(ConfigError):
        load_cash_families(path)


def test_example_file_loads() -> None:
    from tests.fakes.fixtures import REPO_ROOT

    assert load_cash_families(REPO_ROOT / "config" / "payment_method.example.yaml")
