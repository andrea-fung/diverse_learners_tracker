"""Typed model of ``config/matching_rules.yaml``.

Loaded by ``invoice_tracking.settings.load_matching_rules``. Each regex is
validated at load time, so a typo in the YAML fails at startup instead of
silently matching nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: Month names and common abbreviations in invoice filenames -> month number.
MONTHS: dict[str, int] = {
    name: number
    for number, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}


@dataclass(frozen=True, slots=True)
class InvoiceAttachment:
    """What an invoice attachment's filename says (docs/adr/0014).

    ``student_name`` and ``month`` are None when the filename doesn't name them; such an
    attachment can only be counted against the family. ``year`` is None when the filename
    leaves it out (the parser infers it from the send date). ``student_name`` is personal
    data: never log it.
    """

    filename: str
    rule_id: str
    student_name: str | None = None
    month: int | None = None
    year: int | None = None

    @property
    def names_student_and_month(self) -> bool:
        return self.student_name is not None and self.month is not None


class _RulesModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PatternRule(_RulesModel):
    """A named, case-insensitive regex. ``(?P<name>...)`` captures the text to fuzzy-match."""

    id: str = Field(min_length=1)
    pattern: str = Field(min_length=1)

    @field_validator("pattern")
    @classmethod
    def _must_compile(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid regex: {exc}") from exc
        return value

    def compile(self) -> re.Pattern[str]:
        """Return the compiled, case-insensitive pattern."""
        return re.compile(self.pattern, re.IGNORECASE)


class Thresholds(_RulesModel):
    """Score cut-offs between HIGH / MEDIUM / LOW confidence (scores are 0..1)."""

    accept: float = Field(gt=0.0, le=1.0)
    review: float = Field(ge=0.0, lt=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> Thresholds:
        if self.review >= self.accept:
            raise ValueError("thresholds.review must be lower than thresholds.accept")
        return self


class EmailRules(_RulesModel):
    """Patterns for recognising invoice emails, the family they concern, and the invoices
    they carry (docs/adr/0014).

    - ``invoice_attachment_patterns``: a filename matching any of these is one invoice.
    - ``invoice_attachment_name_patterns``: for an invoice file, read ``(?P<name>...)``,
      ``(?P<month>...)`` and optional ``(?P<year>...)``. Tried in order, first match wins.
    - ``reply_subject_patterns``: replies with no invoice attachment are skipped.
    - ``invoice_subject_patterns``: an email with no invoice attachment that is not a
      reply but has an invoice-like subject goes to review (forgot to attach?).
    """

    invoice_subject_patterns: tuple[PatternRule, ...]
    reply_subject_patterns: tuple[PatternRule, ...] = ()
    invoice_attachment_patterns: tuple[PatternRule, ...] = ()
    invoice_attachment_name_patterns: tuple[PatternRule, ...] = ()

    def describe_invoice_attachment(self, filename: str) -> InvoiceAttachment | None:
        """What ``filename`` says, or None if it is not an invoice attachment.

        If no name pattern reads both a student and a real month name (e.g.
        ``"Invoice_1002.pdf"``, ``"Invoice to X_notes.pdf"``), the result has neither,
        so the file counts only toward the family.
        """
        detected = next(
            (r for r in self.invoice_attachment_patterns if r.compile().search(filename)), None
        )
        if detected is None:
            return None
        for rule in self.invoice_attachment_name_patterns:
            found = rule.compile().search(filename)
            if found is None:
                continue
            groups = found.groupdict()
            name = (groups.get("name") or "").strip() or None
            month = MONTHS.get((groups.get("month") or "").strip().lower())
            if name is not None and month is not None:
                year = int(groups["year"]) if groups.get("year") else None
                return InvoiceAttachment(filename, rule.id, name, month, year)
        return InvoiceAttachment(filename, detected.id)

    def count_invoice_attachments(self, attachment_names: Iterable[str]) -> int:
        """Number of attachments whose filename matches any invoice attachment pattern."""
        return sum(self.describe_invoice_attachment(n) is not None for n in attachment_names)

    def is_reply(self, subject: str) -> bool:
        """True if ``subject`` matches any ``reply_subject_patterns`` rule."""
        return any(rule.compile().search(subject) for rule in self.reply_subject_patterns)


#: Named groups every payment subject pattern must have (docs/PAYMENTS.md section 3.2).
PAYMENT_SUBJECT_GROUPS = frozenset({"amount", "name"})


class PaymentEmailRules(_RulesModel):
    """How received Interac e-transfer emails are found and told apart
    (docs/PAYMENTS.md sections 3.2 and 4).

    - ``query``: the Gmail search for received payment emails.
    - ``staff_bank_senders``: a From display name equal to one of these (case ignored) is
      the bank, so the email is a staff payment confirmation.
    - ``staff_subjects`` / ``family_subjects``: subject patterns, each with
      ``(?P<amount>...)`` and ``(?P<name>...)``. A subject matching none isn't a payment.
    """

    query: str = Field(min_length=1)
    staff_bank_senders: tuple[str, ...] = Field(min_length=1)
    staff_subjects: tuple[PatternRule, ...] = Field(min_length=1)
    family_subjects: tuple[PatternRule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _subjects_have_amount_and_name(self) -> PaymentEmailRules:
        for rule in (*self.staff_subjects, *self.family_subjects):
            missing = PAYMENT_SUBJECT_GROUPS - set(rule.compile().groupindex)
            if missing:
                raise ValueError(
                    f"payment subject pattern {rule.id!r} needs the named groups "
                    f"{sorted(missing)} (e.g. (?P<amount>...))"
                )
        return self

    def is_staff_bank(self, sender_name: str) -> bool:
        """True if ``sender_name`` (a From display name) is one of the bank names."""
        name = " ".join(sender_name.split()).casefold()
        return any(name == " ".join(bank.split()).casefold() for bank in self.staff_bank_senders)


class MatchingRules(_RulesModel):
    """Root of ``config/matching_rules.yaml``.

    ``payments`` is optional: without it, payment emails aren't read (a home whose
    ``matching_rules.yaml`` predates it keeps working until ``home update-rules``).
    ``calendar`` held the patterns for "paid" notes in the calendar, dropped 9 Dec 2026
    (lessons name their teacher; docs/PAYMENTS.md section 5.3). An older file that still
    has it is accepted, and the block ignored.
    """

    thresholds: Thresholds
    calendar: dict[str, object] | None = Field(default=None, exclude=True)
    email: EmailRules
    payments: PaymentEmailRules | None = None

    @model_validator(mode="after")
    def _unique_rule_ids(self) -> MatchingRules:
        rules = (
            *self.email.invoice_subject_patterns,
            *self.email.reply_subject_patterns,
            *self.email.invoice_attachment_patterns,
            *self.email.invoice_attachment_name_patterns,
            *(self.payments.staff_subjects if self.payments else ()),
            *(self.payments.family_subjects if self.payments else ()),
        )
        ids = [rule.id for rule in rules]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate matching rule ids: {duplicates}")
        return self
