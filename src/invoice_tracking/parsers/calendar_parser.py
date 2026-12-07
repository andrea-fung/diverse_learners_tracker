"""Parse calendar events into "staff member X was paid on date D" evidence.

Calendar notes are the only record of staff payments, so this parser decides
what counts as a payment. Examples it must handle (fictional):

- ``"paid Casey"`` -> Casey Tutor, HIGH (alias exact match)
- ``"Morgan paid - Oct"`` -> Morgan Teacher, HIGH
- ``"paid Mo"`` -> Morgan Teacher via alias
- ``"staff member paid"`` -> no name: a ``generic_paid_phrases`` hit, always sent to review
- ``"pay Sam?"`` -> question/plan, not a payment: LOW, sent to review
"""

from __future__ import annotations

from collections.abc import Sequence

from invoice_tracking.domain.models import RawCalendarEvent, Staff, StaffPayment
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.matching.rules import CalendarRules


class CalendarPaymentParser:
    """Recognises staff-payment notes in calendar event titles and notes.

    Inputs: ``CalendarRules`` and a ``FuzzyMatcher``. ``parse`` takes one
    ``RawCalendarEvent`` and the staff roster.
    Output: zero or more ``StaffPayment`` (one per staff member named; "paid Casey and
    Sam" yields two), each with a ``ParsedMatch``. ``paid_on`` is the event's local
    start date.
    """

    def __init__(self, rules: CalendarRules, matcher: FuzzyMatcher) -> None:
        self._rules = rules
        self._matcher = matcher

    def parse(self, event: RawCalendarEvent, roster: Sequence[Staff]) -> list[StaffPayment]:
        """Extract staff-payment evidence from one event (empty list if unrelated)."""
        raise NotImplementedError(
            "TODO(task: calendar): run staff_paid_patterns over title+notes, split multiple "
            "names, fuzzy-match each against roster names+aliases, handle generic phrases"
        )
