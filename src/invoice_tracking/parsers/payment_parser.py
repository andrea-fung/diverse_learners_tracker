"""Received Interac e-transfer emails -> payments (docs/PAYMENTS.md sections 3 to 6).

- **Staff:** the bank's confirmation that a staff member's transfer was deposited
  (section 5.1): the staff member by the name in the subject.
- **Family:** an e-transfer a family sent (section 6.1). The family is found, in order:
  1. the Reply-To address is a family email on file (``PAYER_REPLY_TO``);
  2. the payer's name (From display name) contains a family's parent name or family
     account name, every word of it, in any order (``PAYER_NAME``);
  3. names matching several families -> review (``PAYER_SEVERAL_FAMILIES``, with the
     candidates); none -> review (``PAYER_NOT_ON_FILE``).
  A remembered review answer for the payer (step 0 in the doc) is applied by the store,
  through the review item's issue key (``payer_issue_key``).

Headers only: the subject gives the amount; the From display name tells the bank from a
family. Names and amounts are personal data: never log them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.lessons import person_key
from invoice_tracking.domain.models import (
    FamilyPayment,
    ParsedMatch,
    RawEmail,
    Staff,
    StaffPayment,
    Student,
)
from invoice_tracking.matching.rules import PaymentEmailRules

#: ``ParsedMatch.rule_id`` of a staff payment whose payee is (or isn't) in staff.yaml.
STAFF_PAYEE_FOUND = "staff_payee_found"
STAFF_PAYEE_NOT_FOUND = "staff_payee_not_found"
#: ``ParsedMatch.rule_id`` of a family payment: how its family was found, or why not.
PAYER_REPLY_TO = "payer_reply_to"
PAYER_NAME = "payer_name"
PAYER_SEVERAL_FAMILIES = "payer_several_families"
PAYER_NOT_ON_FILE = "payer_not_on_file"


class PaymentEmailKind(StrEnum):
    """What a received Interac email is (section 4)."""

    STAFF = "staff"
    FAMILY = "family"
    NEITHER = "neither"


@dataclass(frozen=True, slots=True)
class ParsedPaymentEmail:
    """One email, read: its kind, and the payment (staff or family). ``payee`` is the
    staff member's name in the subject (personal data)."""

    kind: PaymentEmailKind
    payment: StaffPayment | None = None
    payee: str | None = None
    family_payment: FamilyPayment | None = None


class PayeeDirectory:
    """Staff findable by the name on a bank confirmation: their ``name`` or one of their
    ``payee_names`` (not ``aliases``: too loose for money, section 5.1)."""

    def __init__(self, roster: Iterable[Staff]) -> None:
        self._by_key: dict[str, set[str]] = defaultdict(set)
        for member in roster:
            for name in (member.name, *member.payee_names):
                self._by_key[person_key(name)].add(member.staff_id)

    def find(self, name: str) -> tuple[str, ...]:
        return tuple(sorted(self._by_key.get(person_key(name), ())))


class PayerDirectory:
    """Households findable from a family payment: by family email (Reply-To), and by
    the names on file (Parent Contact 1, and the family account name), each of at least
    two words."""

    def __init__(self, students: Sequence[Student]) -> None:
        self._index = HouseholdIndex.build(students) if students else HouseholdIndex()
        self._names: list[tuple[frozenset[str], str]] = []
        seen: set[tuple[frozenset[str], str]] = set()
        for s in students:
            household = self._index.by_student[s.student_id]
            for name in (s.parent_contact_name, s.family_name):
                words = frozenset(person_key(name or "").split())
                if len(words) >= 2 and (words, household) not in seen:
                    seen.add((words, household))
                    self._names.append((words, household))

    def by_email(self, addresses: Iterable[str]) -> str | None:
        found = {h for a in addresses if (h := self._index.household_for_email(a))}
        return found.pop() if len(found) == 1 else None

    def by_name(self, payer: str) -> tuple[str, ...]:
        """Households with a name on file whose every word is in ``payer`` (any order,
        so a middle name doesn't stop a match)."""
        words = set(person_key(payer).split())
        return tuple(sorted({h for name, h in self._names if name <= words}))


class PaymentEmailParser:
    """Classify received Interac emails and read staff and family payments.

    Inputs: the ``payments`` rules from ``matching_rules.yaml``, the staff roster and
    the students (for the families). ``parse`` takes one ``RawEmail`` from
    ``EmailReader.list_payment_emails``.
    """

    def __init__(
        self,
        rules: PaymentEmailRules,
        roster: Sequence[Staff],
        students: Sequence[Student] = (),
    ) -> None:
        self._rules = rules
        self._payees = PayeeDirectory(roster)
        self._payers = PayerDirectory(students)

    def parse(self, email: RawEmail) -> ParsedPaymentEmail:
        subject = " ".join(email.subject.split())
        if self._rules.is_staff_bank(email.sender_name):
            for rule in self._rules.staff_subjects:
                found = rule.compile().search(subject)
                if found:
                    payee = found.group("name").strip()
                    return ParsedPaymentEmail(
                        PaymentEmailKind.STAFF,
                        self._staff_payment(email, subject, found.group("amount"), payee),
                        payee,
                    )
            return ParsedPaymentEmail(PaymentEmailKind.NEITHER)
        for rule in self._rules.family_subjects:
            found = rule.compile().search(subject)
            if found:
                return ParsedPaymentEmail(
                    PaymentEmailKind.FAMILY,
                    family_payment=self._family_payment(email, subject, found.group("amount")),
                )
        return ParsedPaymentEmail(PaymentEmailKind.NEITHER)

    def _family_payment(self, email: RawEmail, subject: str, amount: str) -> FamilyPayment:
        payer = " ".join(email.sender_name.split())
        candidates: tuple[str, ...] = ()
        household = self._payers.by_email(email.reply_to)
        if household:
            rule = PAYER_REPLY_TO
        else:
            candidates = self._payers.by_name(payer) if payer else ()
            if len(candidates) == 1:
                household, rule, candidates = candidates[0], PAYER_NAME, ()
            else:
                rule = PAYER_SEVERAL_FAMILIES if candidates else PAYER_NOT_ON_FILE
        return FamilyPayment(
            email_message_id=email.message_id,
            payment_key=email.payment_key,
            paid_on=email.sent_at.astimezone().date(),  # local date
            amount_cents=amount_cents(amount),
            payer_name=payer,
            candidates=candidates,
            match=ParsedMatch(
                target_id=household,
                score=1.0 if household else 0.0,
                confidence=Confidence.HIGH
                if household
                else Confidence.MEDIUM
                if candidates
                else Confidence.LOW,
                source_text=subject,
                rule_id=rule,
            ),
        )

    def _staff_payment(
        self, email: RawEmail, subject: str, amount: str, payee: str
    ) -> StaffPayment:
        staff = self._payees.find(payee)
        target = staff[0] if len(staff) == 1 else None
        return StaffPayment(
            email_message_id=email.message_id,
            payment_key=email.payment_key,
            paid_on=email.sent_at.astimezone().date(),  # the deposit date, local time
            amount_cents=amount_cents(amount),
            match=ParsedMatch(
                target_id=target,
                score=1.0 if target else 0.0,
                confidence=Confidence.HIGH if target else Confidence.LOW,
                source_text=subject,
                rule_id=STAFF_PAYEE_FOUND if target else STAFF_PAYEE_NOT_FOUND,
            ),
        )


def amount_cents(text: str) -> int:
    """``"1,234.56"`` -> 123456."""
    return int(Decimal(text.replace(",", "")) * 100)


def payer_issue_key(payer: str) -> str:
    """Review items for the same payer name share this key, so the answer (a family, or
    "not a family") is remembered for that payer's future payments."""
    return f"family_payer:{person_key(payer)}"


def payee_issue_key(payee: str) -> str:
    """Review items for the same unknown payee name share this key, so the answer is
    remembered for future confirmations to that name."""
    return f"staff_payee:{person_key(payee)}"
