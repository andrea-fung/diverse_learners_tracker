"""Local-only regression test over the real sample emails in ``data/samples``.

``data/`` is gitignored: the ``.eml`` files, the students snapshot and the expected
results never leave this computer, and this file holds no real data. On a machine
without them (CI, another computer), every test here is skipped.

Files (all under ``data/samples/``):
- ``emails/**/*.eml``: real sent emails;
- ``students.json``: a snapshot of the Zapier students Table (so no network is needed);
- ``emails/expected.json``: per sample folder, what the email check should report.

Everyone is put on the default schedule (monthly on the 1st): the real schedules are
not configured yet. Regenerate ``expected.json`` only after checking the new results.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from invoice_tracking.connectors.email.eml_reader import read_eml
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import InvoiceEmailCheck, Student
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.matching.matcher import FuzzyMatcher
from invoice_tracking.parsers.email_parser import EmailInvoiceParser
from invoice_tracking.services.reconciliation import (
    check_invoice_email,
    due_by_billing_month,
    family_due_dates,
)
from invoice_tracking.settings import load_matching_rules, load_rules
from tests.fakes.fixtures import REPO_ROOT

SAMPLES = REPO_ROOT / "data" / "samples"
EMAILS = SAMPLES / "emails"
STUDENTS = SAMPLES / "students.json"
EXPECTED = EMAILS / "expected.json"
WINDOW = (date(2026, 5, 1), date(2026, 12, 31))
DEFAULT_SCHEDULE = InvoiceScheduleBook.from_config({"defaults": {"cadence": "monthly", "day": 1}})

pytestmark = pytest.mark.skipif(
    not (EMAILS.is_dir() and STUDENTS.is_file() and EXPECTED.is_file()),
    reason="real email samples are only on the developer's computer (data/ is gitignored)",
)


def email_check_results() -> dict[str, dict[str, Any]]:
    """Run parse + email check over every sample; ``{folder name: result}``."""
    rules = load_rules(REPO_ROOT / "config" / "rules.yaml")
    matching = load_matching_rules(REPO_ROOT / "config" / "matching_rules.yaml")
    students = [Student.model_validate(s) for s in json.loads(STUDENTS.read_text("utf-8"))]
    households = HouseholdIndex.build(students)
    groups = households.group(students)
    parser = EmailInvoiceParser(matching.email, FuzzyMatcher(matching))
    results: dict[str, dict[str, Any]] = {}
    for path in sorted(EMAILS.rglob("*.eml")):
        parsed = parser.parse(read_eml(path), students, households)
        if not parsed.family:
            continue  # not an invoice email
        event = parsed.family[0]
        household = event.match.target_id
        check: InvoiceEmailCheck | None = None
        if household is not None:
            due = family_due_dates(groups[household], DEFAULT_SCHEDULE, *WINDOW)
            named = [
                (e.match.target_id or "", e.billing_month)
                for e in parsed.students
                if not e.match.needs_review
            ]
            check = check_invoice_email(
                household, event, named, due_by_billing_month(due, rules.invoices.billing_month)
            )
        results[path.parent.name] = (
            {
                "checked": False,
                "reason": event.match.rule_id if household is None else "months_unknown",
            }
            if check is None
            else {
                "checked": True,
                "months": [m.isoformat() for m in check.billing_months],
                "expected": check.expected,
                "found": check.found,
                "missing": [[s, m.isoformat()] for s, m in check.missing],
                "complete": check.complete,
            }
        )
    return results


def test_every_sample_email_check_matches_the_reviewed_results() -> None:
    expected = json.loads(EXPECTED.read_text("utf-8"))
    actual = email_check_results()
    assert sorted(actual) == sorted(expected), "samples added or removed: regenerate"
    changed = sorted(name for name in expected if actual[name] != expected[name])
    assert not changed, f"{len(changed)} sample(s) changed: {changed}"


def test_samples_include_both_complete_and_incomplete_emails() -> None:
    """Guards against a silently empty run: the samples must exercise both outcomes."""
    results = email_check_results().values()
    assert any(r.get("complete") is True for r in results)
    assert any(r.get("complete") is False for r in results)


if __name__ == "__main__":  # regenerate expected.json after reviewing the results
    EXPECTED.write_text(json.dumps(email_check_results(), indent=1, sort_keys=True), "utf-8")
    print(f"wrote {Path(EXPECTED).relative_to(REPO_ROOT)}")
