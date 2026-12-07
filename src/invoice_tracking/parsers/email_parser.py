"""Parse sent emails into invoice evidence: per student where the attachment names them,
per family otherwise (docs/adr/0014)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, tzinfo
from enum import StrEnum

from invoice_tracking.domain.enums import Confidence
from invoice_tracking.domain.households import HouseholdIndex, normalize_email
from invoice_tracking.domain.models import (
    InvoiceSentEvent,
    ParsedMatch,
    RawEmail,
    Student,
    StudentInvoiceSent,
)
from invoice_tracking.matching.matcher import FuzzyMatcher, student_name_candidates
from invoice_tracking.matching.rules import MONTHS, EmailRules, InvoiceAttachment


def billing_month_from(month: int, year: int | None, sent_on: date) -> date:
    """First day of the billing month an attachment names.

    A filename without a year (``"..._September.pdf"``) means the most recent such month
    on or before the send month: September sent in November -> this year's September;
    December sent in January -> last year's December.
    """
    if year is None:
        year = sent_on.year if month <= sent_on.month else sent_on.year - 1
    return date(year, month, 1)


#: Full month names only: abbreviations ("mar", "dec") would match ordinary words. Letters
#: on either side block e.g. "Marcus", but "_" may touch ("May_Owen and ...").
_FULL_MONTH_NAMES = [n for n in MONTHS if len(n) > 4 or n in ("may", "june", "july")]
_SUBJECT_MONTH = re.compile(
    r"(?<![a-z])(" + "|".join(_FULL_MONTH_NAMES) + r")(?![a-z])", re.IGNORECASE
)


def subject_months(subject: str) -> tuple[int, ...]:
    """Month numbers named in a subject, ascending and unique.

    "may" counts only when capitalised ("May", "MAY"), so "you may pay" names no month.

    >>> subject_months("Invoice for August and September")
    (8, 9)
    >>> subject_months("Invoice for May_Owen and Callan")
    (5,)
    """
    found = {MONTHS[m.lower()] for m in _SUBJECT_MONTH.findall(subject) if m != "may"}
    return tuple(sorted(found))


#: Rule IDs of the family match (step 2). They name *why*, for the review queue.
RECIPIENT_EMAIL = "recipient_email"  # one household's family email is in To
RECIPIENT_NOT_ON_FILE = "recipient_not_on_file"  # no To address is a family email
RECIPIENT_SEVERAL_FAMILIES = "recipient_several_families"  # To has 2+ households
#: Rule ID of a family summary for an invoice-like email with no invoice attachment.
NO_INVOICE_ATTACHMENT = "no_invoice_attachment"
#: Rule ID of a student match downgraded because the student is in another household.
STUDENT_IN_OTHER_FAMILY = "student_in_other_family"


class EmailKind(StrEnum):
    """Step 1 of parsing: what a sent email is (see ``EmailInvoiceParser``)."""

    #: Has at least one invoice attachment: an invoice email, whatever the subject.
    INVOICE = "invoice"
    #: No invoice attachment, invoice-like subject, not a reply: forgot to attach?
    #: Still an invoice email, but it goes to review.
    MISSING_ATTACHMENT = "missing_attachment"
    #: No invoice attachment and a reply subject: skipped, nothing goes to review.
    REPLY = "reply"
    #: Anything else: not about invoices, ignored.
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ParsedInvoiceEmail:
    """Everything one sent email says about invoices.

    ``students``: one item per attachment naming a known student and billing month.
    ``family``: exactly one ``InvoiceSentEvent`` per invoice email (its family-level
    summary: all invoice attachments, the unnamed ones, the months covered); empty for
    an email that isn't an invoice email or is skipped.
    """

    students: tuple[StudentInvoiceSent, ...] = field(default_factory=tuple)
    family: tuple[InvoiceSentEvent, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        return not self.students and not self.family


class EmailInvoiceParser:
    """Recognises invoice emails, the family they went to, and the invoices they carry.

    The manager sends one email per family, with one invoice attachment per student per
    billing month, named like ``"Invoice to <student>_<Month> <Year>.pdf"``
    (docs/adr/0013, 0014).

    Inputs: ``EmailRules`` (patterns) and a ``FuzzyMatcher``. ``parse`` takes one
    ``RawEmail`` plus the known students.
    Output: ``ParsedInvoiceEmail``. Callers route ``match.needs_review`` items to review.

    Steps:
    1. Classify the email (``is_invoice_email``):
       - any attachment matching ``invoice_attachment_patterns`` (an ``invoice*.pdf`` filename)
         -> an invoice email, whatever the subject (real ones include "October 2026",
         no subject, and replies);
       - no invoice attachment and a reply subject (``reply_subject_patterns``) ->
         skipped: empty result, nothing goes to review;
       - no invoice attachment, not a reply, and an ``invoice_subject_patterns``
         subject -> step 4 (review);
       - anything else -> ignored.
    2. Family = household (docs/adr/0015), **from the To addresses only** (decided Dec
       2026): the family is the household whose family email is one of the email's
       recipients (``HouseholdIndex.household_for_email``, case-insensitive; score 1.0,
       rule ``recipient_email``). Names in the subject or attachment filenames are
       **never** used to find the family, so the family's address is always one of the
       recipients. Ignore the manager's own address if it appears in To (Cc is not
       read, decided Dec 2026). The addresses on file are the household's
       ``Student.family_email`` values (one per student is enough).
       - No To address is a family email on file (a typo, an old address, or a family
         with no email on file: 4 of 18 in the first read of the students Table) ->
         no family: the email goes to review with the reason "recipient is not a
         family email on file", and nothing is credited until the manager assigns it.
         The dashboard lists families with no email so the address can be added in
         TutorBird.
       - To addresses of two or more different households -> review ("sent to more
         than one family").
       "Same family" checks below compare households, so siblings TutorBird split
       across family accounts still count as one family.
    3. Each attachment: ``rules.describe_invoice_attachment(name)``.
       - Names a student and month: fuzzy-match the name against the recipient family's
         students first (first names are usually enough within a family), then all
         students. A HIGH match becomes a ``StudentInvoiceSent`` with
         ``billing_month_from(month, year, sent_on)``. A HIGH match to a student of a
         *different* family than the recipient is downgraded to MEDIUM (review).
       - Any other invoice file (unnamed, or the name matched no student confidently)
         counts toward the family: ``InvoiceSentEvent.unnamed_invoice_count``. If its
         filename still gives a month (``"Invoice to Taylor_October 2026.pdf"``), it is
         also counted in ``unnamed_by_month`` for that month.
    4. One ``InvoiceSentEvent`` per invoice email summarising it for the family:
       ``invoice_attachments`` (all invoice files), ``unnamed_invoice_count`` and
       ``billing_months`` = every month read from its invoice filenames (even when the
       name matched no student) plus ``subject_months``, year via
       ``billing_month_from``. Reconcile uses it to check the email carries active
       students x months invoices.
    5. An invoice-like email (not a reply) with no invoice attachment -> that event has
       ``invoice_attachments`` 0 and LOW confidence, so it goes to review (forgot to
       attach?).
    """

    def __init__(
        self,
        rules: EmailRules,
        matcher: FuzzyMatcher,
        *,
        own_addresses: Iterable[str] = (),
        local_tz: tzinfo | None = None,
    ) -> None:
        """``own_addresses``: the manager's own address(es), ignored in To
        (``Settings.manager_email``). ``local_tz``: timezone for the send *date*
        (default: this machine's), since an evening email in Vancouver is already the
        next day in UTC."""
        self._rules = rules
        self._matcher = matcher
        self._own = {e for e in map(normalize_email, own_addresses) if e}
        self._local_tz = local_tz

    def classify(self, email: RawEmail) -> EmailKind:
        """Step 1: which of the situations in the class docstring this email is.

        Checked in order: an email to **yourself only** (every recipient is one of
        ``own_addresses``, e.g. the tracker's own reminder or test email) is OTHER,
        since invoices go to families; then an invoice attachment wins over everything
        (so a reply that carries an invoice still counts); then a reply subject; then an
        invoice-like subject.
        """
        recipients = {e for e in map(normalize_email, email.to) if e}
        if self._own and recipients and recipients <= self._own:
            return EmailKind.OTHER
        if self._rules.count_invoice_attachments(email.attachment_names) > 0:
            return EmailKind.INVOICE
        if self._rules.is_reply(email.subject):
            return EmailKind.REPLY
        if any(r.compile().search(email.subject) for r in self._rules.invoice_subject_patterns):
            return EmailKind.MISSING_ATTACHMENT
        return EmailKind.OTHER

    def attachment_student_name(self, filename: str) -> str | None:
        """The student name an invoice attachment's filename gives, if any."""
        described = self._rules.describe_invoice_attachment(filename)
        return described.student_name if described else None

    def find_family(self, email: RawEmail, households: HouseholdIndex) -> ParsedMatch:
        """Step 2: the household this email went to, from its To addresses only.

        Output: a ``ParsedMatch`` whose ``target_id`` is the household ID.
        - exactly one household among the To addresses -> that household, score 1.0,
          HIGH, rule ``RECIPIENT_EMAIL``; several addresses of the *same* household
          (siblings TutorBird split) still count as one;
        - none -> no household, LOW, rule ``RECIPIENT_NOT_ON_FILE`` (review);
        - two or more households -> no household, LOW, rule
          ``RECIPIENT_SEVERAL_FAMILIES`` (review).
        The manager's own address is ignored. ``source_text`` is the recipient
        address(es) considered, for the review queue; it is never logged (ADR 0008).
        """
        recipients = [
            e for e in dict.fromkeys(map(normalize_email, email.to)) if e and e not in self._own
        ]
        found = {
            address: household
            for address in recipients
            if (household := households.household_for_email(address)) is not None
        }
        distinct = sorted(set(found.values()))
        if len(distinct) == 1:
            return ParsedMatch(
                target_id=distinct[0],
                score=1.0,
                confidence=Confidence.HIGH,
                source_text=", ".join(found),
                rule_id=RECIPIENT_EMAIL,
            )
        return ParsedMatch(
            target_id=None,
            score=0.0,
            confidence=Confidence.LOW,
            source_text=", ".join(recipients) or "(no recipients)",
            rule_id=RECIPIENT_SEVERAL_FAMILIES if distinct else RECIPIENT_NOT_ON_FILE,
        )

    def is_invoice_email(self, email: RawEmail) -> bool:
        """True if the email has an invoice attachment, or (not a reply) its subject
        matches ``invoice_subject_patterns``. Replies with no invoice attachment are
        never invoice emails."""
        return self.classify(email) in {EmailKind.INVOICE, EmailKind.MISSING_ATTACHMENT}

    def parse(
        self,
        email: RawEmail,
        students: Sequence[Student],
        households: HouseholdIndex | None = None,
    ) -> ParsedInvoiceEmail:
        """Steps 1-5: invoice evidence from one email (empty unless an invoice email).

        ``households`` defaults to ``HouseholdIndex.build(students)``; pass it in when
        parsing many emails. Per invoice attachment (step 3):
        - names a student and a month, and the name matches one of the **recipient
          household's** students with HIGH confidence -> a ``StudentInvoiceSent``;
        - names a student who matches (HIGH) someone in **another** household, or the
          recipient is not on file -> a ``StudentInvoiceSent`` downgraded to MEDIUM, so
          it goes to review (``rule_id`` says why) instead of being credited;
        - anything else (no name, or a name that matches no student confidently) ->
          counted toward the family (``unnamed_invoice_count``), and toward its month
          (``unnamed_by_month``) if the filename gives one.
        """
        kind = self.classify(email)
        if kind not in {EmailKind.INVOICE, EmailKind.MISSING_ATTACHMENT}:
            return ParsedInvoiceEmail()
        index = households if households is not None else HouseholdIndex.build(students)
        sent_on = email.sent_at.astimezone(self._local_tz).date()
        family = self.find_family(email, index)
        members = index.group(students) if family.target_id else {}
        in_family = student_name_candidates(members.get(family.target_id or "", ()))
        everyone = student_name_candidates(students)

        named: list[StudentInvoiceSent] = []
        unnamed = 0
        unnamed_by_month: dict[date, int] = {}
        months: set[date] = {
            billing_month_from(m, None, sent_on) for m in subject_months(email.subject)
        }
        attachments = [
            a for a in map(self._rules.describe_invoice_attachment, email.attachment_names) if a
        ]
        for attachment in attachments:
            month = (
                billing_month_from(attachment.month, attachment.year, sent_on)
                if attachment.month
                else None
            )
            if month is not None:
                months.add(month)
            match = self._match_student(attachment, in_family, everyone, family, index)
            if match is not None and month is not None:
                named.append(
                    StudentInvoiceSent(
                        email_message_id=email.message_id,
                        attachment_name=attachment.filename,
                        sent_on=sent_on,
                        billing_month=month,
                        match=match,
                    )
                )
                continue
            unnamed += 1
            if month is not None:
                unnamed_by_month[month] = unnamed_by_month.get(month, 0) + 1

        summary_match = family
        # Invoice-like subject, nothing attached: forgot to attach? Only when the family
        # is known: otherwise the recipient is the issue to settle first, so the reason
        # stays "recipient not on file" and groups with that address's other emails.
        if not attachments and family.target_id is not None:
            summary_match = family.model_copy(
                update={"confidence": Confidence.LOW, "rule_id": NO_INVOICE_ATTACHMENT}
            )
        summary = InvoiceSentEvent(
            email_message_id=email.message_id,
            sent_on=sent_on,
            invoice_attachments=len(attachments),
            unnamed_invoice_count=unnamed,
            unnamed_by_month=tuple(sorted(unnamed_by_month.items())),
            billing_months=tuple(sorted(months)),
            match=summary_match,
        )
        return ParsedInvoiceEmail(students=tuple(named), family=(summary,))

    def _match_student(
        self,
        attachment: InvoiceAttachment,
        in_family: Mapping[str, Sequence[str]],
        everyone: Mapping[str, Sequence[str]],
        family: ParsedMatch,
        households: HouseholdIndex,
    ) -> ParsedMatch | None:
        """The student an attachment names, or None to count it toward the family.

        HIGH within the recipient household -> accepted. Otherwise a HIGH match among
        all students is returned downgraded to MEDIUM (review): the student belongs to
        another household, or the email's household wasn't found. Anything weaker -> None.
        """
        if not attachment.student_name:
            return None
        if family.target_id is not None:
            match = self._matcher.match_name(
                attachment.student_name,
                in_family,
                rule_id=attachment.rule_id,
                source_text=attachment.filename,
            )
            if match.confidence is Confidence.HIGH:
                return match
        match = self._matcher.match_name(
            attachment.student_name,
            everyone,
            rule_id=attachment.rule_id,
            source_text=attachment.filename,
        )
        if match.confidence is not Confidence.HIGH or match.target_id is None:
            return None
        reason = (
            STUDENT_IN_OTHER_FAMILY
            if family.target_id is not None
            and households.by_student.get(match.target_id) != family.target_id
            else family.rule_id  # no household found: say why (not on file / several)
        )
        return match.model_copy(update={"confidence": Confidence.MEDIUM, "rule_id": reason})
