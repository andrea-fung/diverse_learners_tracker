from __future__ import annotations

import pytest

from invoice_tracking.domain.models import RawCalendarEvent
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.parsers.calendar_parser import CalendarPaymentParser
from invoice_tracking.settings import Settings, load_config
from tests.fakes.fixtures import load_json, load_models
from tests.todo import todo

EVENTS = load_models("calendar/events.json", RawCalendarEvent)
EXPECTED: dict[str, list[dict[str, object]]] = load_json("calendar/expected.json")


def test_every_fixture_event_has_an_expectation() -> None:
    assert {e.event_id for e in EVENTS} == set(EXPECTED)


@pytest.fixture
def parser(settings: Settings) -> CalendarPaymentParser:
    rules = load_config(settings).matching
    return CalendarPaymentParser(rules.calendar, FuzzyMatcher(rules))


@todo
@pytest.mark.parametrize("event", EVENTS, ids=lambda e: e.event_id)
def test_parse_matches_expected(
    parser: CalendarPaymentParser, settings: Settings, event: RawCalendarEvent
) -> None:
    roster = load_config(settings).staff_roster()
    payments = parser.parse(event, roster)
    got = [(p.match.target_id, p.match.needs_review) for p in payments]
    want = [(x["staff_id"], x["needs_review"]) for x in EXPECTED[event.event_id]]
    assert got == want
