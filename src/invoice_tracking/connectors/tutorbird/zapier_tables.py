"""Primary TutorBird source: records relayed by Zapier into Zapier Tables.

Data flow (docs/adr/0002)::

    TutorBird trigger --Zap (0 tasks)--> Zapier Table
        --> bridges/zapier_tables/read.mjs (Zapier SDK listTableRecords, JSON on stdout)
        --> this class (validates JSON into domain models)

Zapier Tables has no public REST API. The official Zapier SDK is TypeScript-only,
so a small Node script is run as a subprocess. It gets the Zapier client ID and secret
in its environment, from the settings (the data home's ``.env``); secrets never go on
the command line (argv shows up in ``ps``).

Invoices table: its 18 fields are listed in ``INVOICE_TABLE_FIELDS`` (confirmed from the
manager's Zapier Table). Things the code must handle:
- **No student field.** Records carry only ``Family ID``, so ``Invoice.student_id`` is
  left None and reconciliation counts per family (docs/adr/0013).
- **No currency field:** use ``LatenessRules.currency`` (``currency`` in rules.yaml).
- **Amounts are dollars** -> integer cents with ``Decimal``, never ``float``. On the
  real Table (Dec 2026) "New charges" arrived as whole numbers (e.g. ``280``), but
  accept decimals too (``95.5`` -> 9550).
- **``Emailed`` is a yes/no flag, not a date,** and the record is written when the
  invoice is *created*, so it may stay false after the invoice is emailed. Don't rely
  on it as the "sent" signal without checking how the Zap updates it.
- ``Start date``/``End date`` is the period billed; ``Void`` invoices are excluded.
- Confirmed on the first real ``read.mjs`` run (Dec 2026): record ``data`` is keyed by
  field *name*. Dates look like UTC timestamps but are **calendar dates**: every one was
  ``T06:00:00Z`` or ``T05:00:00Z``, i.e. midnight US Central time (TutorBird's account
  timezone), winter / daylight saving. So the date part is taken **as written**:
  converting to Vancouver time would move every invoice back a day. ``Due date`` and
  ``Status`` were null on most invoices; amounts were whole dollars.

Students table (first real read, Dec 2026): 18 records, keyed by field name. It is the
**only** source of students (there is no students CSV), mapped through
``ZAPIER_STUDENT_FIELDS``. Things the code must handle:
- **TutorBird doesn't validate contact fields** (an ``Email`` cell may hold a phone
  number), so treat an email as missing unless it looks like an address.
- **Empty values come both ways:** mostly ``""``, but one record had almost every field
  ``null``. Treat ``None`` and ``""`` (after stripping) as missing for every field.
- **Field names are matched after stripping surrounding spaces.** The first read
  (Dec 2026) showed an invisible BOM (``\\ufeff``) at the start of "Last Name"; a
  re-check a day later found the plain name, so it is gone. Strip ``\\ufeff`` too, as a
  cheap guard in case it comes back.
- **TutorBird splits some siblings across family IDs.** All 18 students had a
  different "TutorBird Family ID", including a pair with the same parent. So students
  are grouped into households by family email and parent name as well as family ID
  (``domain/households.py``, docs/adr/0015). That pair's emails differed by a typo,
  which ``near_duplicate_emails`` flags for review.
- **"Date Started" and "Inactive Date" are blank** and expected to stay so: whether a
  student counts is decided by "Status" (``Student.was_active_on``). Still map the
  dates, in case one is ever filled in.
- **Some families have no parent email** ("Parent Contact 1 Email" null for 4 of 18):
  see the recipient TODO in ``parsers/email_parser.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from pydantic import SecretStr

from invoice_tracking.domain.enums import Source
from invoice_tracking.domain.households import normalize_email
from invoice_tracking.domain.models import Attendance, Invoice, SourceRef, Student
from invoice_tracking.logging_config import get_logger

log = get_logger(__name__)

#: Seconds to wait for the bridge before giving up.
BRIDGE_TIMEOUT_SECONDS = 120


class TutorBirdSourceError(RuntimeError):
    """The bridge failed or returned data the code can't use. Never contains record values."""


#: All fields of the invoices Zapier Table, as named in Zapier.
INVOICE_TABLE_FIELDS: tuple[str, ...] = (
    # text
    "ID",
    "Invoice number",
    "Status",
    "Family ID",
    "Family name",
    # dates
    "Start date",
    "End date",
    "Create date",
    "Due date",
    "Reminder date",
    # decimals (dollars)
    "Amount due",
    "New charges",
    "Balance forward",
    "Payments included",
    "Taxes in new charges",
    # booleans
    "Emailed",
    "Paid",
    "Void",
)

#: ``Invoice`` field -> invoices Table field. ``student_id`` has no field (left None);
#: ``currency`` comes from rules.yaml.
ZAPIER_INVOICE_FIELDS: dict[str, str] = {
    "invoice_id": "ID",
    "family_id": "Family ID",
    "invoice_number": "Invoice number",
    "issued_on": "Create date",
    "due_on": "Due date",
    "period_start": "Start date",  # first day of the month billed
    "amount_cents": "New charges",  # this period's charges, not "Amount due" (a balance)
    "void": "Void",
}

#: ``Student`` field -> students Table field(s), the only source of students. Several
#: fields means "first non-empty wins" (family_email), or "join with a space"
#: (display_name, parent_contact_name). Names as seen in the real Table.
ZAPIER_STUDENT_FIELDS: dict[str, tuple[str, ...]] = {
    "student_id": ("TutorBird Student ID",),
    "family_id": ("TutorBird Family ID",),
    "display_name": ("First Name", "Last Name"),
    "family_name": ("Parent",),
    "family_email": ("Parent Contact 1 Email", "Email"),
    "parent_contact_name": ("Parent Contact 1 First Name", "Parent Contact 1 Last Name"),
    "active": ("Status",),  # "Active" -> True
    "started_on": ("Date Started",),
    "inactive_on": ("Inactive Date",),
}


#: ``Attendance`` field -> attendance Table field (Tutorbird_attendance, 9 Dec 2026).
ZAPIER_ATTENDANCE_FIELDS: dict[str, str] = {
    "event_id": "event_id",
    "student_id": "student_id",
    "family_id": "family_id",
    "event_date": "event_date",
    "attendance": "attendance",
}


class BridgeRunner(Protocol):
    """Runs the Node bridge and returns its stdout. Injected so tests never spawn Node."""

    def __call__(self, args: Sequence[str], env: Mapping[str, str]) -> str: ...


@dataclass(frozen=True, slots=True)
class ZapierTableIds:
    """IDs of the Zapier Tables the Zaps write to (payments are not tracked)."""

    invoices: str
    students: str
    attendance: str | None = None  # optional: absent lessons are then all billable


class ZapierTablesSource:
    """``TutorBirdSource`` that reads Zapier Tables through the Node bridge.

    Inputs: bridge directory, table IDs, Zapier SDK client credentials, the currency of
    every amount (pass ``LatenessRules.currency``; the Tables have none), and an
    optional ``runner`` (defaults to running ``node read.mjs`` with subprocess).
    Outputs: validated ``Student`` / ``Invoice`` models with
    ``source = Source.TUTORBIRD_ZAPIER_TABLES`` and ``source_id`` = the TutorBird ID.
    """

    def __init__(
        self,
        *,
        bridge_dir: Path,
        table_ids: ZapierTableIds,
        client_id: SecretStr,
        client_secret: SecretStr,
        currency: str = "CAD",
        runner: BridgeRunner | None = None,
    ) -> None:
        self._bridge_dir = bridge_dir
        self._currency = currency
        self._table_ids = table_ids
        self._client_id = client_id
        self._client_secret = client_secret
        self._runner = runner

    @property
    def name(self) -> str:
        return "zapier_tables"

    def fetch_students(self) -> Iterable[Student]:
        """Every student in the students Table, mapped through ``ZAPIER_STUDENT_FIELDS``.

        Rules (docs/INVOICE_CHECKLIST.md, section 1):
        - field names are trimmed (and a stray BOM removed); ``null`` and ``""`` both
          mean missing;
        - a record with no "TutorBird Student ID" is skipped (the real Table had one
          almost-empty record); a repeated student ID keeps the first record;
        - name = "First Name" + "Last Name" (falls back to the student ID if both are
          blank); parent name = Parent Contact 1 first + last;
        - family email = first of "Parent Contact 1 Email", "Email" that looks like an
          address (lower-cased), else None;
        - active = "Status" is "Active" (any case); a missing Status counts as inactive,
          so the student never causes a false reminder;
        - "Date Started" / "Inactive Date" are calendar dates: the date part is taken
          as written (``2026-10-20T00:00:00Z`` -> Oct 20), never shifted by timezone.

        Only counts are logged, never names, emails or IDs.
        """
        students: dict[str, Student] = {}
        skipped = duplicates = 0
        for record in self._read_table(self._table_ids.students):
            data = _clean(record.get("data") or {})
            student_id = _first(data, ZAPIER_STUDENT_FIELDS["student_id"])
            if student_id is None:
                skipped += 1
                continue
            if student_id in students:
                duplicates += 1
                continue
            students[student_id] = Student(
                student_id=student_id,
                display_name=_joined(data, ZAPIER_STUDENT_FIELDS["display_name"]) or student_id,
                family_id=_first(data, ZAPIER_STUDENT_FIELDS["family_id"]),
                family_name=_first(data, ZAPIER_STUDENT_FIELDS["family_name"]),
                family_email=next(
                    (
                        email
                        for f in ZAPIER_STUDENT_FIELDS["family_email"]
                        if (email := normalize_email(data.get(f)))
                    ),
                    None,
                ),
                parent_contact_name=_joined(data, ZAPIER_STUDENT_FIELDS["parent_contact_name"]),
                active=(_first(data, ZAPIER_STUDENT_FIELDS["active"]) or "").lower() == "active",
                started_on=_calendar_date(data, ZAPIER_STUDENT_FIELDS["started_on"], record),
                inactive_on=_calendar_date(data, ZAPIER_STUDENT_FIELDS["inactive_on"], record),
                source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=student_id),
            )
        log.info(
            "zapier.students_read",
            students=len(students),
            skipped_no_id=skipped,
            duplicate_ids=duplicates,
        )
        return list(students.values())

    def fetch_attendance(self) -> Iterable[Attendance]:
        """Every row of the attendance Table, one per student and lesson: a later
        record for the same lesson and student replaces an earlier one (the Zap may add
        a record each time attendance is changed). Records missing the student ID or
        the event date are skipped and counted. Empty when no attendance Table is set.
        """
        if not self._table_ids.attendance:
            return []
        fields = ZAPIER_ATTENDANCE_FIELDS
        rows: dict[str, Attendance] = {}
        skipped = 0
        for record in self._read_table(self._table_ids.attendance):
            data = _clean(record.get("data") or {})
            student_id = data.get(fields["student_id"])
            when = data.get(fields["event_date"])
            if not student_id or not when:
                skipped += 1
                continue
            try:
                event_on = datetime.fromisoformat(when[:10]).date()
                event_at = (
                    datetime.fromisoformat(when.replace("Z", "+00:00")) if len(when) > 10 else None
                )
            except ValueError:
                raise TutorBirdSourceError(
                    f"unreadable date in field 'event_date' of Zapier record {record.get('id')}"
                ) from None
            row = Attendance(
                event_id=data.get(fields["event_id"]),
                student_id=student_id,
                family_id=data.get(fields["family_id"]),
                event_on=event_on,
                event_at=event_at if event_at and event_at.tzinfo else None,
                attendance=data.get(fields["attendance"], ""),
            )
            rows[row.key] = row
        log.info("zapier.attendance_read", records=len(rows), skipped=skipped)
        return list(rows.values())

    def fetch_invoices(self, since: date | None = None) -> Iterable[Invoice]:
        """Non-void invoices issued on or after ``since`` (all if None), oldest first.

        Mapped through ``ZAPIER_INVOICE_FIELDS``:
        - ``Void`` invoices are skipped;
        - records missing "ID", "Family ID" or "Create date" are skipped and counted
          (they can't be tied to a family or a date);
        - dates are calendar dates, taken as written (see the module docstring);
        - "New charges" is in dollars -> integer cents (``Decimal``, never ``float``); a
          negative or fractional-cent amount raises ``TutorBirdSourceError``;
        - ``student_id`` stays None: the Table only has the family;
        - ``currency`` is the configured one.

        ``family_id`` is TutorBird's family ID; reconcile maps it to a household with
        ``HouseholdIndex.household_for_family``. Only counts are logged.
        """
        fields = ZAPIER_INVOICE_FIELDS
        invoices: dict[str, Invoice] = {}
        void = incomplete = 0
        for record in self._read_table(self._table_ids.invoices):
            data = _clean(record.get("data") or {})
            if _is_true(data.get(fields["void"])):
                void += 1
                continue
            invoice_id = data.get(fields["invoice_id"])
            family_id = data.get(fields["family_id"])
            issued_on = _calendar_date(data, (fields["issued_on"],), record)
            if not invoice_id or not family_id or issued_on is None:
                incomplete += 1
                continue
            if since is not None and issued_on < since:
                continue
            invoices.setdefault(
                invoice_id,
                Invoice(
                    invoice_id=invoice_id,
                    family_id=family_id,
                    invoice_number=data.get(fields["invoice_number"]),
                    issued_on=issued_on,
                    due_on=_calendar_date(data, (fields["due_on"],), record),
                    period_start=_calendar_date(data, (fields["period_start"],), record),
                    amount_cents=_cents(data, fields["amount_cents"], record),
                    currency=self._currency,
                    source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=invoice_id),
                ),
            )
        log.info(
            "zapier.invoices_read",
            invoices=len(invoices),
            skipped_void=void,
            skipped_incomplete=incomplete,
        )
        return sorted(invoices.values(), key=lambda i: (i.issued_on, i.invoice_id))

    def _read_table(self, table_id: str) -> list[dict[str, Any]]:
        """Run ``node read.mjs --table <id>`` and parse its JSON array of records.

        The Zapier client ID and secret go to the bridge in its environment
        (``_bridge_env``), never on the command line. Raises
        ``TutorBirdSourceError`` with a clear message if the table ID is missing, Node
        or the bridge's node_modules are missing, the bridge fails, or its output isn't
        a list of ``{"id", "data"}`` records. Never logs record contents.
        """
        if not table_id:
            raise TutorBirdSourceError(
                "Zapier Table ID is not set: add it to .env (INVOICE_TRACKING_ZAPIER_TABLE_*)"
            )
        args = ["node", "read.mjs", "--table", table_id]
        runner = self._runner or self._run_bridge
        output = runner(args, self._bridge_env())
        try:
            records = json.loads(output)
        except ValueError as exc:
            raise TutorBirdSourceError("Zapier bridge output is not valid JSON") from exc
        if not isinstance(records, list) or not all(
            isinstance(r, dict) and "id" in r and isinstance(r.get("data"), dict) for r in records
        ):
            raise TutorBirdSourceError("Zapier bridge output is not a list of records")
        return records

    def _bridge_env(self) -> dict[str, str]:
        """The bridge's environment: this process's, plus the Zapier client ID and secret
        from the settings (the data home's ``.env``). The environment, not the command
        line, because argv shows up in ``ps``."""
        client_id = self._client_id.get_secret_value() if self._client_id else ""
        client_secret = self._client_secret.get_secret_value() if self._client_secret else ""
        if not client_id or not client_secret:
            raise TutorBirdSourceError(
                "Zapier client ID and secret are not set: add INVOICE_TRACKING_ZAPIER_CLIENT_ID "
                "and INVOICE_TRACKING_ZAPIER_CLIENT_SECRET to the data home's .env "
                "(`invoice-tracking home show` prints where it is)"
            )
        return {
            **os.environ,
            "INVOICE_TRACKING_ZAPIER_CLIENT_ID": client_id,
            "INVOICE_TRACKING_ZAPIER_CLIENT_SECRET": client_secret,
        }

    def _run_bridge(self, args: Sequence[str], env: Mapping[str, str]) -> str:
        """Default ``BridgeRunner``: run the bridge with subprocess in ``bridge_dir``."""
        node = shutil.which("node")
        if node is None:
            raise TutorBirdSourceError("Node.js is not installed (needed for the Zapier bridge)")
        if not (self._bridge_dir / "node_modules").is_dir():
            raise TutorBirdSourceError(
                f"Zapier bridge dependencies missing: run `npm install` in {self._bridge_dir}"
            )
        try:
            done = subprocess.run(  # noqa: S603 (fixed argv, no shell, no secrets)
                [node, *args[1:]],
                cwd=self._bridge_dir,
                env=dict(env),
                capture_output=True,
                text=True,
                timeout=BRIDGE_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise TutorBirdSourceError(
                f"Zapier bridge timed out after {BRIDGE_TIMEOUT_SECONDS}s"
            ) from exc
        if done.returncode != 0:
            # The bridge prints only the error type and message, never records.
            detail = done.stderr.strip()[-500:] or f"exit code {done.returncode}"
            raise TutorBirdSourceError(f"Zapier bridge failed: {detail}")
        return done.stdout


def _clean(data: Mapping[str, Any]) -> dict[str, str]:
    """Trim field names (and drop a stray BOM); keep only non-empty values, as text."""
    cleaned: dict[str, str] = {}
    for key, value in data.items():
        if value is None:
            continue
        text = str(value).strip()
        if text:
            cleaned[key.replace("\ufeff", "").strip()] = text
    return cleaned


def _first(data: Mapping[str, str], fields: Sequence[str]) -> str | None:
    """First of ``fields`` with a value, else None."""
    return next((data[f] for f in fields if f in data), None)


def _joined(data: Mapping[str, str], fields: Sequence[str]) -> str | None:
    """The values of ``fields`` that are present, joined with a space, else None."""
    return " ".join(data[f] for f in fields if f in data) or None


def _calendar_date(
    data: Mapping[str, str], fields: Sequence[str], record: Mapping[str, Any]
) -> date | None:
    """A date field's calendar date, as written (no timezone shift). Bad values raise
    ``TutorBirdSourceError`` naming the field and record ID, never the value."""
    value = _first(data, fields)
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value[:10]).date()
    except ValueError:
        raise TutorBirdSourceError(
            f"unreadable date in field {fields[0]!r} of Zapier record {record.get('id')}"
        ) from None


def _is_true(value: str | None) -> bool:
    """A Zapier yes/no value (``True``, ``"true"``, ``"yes"``, ...) as a bool."""
    return (value or "").lower() in {"true", "yes", "y", "1"}


def _cents(data: Mapping[str, str], field: str, record: Mapping[str, Any]) -> int:
    """A dollar amount as integer cents; missing counts as 0. Raises
    ``TutorBirdSourceError`` (naming the field and record ID, never the value) for a
    non-number, a negative amount, or fractions of a cent."""
    value = data.get(field)
    if value is None:
        return 0
    where = f"field {field!r} of Zapier record {record.get('id')}"
    try:
        cents = Decimal(value) * 100
    except InvalidOperation:
        raise TutorBirdSourceError(f"amount is not a number in {where}") from None
    if cents < 0 or cents != cents.to_integral_value():
        raise TutorBirdSourceError(f"negative or fractional-cent amount in {where}")
    return int(cents)
