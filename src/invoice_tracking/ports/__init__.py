"""Ports: the Protocols that business logic depends on (docs/adr/0001).

Services import from here, never from ``connectors``. Connectors (real) and
``tests/fakes`` (in-memory) both implement these Protocols.
"""

from invoice_tracking.ports.calendar import CalendarSource
from invoice_tracking.ports.clock import Clock, SystemClock
from invoice_tracking.ports.email import EmailReader, EmailSender
from invoice_tracking.ports.repository import Repository, ReviewDecisions, UpsertResult
from invoice_tracking.ports.tutorbird import TutorBirdSource

__all__ = [
    "CalendarSource",
    "Clock",
    "EmailReader",
    "EmailSender",
    "Repository",
    "ReviewDecisions",
    "SystemClock",
    "TutorBirdSource",
    "UpsertResult",
]
