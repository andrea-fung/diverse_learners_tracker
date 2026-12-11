"""The Operations tab (docs/OPERATIONS_TAB.md): staff, cash and cheque families, and
notes for the developer. Streamlit AppTest; never calls Google."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

import invoice_tracking.dashboard.app as dashboard_app
from invoice_tracking.connectors.email import gmail_notes_sender
from invoice_tracking.connectors.email.oauth import save_token_account
from invoice_tracking.dashboard.operations import NEEDS_RUN, NOT_SET_UP, SENT
from invoice_tracking.domain.enums import Source
from invoice_tracking.domain.models import SourceRef, Student
from invoice_tracking.settings import (
    get_settings,
    load_cash_families_with_notes,
    load_owner_names,
    load_staff_roster,
)
from invoice_tracking.storage.db import init_db, make_engine
from invoice_tracking.storage.sqlite_repository import SqliteRepository

APP = str(Path(dashboard_app.__file__))


def _student(sid: str, name: str, family: str, parent: str) -> Student:
    return Student(
        student_id=sid,
        display_name=name,
        family_id=family,
        family_name=parent,
        source=SourceRef(source=Source.TUTORBIRD_ZAPIER_TABLES, source_id=sid),
    )


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config_dir: Path) -> SqliteRepository:
    db = tmp_path / "ops.db"
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(db))
    monkeypatch.setenv("INVOICE_TRACKING_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("INVOICE_TRACKING_GMAIL_NOTES_TOKEN", str(tmp_path / "notes_token.json"))
    get_settings.cache_clear()
    engine = make_engine(db)
    init_db(engine)
    r = SqliteRepository(engine)
    r.upsert_students(
        [
            _student("s1", "Alex Example", "fam-a", "Pat Example"),
            _student("s2", "Jordan Sample", "fam-b", "Sam Sample"),
        ]
    )
    return r


def _run() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    return at


def _ops_text(at: AppTest) -> str:
    tab = at.tabs[3]
    return " ".join(
        [m.value for m in tab.markdown]
        + [c.value for c in tab.caption]
        + [i.value for i in tab.info]
        + [w.value for w in tab.warning]
    )


def test_operations_tab_is_last(repo: SqliteRepository) -> None:
    at = _run()
    assert [t.label for t in at.tabs] == [
        "Review queue",
        "Invoices",
        "Staff pay",
        "Operations",
    ]
    text = _ops_text(at)
    assert "Andrea Fong" in text  # staff.yaml (the example roster)
    assert "No family pays by cash or cheque" in text


def test_add_a_staff_member_and_save(repo: SqliteRepository, config_dir: Path) -> None:
    at = _run()
    assert not [t for t in at.text_input if "Owner" in t.label]  # not edited in the tab
    (name,) = [t for t in at.text_input if t.label == "Name"]
    name.input("Kim Lee")
    (wage,) = [t for t in at.text_input if t.label == "Hourly wage ($)"]
    wage.input("27.50")
    (add,) = [b for b in at.button if b.label == "Add"]
    add.click().run()
    assert not at.exception
    assert "Kim Lee" in _ops_text(at)
    at.button(key="ops-staff-save").click().run()
    assert not at.exception
    assert [s.value for s in at.tabs[3].success] == [NEEDS_RUN]
    roster = load_staff_roster(config_dir / "staff.yaml")
    (kim,) = [s for s in roster if s.name == "Kim Lee"]
    assert (kim.staff_id, kim.hourly_wage) == ("staff-004", Decimal("27.50"))
    assert (config_dir / "backup").is_dir()
    assert load_owner_names(config_dir / "staff.yaml") == ("Pat Owner",)  # kept as read


def test_a_duplicate_name_is_refused_on_the_form(repo: SqliteRepository) -> None:
    at = _run()
    (name,) = [t for t in at.text_input if t.label == "Name"]
    name.input("andrea  FONG")
    (add,) = [b for b in at.button if b.label == "Add"]
    add.click().run()
    assert any("used for two staff members" in e.value for e in at.error)
    assert not [b for b in at.button if b.key == "ops-staff-save"]  # nothing to save


def test_mark_as_left_hides_until_show_former_staff(
    repo: SqliteRepository, config_dir: Path
) -> None:
    at = _run()
    assert not [b for b in at.button if b.key and b.key.startswith("ops-staff-remove")]
    at.button(key="ops-staff-left-staff-002").click().run()
    assert "Robert Fong" not in _ops_text(at)
    at.toggle(key="ops-staff-former").set_value(True).run()
    assert "Robert Fong</b> (former staff)" in _ops_text(at)
    assert at.button(key="ops-staff-left-staff-002").label == "Mark as current"
    at.button(key="ops-staff-save").click().run()
    assert not at.exception
    assert [s.value for s in at.tabs[3].success] == ["Saved. Staff pay updated."]
    roster = {s.staff_id: s for s in load_staff_roster(config_dir / "staff.yaml")}
    assert roster["staff-002"].has_left


def test_cancel_throws_the_edits_away(repo: SqliteRepository, config_dir: Path) -> None:
    before = (config_dir / "staff.yaml").read_text()
    at = _run()
    at.button(key="ops-staff-left-staff-002").click().run()
    at.button(key="ops-staff-cancel").click().run()
    assert "Robert Fong" in _ops_text(at)
    assert (config_dir / "staff.yaml").read_text() == before


def test_add_a_cash_family_by_name_and_remove_it(repo: SqliteRepository, config_dir: Path) -> None:
    path = config_dir / "payment_method.yaml"
    at = _run()
    box = at.selectbox(key="ops-cash-add-family-0")
    assert box.options == ["Pat Example (Alex Example)", "Sam Sample (Jordan Sample)"]
    box.select("fam-b").run()
    at.button(key="ops-cash-add").click().run()
    at.button(key="ops-cash-save").click().run()
    assert not at.exception
    saved = [s.value for s in at.tabs[3].success]
    assert saved == ["Saved. The Review queue and Invoices are updated."]
    assert load_cash_families_with_notes(path) == (("fam-b", "Sam Sample (Jordan Sample)"),)
    # the listed family is labelled by name and no longer offered
    assert "Sam Sample (Jordan Sample)" in _ops_text(at)
    assert at.selectbox(key="ops-cash-add-family-0").options == ["Pat Example (Alex Example)"]

    at.button(key="ops-cash-remove-fam-b").click().run()
    assert any("Remove Sam Sample (Jordan Sample)" in w.value for w in at.warning)
    at.button(key="ops-cash-remove-yes-fam-b").click().run()
    at.button(key="ops-cash-save").click().run()
    assert load_cash_families_with_notes(path) == ()


def test_an_unknown_family_id_is_still_listed(repo: SqliteRepository, config_dir: Path) -> None:
    (config_dir / "payment_method.yaml").write_text('cash_or_cheque:\n  - family_id: "fml_GONE"\n')
    assert "Family not found (fml_GONE)" in _ops_text(_run())


def test_a_broken_file_shows_its_error_and_the_rest_still_works(
    repo: SqliteRepository, config_dir: Path
) -> None:
    (config_dir / "staff.yaml").write_text("staff: [unclosed\n")
    at = _run()
    assert any("staff.yaml can't be read" in e.value for e in at.error)
    assert not [b for b in at.button if b.key == "ops-staff-save"]
    assert at.selectbox(key="ops-cash-add-family-0")  # cash families still editable


def test_notes_are_off_until_set_up_and_never_show_the_address(
    repo: SqliteRepository, config_dir: Path
) -> None:
    (config_dir / "notes.yaml").write_text('developer_email: "dev@example.test"\n')
    at = _run()  # address set, but no notes sign-in
    assert at.text_area(key="ops-note-text").disabled
    assert at.button(key="ops-note-send").disabled
    assert NOT_SET_UP in _ops_text(at)
    assert "dev@example.test" not in _ops_text(at)


class _Sender:
    fail = False
    sent: ClassVar[list[str]] = []

    def __init__(self, *, token_path: Path, developer_email: str) -> None:
        assert developer_email == "dev@example.test"

    def send(self, subject: str, body: str) -> str:
        if _Sender.fail:
            raise OSError("offline")
        _Sender.sent.append(subject)
        return "id"


@pytest.fixture
def notes_ready(
    repo: SqliteRepository, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> type[_Sender]:
    (config_dir / "notes.yaml").write_text('developer_email: "dev@example.test"\n')
    token = tmp_path / "notes_token.json"
    token.write_text('{"token": "x"}')
    save_token_account(token, "dev@example.test")
    monkeypatch.setattr(gmail_notes_sender, "GmailNotesSender", _Sender)
    _Sender.fail, _Sender.sent = False, []
    return _Sender


def test_a_sent_note_says_so_and_is_not_listed(
    notes_ready: type[_Sender], repo: SqliteRepository
) -> None:
    at = _run()
    at.text_area(key="ops-note-text").input("Please show last month first.").run()
    at.button(key="ops-note-send").click().run()
    assert not at.exception
    assert notes_ready.sent == ["[DL Tracker note] Please show last month first."]
    assert SENT in [s.value for s in at.tabs[3].success]
    assert at.text_area(key="ops-note-text").value == ""
    assert repo.list_unsent_notes() == []
    assert "Please show last month first." not in _ops_text(at)


def test_a_failed_note_warns_with_retry_until_sent(
    notes_ready: type[_Sender], repo: SqliteRepository
) -> None:
    notes_ready.fail = True
    at = _run()
    at.text_area(key="ops-note-text").input("Aiden pays by e-transfer now.").run()
    at.button(key="ops-note-send").click().run()
    assert any("This note wasn't sent" in w.value for w in at.warning)
    assert "Aiden pays by e-transfer now." in _ops_text(at)

    at = _run()  # the dashboard closed and opened again: still there
    assert any("couldn't reach Gmail" in w.value for w in at.warning)
    (note,) = repo.list_unsent_notes()
    notes_ready.fail = False
    at.button(key=f"ops-note-retry-{note.note_id}").click().run()
    assert not at.exception
    assert SENT in [s.value for s in at.tabs[3].success]
    assert not [w for w in at.warning if "wasn't sent" in w.value]
    assert repo.list_unsent_notes() == []
