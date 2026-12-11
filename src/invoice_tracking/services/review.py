"""Review decisions that take more than one click (decided Dec 2026).

"Recipient not on file" (an invoice email to an address that isn't a family email in
the students Table) is settled in three steps on the dashboard:

1. **Is it an invoice for a student?** No -> the item (and the student suggestions
   from the same emails) is rejected: the email doesn't count.
2. **Is the address right?** Yes -> it is remembered for this address, so future
   emails to it count for the family automatically. No -> the manager types the
   correct address; the email still counts (decided Dec 2026), but the wrong address
   is **not** remembered.
3. **Which parent?** The household the email counts for. Student suggestions from the
   same emails that belong to that household are accepted too.

Students named in those emails' attachments keep their suggested match (there is no
student drop-down: "yes" goes straight to step 2) and are settled with the email.

"Student from another family" (the attachment names a student of a different household
than the one the email went to):

1. **Is it an invoice for a student?** No -> rejected.
2. **Was the wrong student's invoice attached?** Yes -> that attachment doesn't count as
   an invoice sent. No -> the invoices for the **recipient family** for that month count
   as sent (each of its students is credited for the month the attachment names).
   Not remembered: the same name may turn up in another family's email later.

"Sent to several families" (To has family emails of two or more households):

1. **Is it an invoice for a student?** No -> rejected, as above.
2. **Was it meant for >1 family?** Yes -> it counts for **every** family in To
   (decided Dec 2026), remembered for that set of addresses. No -> the manager picks
   the right address from the email's recipients; it counts for that family only, and
   isn't remembered (the extra recipients were a mistake).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from invoice_tracking.domain.enums import ReviewDecision
from invoice_tracking.domain.households import normalize_email
from invoice_tracking.domain.models import NOT_A_FAMILY_TARGET, CashPayment
from invoice_tracking.ports import ReviewDecisions
from invoice_tracking.ports.repository import MULTI_TARGET_SEP


@dataclass(frozen=True, slots=True)
class LinkedStudent:
    """A "which student?" item from the same email: its review ID, the household of the
    student it suggests (None if unknown), and the student the manager confirmed from
    the drop-down (None = keep the suggestion)."""

    review_id: str
    household_id: str | None
    chosen_student_id: str | None = None


def _settle_student(repo: ReviewDecisions, linked: LinkedStudent, remember: bool) -> None:
    if linked.chosen_student_id:
        repo.decide(
            linked.review_id, ReviewDecision.REASSIGNED, linked.chosen_student_id, remember=remember
        )
    else:
        repo.decide(linked.review_id, ReviewDecision.ACCEPTED, remember=remember)


def reject_not_invoice(
    repo: ReviewDecisions, *, review_id: str, linked_students: Sequence[LinkedStudent] = ()
) -> None:
    """Step 1 answered "no, it's not an invoice": the email doesn't count, and its
    student suggestions are rejected too."""
    repo.decide(review_id, ReviewDecision.REJECTED)
    for linked in linked_students:
        repo.decide(linked.review_id, ReviewDecision.REJECTED)


def resolve_unknown_recipient(
    repo: ReviewDecisions,
    *,
    review_id: str,
    linked_students: Sequence[LinkedStudent] = (),
    is_invoice: bool,
    address_correct: bool = True,
    correct_address: str | None = None,
    household_id: str | None = None,
) -> None:
    """Apply the three answers. Raises ``ValueError`` (before writing anything) if an
    answer is missing or the corrected address doesn't look like an email.

    ``review_id`` is the card's item; the decision also covers every pending item with
    the same issue (the same address).
    """
    if not is_invoice:
        reject_not_invoice(repo, review_id=review_id, linked_students=linked_students)
        return
    if not household_id:
        raise ValueError("choose the parent the email was for")
    if not address_correct and normalize_email(correct_address) is None:
        raise ValueError("enter the correct email address, e.g. name@example.com")
    repo.decide(review_id, ReviewDecision.REASSIGNED, household_id, remember=address_correct)
    for linked in linked_students:
        if linked.chosen_student_id or linked.household_id == household_id:
            _settle_student(repo, linked, address_correct)


def resolve_several_families(
    repo: ReviewDecisions,
    *,
    review_id: str,
    households: Sequence[str],
    linked_students: Sequence[LinkedStudent] = (),
    is_invoice: bool,
    intended_for_all: bool = True,
    chosen_household: str | None = None,
) -> None:
    """Apply the answers. ``households`` are the families in To (two or more);
    ``chosen_household`` is the family of the address picked when the answer is "no".
    Raises ``ValueError`` (before writing anything) if an answer is missing."""
    if not is_invoice:
        reject_not_invoice(repo, review_id=review_id, linked_students=linked_students)
        return
    if intended_for_all:
        targets = sorted(set(households))
        if len(targets) < 2:
            raise ValueError("this email's families couldn't be read; pick one instead")
        repo.decide(review_id, ReviewDecision.REASSIGNED, MULTI_TARGET_SEP.join(targets))
    else:
        if not chosen_household:
            raise ValueError("choose the address the email was meant for")
        targets = [chosen_household]
        repo.decide(review_id, ReviewDecision.REASSIGNED, chosen_household, remember=False)
    for linked in linked_students:
        if linked.chosen_student_id or linked.household_id in targets:
            _settle_student(repo, linked, intended_for_all)


def resolve_which_student(repo: ReviewDecisions, *, review_id: str, student_id: str | None) -> None:
    """ "Which student?" / "Student from another family": the manager confirms the
    student from a drop-down (pre-selected with the suggestion). ``None`` = not an
    invoice for any student -> rejected. The answer is remembered for the same name in
    future attachments (e.g. "Jordon" -> Jordan)."""
    if student_id is None:
        repo.decide(review_id, ReviewDecision.REJECTED)
    else:
        repo.decide(review_id, ReviewDecision.REASSIGNED, student_id)


def resolve_other_family_student(
    repo: ReviewDecisions,
    *,
    review_id: str,
    is_invoice: bool,
    wrong_student_attached: bool = False,
    recipient_students: Sequence[str] = (),
) -> None:
    """ "Student from another family". ``recipient_students`` are the students of the
    family the email went to. Raises ``ValueError`` (before writing) if there are none."""
    if not is_invoice or wrong_student_attached:
        repo.decide(review_id, ReviewDecision.REJECTED)
        return
    students = sorted(set(recipient_students))
    if not students:
        raise ValueError("the family this email went to has no students to credit")
    repo.decide(
        review_id, ReviewDecision.REASSIGNED, MULTI_TARGET_SEP.join(students), remember=False
    )


class MonthCorrections(ReviewDecisions, Protocol):
    def correct_invoice_months(self, email_message_id: str, months: Sequence[date]) -> None: ...


def resolve_guessed_months(
    repo: MonthCorrections, *, review_id: str, email_message_id: str, months: Sequence[date]
) -> None:
    """ "Months guessed from send date" / "Months taken from the email": the manager
    ticks the months the email's invoices cover. They become the email's months
    (reconcile spreads its invoices over them, oldest first) and the item is closed as
    accepted. Raises ``ValueError``
    (before writing) if no month is ticked."""
    repo.correct_invoice_months(email_message_id, months)
    repo.decide(review_id, ReviewDecision.ACCEPTED)


class InvoiceCounts(MonthCorrections, Protocol):
    def count_invoices_as_sent(self, email_message_id: str, invoices: int) -> None: ...


def resolve_no_attachment(
    repo: InvoiceCounts,
    *,
    review_id: str,
    email_message_id: str,
    is_invoice: bool,
    attachment_missing: bool = True,
    students: int = 0,
    known_months: Sequence[date] = (),
    ticked_months: Sequence[date] = (),
) -> None:
    """ "No invoice attached" (an invoice-like email to a known family, nothing attached).

    1. Is it an invoice for a student? No -> rejected: it doesn't count.
    2. Is an attachment missing? Yes -> it counts as an email with **no** invoices, so
       the family's due dates stay overdue (and reminded) and it shows as short.
       No (sent in the text or a link) -> it counts as one invoice per active student
       of the family for each month it covers (decided Dec 2026): the months in its
       subject, else the months ticked.
    Raises ``ValueError`` (before writing) if no month is known or ticked, or the
    family has no active students.
    """
    if not is_invoice:
        repo.decide(review_id, ReviewDecision.REJECTED)
        return
    if attachment_missing:
        repo.decide(review_id, ReviewDecision.ACCEPTED)
        return
    months = list(known_months) or list(ticked_months)
    if not months:
        raise ValueError("tick at least one month")
    if students < 1:
        raise ValueError("the family has no active students to count")
    if not known_months:
        repo.correct_invoice_months(email_message_id, months)
    repo.count_invoices_as_sent(email_message_id, students * len(set(months)))
    repo.decide(review_id, ReviewDecision.ACCEPTED)


def resolve_lesson_teacher(repo: ReviewDecisions, *, review_id: str, taught_by: str | None) -> None:
    """ "Which staff member taught this?" (docs/PAYMENTS.md section 5.3): ``taught_by`` is
    the staff ID, ``OWNER_TARGET`` for the owner, or None for "not a lesson" (rejected:
    it doesn't count). The answer is for this lesson only: lessons have no issue key, so
    nothing is remembered (fix ``staff.yaml`` for a name that keeps coming up)."""
    if taught_by is None:
        repo.decide(review_id, ReviewDecision.REJECTED)
    else:
        repo.decide(review_id, ReviewDecision.REASSIGNED, taught_by)


def resolve_staff_payment(repo: ReviewDecisions, *, review_id: str, staff_id: str | None) -> None:
    """ "Staff payment" (docs/PAYMENTS.md section 5.1): a bank confirmation whose payee
    isn't in ``staff.yaml``. ``staff_id`` is who was paid; None = not a staff payment
    (rejected: it doesn't count). The answer is remembered for the same payee name, so
    later confirmations to that name count for that person automatically."""
    if staff_id is None:
        repo.decide(review_id, ReviewDecision.REJECTED)
    else:
        repo.decide(review_id, ReviewDecision.REASSIGNED, staff_id)


def resolve_family_payer(
    repo: ReviewDecisions, *, review_id: str, household_id: str | None
) -> None:
    """ "Payer not on file" / "Payer matches several families" (docs/PAYMENTS.md 6.2):
    ``household_id`` is the family the payment is from; None = not a family payment.
    Both answers are remembered for the payer's name, so their later payments are
    matched (or ignored) without asking."""
    repo.decide(review_id, ReviewDecision.REASSIGNED, household_id or NOT_A_FAMILY_TARGET)


def add_parent_name(repo: ReviewDecisions, *, review_id: str, household_id: str, name: str) -> None:
    """ "Parent name missing" answered with a name: used as the family's parent (dashboard,
    reminders, matching e-transfers by name) until TutorBird has one. Raises
    ``ValueError`` if blank."""
    repo.set_parent_name(household_id, name)
    repo.decide(review_id, ReviewDecision.ACCEPTED, household_id)


def dismiss_parent_name(repo: ReviewDecisions, *, review_id: str) -> None:
    """ "Parent name missing" answered "No parent to add" (e.g. an adult student): the
    family keeps its students' names and isn't asked about again."""
    repo.decide(review_id, ReviewDecision.REJECTED)


def mark_cash_paid(
    repo: ReviewDecisions,
    *,
    review_id: str,
    household_id: str,
    billing_month: date,
    marked_on: date,
) -> None:
    """ "Cash/cheque payment" answered **Paid** (docs/PAYMENTS.md section 8): the
    family's invoices for ``billing_month`` are paid in full (marked ``marked_on``).
    Undo with ``undo_cash_paid``."""
    repo.mark_cash_payment(
        CashPayment(household_id=household_id, billing_month=billing_month, marked_on=marked_on)
    )
    repo.decide(review_id, ReviewDecision.ACCEPTED, household_id, remember=False)


def undo_cash_paid(repo: ReviewDecisions, *, household_id: str, billing_month: date) -> None:
    """A month marked **Paid** by mistake (no dashboard button; run by the developer): the mark is
    deleted and its "Cash/cheque payment" item is pending again, also for a family no
    longer on the cash/cheque list (reconcile keeps it open; it closes if the month has
    been paid by e-transfer meanwhile)."""
    repo.unmark_cash_payment(household_id, billing_month)


def dismiss_cash_payment(repo: ReviewDecisions, *, review_id: str) -> None:
    """ "Former cash/cheque family" answered **Not paid by cash/cheque**: the family,
    no longer on the cash/cheque list, will pay that month another way (e.g. by
    e-transfer, which the tracker sees). The card closes for good; the month shows as
    paid once the payment is found."""
    repo.decide(review_id, ReviewDecision.REJECTED)


def dismiss_email_typo(repo: ReviewDecisions, *, review_id: str) -> None:
    """ "Family email may be mistyped" answered **Not a typo**: the two addresses are
    really different, and that pair isn't asked about again. A real typo is fixed in
    TutorBird instead; the card then closes by itself on the next sync."""
    repo.decide(review_id, ReviewDecision.REJECTED)
