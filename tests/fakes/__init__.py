"""Test doubles for every port, so business logic is tested without external services."""

from tests.fakes.repository import InMemoryRepository
from tests.fakes.sources import (
    FakeCalendarSource,
    FakeClock,
    FakeEmailReader,
    FakeEmailSender,
    FakeTutorBirdSource,
)

__all__ = [
    "FakeCalendarSource",
    "FakeClock",
    "FakeEmailReader",
    "FakeEmailSender",
    "FakeTutorBirdSource",
    "InMemoryRepository",
]
