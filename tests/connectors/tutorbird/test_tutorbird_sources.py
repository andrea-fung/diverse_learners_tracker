from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from invoice_tracking.connectors.tutorbird.zapier_tables import (
    INVOICE_TABLE_FIELDS,
    ZAPIER_INVOICE_FIELDS,
    ZAPIER_STUDENT_FIELDS,
    TutorBirdSourceError,
    ZapierTableIds,
    ZapierTablesSource,
)
from invoice_tracking.domain.enums import Source
from tests.fakes import FakeTutorBirdSource
from tests.fakes.fixtures import FIXTURES_DIR, load_json


def _zapier(tmp_path: Path) -> ZapierTablesSource:
    def runner(args: Sequence[str], env: Mapping[str, str]) -> str:
        fixture = {"inv": "invoices", "stu": "students"}[args[-1]]  # no payments fixture yet
        return (FIXTURES_DIR / f"zapier_tables/{fixture}_bridge_output.json").read_text()

    return ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr("fake-client-id"),
        client_secret=SecretStr("fake-s3cr3t-value"),
        runner=runner,
    )


def test_fake_source_serves_fixtures_and_filters_by_date() -> None:
    source = FakeTutorBirdSource.from_fixtures()
    assert len(list(source.fetch_students())) == 4
    assert len(list(source.fetch_invoices(since=date(2026, 11, 1)))) == 1


def test_bridge_output_fixture_is_a_record_list() -> None:
    records = load_json("zapier_tables/invoices_bridge_output.json")
    assert isinstance(records, list)
    assert all({"id", "data"} <= set(r) for r in records)


def test_invoice_table_fixture_has_exactly_the_18_real_fields() -> None:
    records = load_json("zapier_tables/invoices_bridge_output.json")
    assert len(INVOICE_TABLE_FIELDS) == 18
    assert all(set(r["data"]) == set(INVOICE_TABLE_FIELDS) for r in records)


def test_zapier_invoice_map_uses_only_real_fields() -> None:
    assert set(ZAPIER_INVOICE_FIELDS.values()) <= set(INVOICE_TABLE_FIELDS)


def test_every_source_maps_the_family() -> None:
    assert ZAPIER_STUDENT_FIELDS["family_id"] == ("TutorBird Family ID",)
    assert ZAPIER_INVOICE_FIELDS["family_id"] == "Family ID"


def test_student_table_fixture_has_every_mapped_field() -> None:
    records = load_json("zapier_tables/students_bridge_output.json")
    mapped = {field for fields in ZAPIER_STUDENT_FIELDS.values() for field in fields}
    for record in records:
        assert mapped <= set(record["data"])


def test_zapier_source_does_not_expose_secret_in_repr(tmp_path: Path) -> None:
    assert "fake-s3cr3t-value" not in repr(vars(_zapier(tmp_path)))


def test_zapier_tables_fetch_invoices(tmp_path: Path) -> None:
    invoices = list(_zapier(tmp_path).fetch_invoices())
    assert [i.invoice_id for i in invoices] == ["inv_fake0001", "inv_fake0002"]
    assert [i.amount_cents for i in invoices] == [28000, 9550]  # "New charges" in cents
    assert invoices[0].issued_on == date(2026, 10, 15)
    assert invoices[1].due_on is None


def test_zapier_tables_fetch_students(tmp_path: Path) -> None:
    students = list(_zapier(tmp_path).fetch_students())
    assert [s.student_id for s in students] == ["sss_fake0001", "sss_fake0002"]
    assert {s.family_id for s in students} == {"fff_fake0001"}  # siblings
    assert students[0].display_name == "Alex Example"  # "First Name" + "Last Name"
    assert students[0].family_email == "parent@example.test"
    assert students[0].started_on is None  # "" is missing
    assert students[1].family_email is None  # null, and "Email" holds a phone number
    assert students[1].active is False
    assert students[1].inactive_on == date(2026, 10, 20)
    assert students[1].started_on == date(2025, 9, 1)
    assert students[0].parent_contact_name == "Pat Example"
    assert students[0].family_name == "Pat Example"
    assert all(s.source.source is Source.TUTORBIRD_ZAPIER_TABLES for s in students)


# ---- edge rules, with records built in the test (fictional)


def _source_with(records: list[dict[str, Any]], tmp_path: Path) -> ZapierTablesSource:
    calls: list[Sequence[str]] = []

    def runner(args: Sequence[str], env: Mapping[str, str]) -> str:
        calls.append(args)
        return json.dumps(records)

    source = ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr("fake-client-id"),
        client_secret=SecretStr("fake-s3cr3t-value"),
        runner=runner,
    )
    source.calls = calls  # type: ignore[attr-defined]
    return source


def _record(record_id: str, **data: Any) -> dict[str, Any]:
    return {"id": record_id, "data": data}


def test_students_bridge_is_called_for_the_students_table_without_secrets(
    tmp_path: Path,
) -> None:
    source = _source_with([], tmp_path)
    assert list(source.fetch_students()) == []
    (args,) = source.calls  # type: ignore[attr-defined]
    assert list(args) == ["node", "read.mjs", "--table", "stu"]
    assert not any("fake" in a for a in args)  # no client ID or secret on the command line


def test_record_without_student_id_is_skipped_and_duplicates_keep_the_first(
    tmp_path: Path,
) -> None:
    records = [
        _record("r0", **{"TutorBird Student ID": None, "First Name": None}),  # all null
        _record("r1", **{"TutorBird Student ID": " s1 ", "First Name": "Alex"}),
        _record("r2", **{"TutorBird Student ID": "s1", "First Name": "Someone else"}),
    ]
    students = list(_source_with(records, tmp_path).fetch_students())
    assert [(s.student_id, s.display_name) for s in students] == [("s1", "Alex")]


def test_status_email_and_name_rules(tmp_path: Path) -> None:
    records = [
        _record(
            "r1",
            **{
                "TutorBird Student ID": "s1",
                " First Name ": "Robin",  # padded key
                "Status": "ACTIVE",
                "Parent Contact 1 Email": "  ",
                "Email": "Robin.Parent@Example.TEST",  # fallback, lower-cased
            },
        ),
        _record("r2", **{"TutorBird Student ID": "s2", "Status": ""}),  # no status, no name
    ]
    first, second = _source_with(records, tmp_path).fetch_students()
    assert first.display_name == "Robin"
    assert first.active is True
    assert first.family_email == "robin.parent@example.test"
    assert second.active is False  # missing Status: never a false reminder
    assert second.display_name == "s2"  # no name at all: falls back to the ID


def test_dates_are_taken_as_written_not_shifted_by_timezone(tmp_path: Path) -> None:
    records = [
        _record(
            "r1",
            **{
                "TutorBird Student ID": "s1",
                "Date Started": "2026-01-01T00:00:00Z",
                "Inactive Date": "2026-03-15",
            },
        )
    ]
    (student,) = _source_with(records, tmp_path).fetch_students()
    assert student.started_on == date(2026, 1, 1)  # not Dec 31 in Vancouver
    assert student.inactive_on == date(2026, 3, 15)


def test_unreadable_date_names_the_field_but_not_the_value(tmp_path: Path) -> None:
    records = [_record("r1", **{"TutorBird Student ID": "s1", "Date Started": "soon-ish"})]
    with pytest.raises(TutorBirdSourceError, match="Date Started") as exc:
        list(_source_with(records, tmp_path).fetch_students())
    assert "soon-ish" not in str(exc.value)


@pytest.mark.parametrize("output", ["not json", '{"id": "r1"}', '[{"id": "r1"}]'])
def test_bad_bridge_output_is_rejected(tmp_path: Path, output: str) -> None:
    source = ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr("x"),
        client_secret=SecretStr("y"),
        runner=lambda args, env: output,
    )
    with pytest.raises(TutorBirdSourceError):
        list(source.fetch_students())


def test_missing_table_id_is_a_clear_error(tmp_path: Path) -> None:
    source = ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", ""),
        client_id=SecretStr("x"),
        client_secret=SecretStr("y"),
        runner=lambda args, env: "[]",
    )
    with pytest.raises(TutorBirdSourceError, match="Table ID is not set"):
        list(source.fetch_students())


def test_default_runner_explains_missing_node_modules(tmp_path: Path) -> None:
    source = ZapierTablesSource(
        bridge_dir=tmp_path,  # empty folder: no node_modules
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr("x"),
        client_secret=SecretStr("y"),
    )
    with pytest.raises(TutorBirdSourceError, match=r"npm install|Node\.js"):
        list(source.fetch_students())


# ---- invoices: edge rules, with records built in the test (fictional)


def _invoice(record_id: str, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ID": f"inv_{record_id}",
        "Invoice number": f"no_{record_id}",
        "Family ID": "fam-a",
        "Create date": "2026-11-01T06:00:00Z",  # real shape: midnight US Central
        "Due date": None,
        "New charges": 280,
        "Void": False,
    }
    data.update(overrides)
    return _record(record_id, **data)


def test_invoice_dates_are_taken_as_written_not_shifted_to_vancouver(tmp_path: Path) -> None:
    records = [_invoice("a", **{"Due date": "2026-11-15T06:00:00Z"})]
    (invoice,) = _source_with(records, tmp_path).fetch_invoices()
    assert invoice.issued_on == date(2026, 11, 1)  # Vancouver time would say Oct 31
    assert invoice.due_on == date(2026, 11, 15)


def test_void_and_incomplete_invoices_are_skipped(tmp_path: Path) -> None:
    records = [
        _invoice("ok"),
        _invoice("void", Void=True),
        _invoice("void2", Void="true"),
        _invoice("nofam", **{"Family ID": ""}),
        _invoice("nodate", **{"Create date": None}),
    ]
    invoices = list(_source_with(records, tmp_path).fetch_invoices())
    assert [i.invoice_id for i in invoices] == ["inv_ok"]


def test_invoices_since_filters_on_the_issue_date_and_sort_oldest_first(
    tmp_path: Path,
) -> None:
    records = [
        _invoice("dec", **{"Create date": "2026-12-01T06:00:00Z"}),
        _invoice("oct", **{"Create date": "2026-10-01T05:00:00Z"}),
        _invoice("nov", **{"Create date": "2026-11-01T06:00:00Z"}),
    ]
    source = _source_with(records, tmp_path)
    assert [i.invoice_id for i in source.fetch_invoices()] == ["inv_oct", "inv_nov", "inv_dec"]
    since = [i.invoice_id for i in source.fetch_invoices(since=date(2026, 11, 1))]
    assert since == ["inv_nov", "inv_dec"]


@pytest.mark.parametrize(
    ("charges", "cents"), [(280, 28000), (95.5, 9550), ("120.25", 12025), (None, 0)]
)
def test_new_charges_dollars_become_cents(tmp_path: Path, charges: Any, cents: int) -> None:
    (invoice,) = _source_with(
        [_invoice("a", **{"New charges": charges})], tmp_path
    ).fetch_invoices()
    assert invoice.amount_cents == cents
    assert invoice.currency == "CAD"
    assert invoice.student_id is None  # the Table only has the family


@pytest.mark.parametrize("charges", [-10, 1.005, "abc"])
def test_bad_amounts_name_the_field_but_not_the_value(tmp_path: Path, charges: Any) -> None:
    source = _source_with([_invoice("a", **{"New charges": charges})], tmp_path)
    with pytest.raises(TutorBirdSourceError, match="New charges") as exc:
        list(source.fetch_invoices())
    assert str(charges) not in str(exc.value)


def test_bridge_gets_the_zapier_credentials_in_its_environment(tmp_path: Path) -> None:
    """The credentials come from the settings (the data home's .env), not from a .env
    the bridge finds itself, and never go on the command line."""
    seen: list[tuple[Sequence[str], Mapping[str, str]]] = []

    def runner(args: Sequence[str], env: Mapping[str, str]) -> str:
        seen.append((args, env))
        return "[]"

    ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr("fake-client-id"),
        client_secret=SecretStr("fake-s3cr3t-value"),
        runner=runner,
    ).fetch_students()
    args, env = seen[0]
    assert env["INVOICE_TRACKING_ZAPIER_CLIENT_ID"] == "fake-client-id"
    assert env["INVOICE_TRACKING_ZAPIER_CLIENT_SECRET"] == "fake-s3cr3t-value"  # noqa: S105
    assert not any("s3cr3t" in a or "fake-client-id" in a for a in args)


def test_missing_zapier_credentials_name_the_data_home_env(tmp_path: Path) -> None:
    source = ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu"),
        client_id=SecretStr(""),
        client_secret=SecretStr("fake-s3cr3t-value"),
        runner=lambda args, env: "[]",
    )
    with pytest.raises(TutorBirdSourceError, match=r"data home's \.env"):
        list(source.fetch_students())


# ---- attendance Table (Tutorbird_attendance) -------------------------------------------


def _attendance_source(records: list[dict[str, Any]], tmp_path: Path) -> ZapierTablesSource:
    return ZapierTablesSource(
        bridge_dir=tmp_path,
        table_ids=ZapierTableIds("inv", "stu", "att"),
        client_id=SecretStr("fake-client-id"),
        client_secret=SecretStr("fake-s3cr3t-value"),
        runner=lambda args, env: json.dumps(records),
    )


def test_attendance_rows_latest_wins_and_incomplete_skipped(tmp_path: Path) -> None:
    records = [
        _record(
            "1",
            event_id="evt_a",
            student_id="s1",
            family_id="f1",
            event_date="2026-11-05T18:00:00Z",
            attendance="Unrecorded",
        ),
        _record(
            "2",
            event_id="evt_a",
            student_id="s1",
            family_id="f1",
            event_date="2026-11-05T18:00:00Z",
            attendance="Absent, notice given",
        ),
        _record("3", event_id="evt_b", student_id="s2", event_date="2026-11-06"),
        _record("4", event_id="evt_c", event_date="2026-11-06"),  # no student
        _record("5", event_id="evt_d", student_id="s3"),  # no date
    ]
    rows = {a.event_id: a for a in _attendance_source(records, tmp_path).fetch_attendance()}
    assert set(rows) == {"evt_a", "evt_b"}
    assert rows["evt_a"].notice_given
    assert rows["evt_a"].event_at is not None
    assert rows["evt_b"].event_at is None  # date only
    assert rows["evt_b"].attendance == ""


def test_no_attendance_table_reads_nothing(tmp_path: Path) -> None:
    source = _source_with([], tmp_path)  # no attendance Table ID
    assert source.fetch_attendance() == []
    assert source.calls == []  # type: ignore[attr-defined]


def test_unreadable_attendance_date(tmp_path: Path) -> None:
    records = [_record("9", student_id="s1", event_date="next Tuesday")]
    with pytest.raises(TutorBirdSourceError, match="event_date") as err:
        _attendance_source(records, tmp_path).fetch_attendance()
    assert "Tuesday" not in str(err.value)


def test_invoice_start_date_is_its_billing_period(tmp_path: Path) -> None:
    invoices = list(_zapier(tmp_path).fetch_invoices())
    assert [i.period_start for i in invoices] == [date(2026, 10, 1), date(2026, 10, 1)]
