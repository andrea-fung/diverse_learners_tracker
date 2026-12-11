"""The dashboard's Operations tab (docs/OPERATIONS_TAB.md): edit ``staff.yaml`` and
``payment_method.yaml``, and send notes to the developer.

The file logic is in ``config_edit``; sending notes in ``services.notes``. This only
asks the questions. Each file section keeps its edits in ``st.session_state`` until
**Save** (or **Cancel**), so nothing is written half-done.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st
from pydantic import ValidationError

from invoice_tracking.config_edit import (
    StaleFileError,
    next_staff_id,
    read_cash_families_file,
    read_staff_file,
    save_cash_families_file,
    save_staff_file,
    staff_problems,
)
from invoice_tracking.dashboard.view_model import family_choices, family_labels
from invoice_tracking.domain.enums import ReviewDecision
from invoice_tracking.domain.households import HouseholdIndex
from invoice_tracking.domain.models import Staff, Student
from invoice_tracking.settings import ConfigError, Settings, load_developer_email
from invoice_tracking.storage.sqlite_repository import SqliteRepository

#: Runs reconcile after a save, so the other tabs show the change at once.
Reconcile = Callable[[SqliteRepository], None]
#: The dashboard's searchable drop-down (``app._select``).
Select = Callable[..., Any]

STAFF_KEY = "ops-staff"
CASH_KEY = "ops-cash"
NOTE_TEXT_KEY = "ops-note-text"
NOTE_MESSAGE_KEY = "ops-note-message"
NOT_SET_UP = "Notes can't be sent yet: ask the developer to set them up."
SENT = "Sent to the developer."
NEEDS_RUN = "Saved. Lessons and payments use the new names after the next `invoice-tracking run`."


@dataclass
class _StaffEdits:
    """``staff.yaml`` being edited: the file as read, and the edits so far. The owner's
    name(s) aren't edited here: they're written back as read, and still checked against
    staff names."""

    mtime_ns: int | None
    owners: tuple[str, ...]
    read_staff: tuple[Staff, ...]
    staff: list[Staff]
    editing: str | None = None  # staff_id whose form is open
    rev: int = 0  # bumped to reset the inputs (after Cancel or an edit)

    @property
    def dirty(self) -> bool:
        return tuple(self.staff) != self.read_staff


@dataclass
class _CashEdits:
    """``payment_method.yaml`` being edited."""

    mtime_ns: int | None
    read_families: tuple[tuple[str, str], ...]
    families: list[tuple[str, str]] = field(default_factory=list)
    confirm_remove: str | None = None  # family_id waiting for "Remove" to be confirmed
    rev: int = 0

    @property
    def dirty(self) -> bool:
        return tuple(self.families) != self.read_families


def show_operations(
    *,
    settings: Settings,
    students: Sequence[Student],
    repository: SqliteRepository | None,
    reconcile: Reconcile,
    select: Select,
) -> None:
    """The tab: Staff, Cash and cheque families, Notes for the developer. With no
    database yet (``repository`` None) the files can still be edited; notes wait."""
    config_dir = settings.config_dir
    _staff_section(config_dir / "staff.yaml", repository, reconcile)
    st.divider()
    _cash_section(config_dir / "payment_method.yaml", students, repository, reconcile, select)
    st.divider()
    _notes_section(settings, repository)


# --------------------------------------------------------------------------- shared


def _heading(title: str, path: Path | None, help_text: str) -> None:
    st.markdown(
        f'<div class="it-section">{escape(title)}</div>'
        f'<div class="it-help">{escape(help_text)}</div>',
        unsafe_allow_html=True,
    )
    if path is not None:
        st.caption(str(path))


def _after_save(repository: SqliteRepository | None, reconcile: Reconcile) -> None:
    """Re-run reconcile so the other tabs show the change; a failure only warns (the
    file is saved either way), as for review decisions."""
    if repository is None:
        return
    try:
        reconcile(repository)
    except Exception as exc:
        st.session_state["reconcile_warning"] = (
            f"Saved, but the invoices couldn't be updated ({type(exc).__name__}); "
            "they will on the next `invoice-tracking run`."
        )


def _split(text: str) -> tuple[str, ...]:
    """A comma-separated list, trimmed, blanks and repeats left out."""
    return tuple(dict.fromkeys(p.strip() for p in text.split(",") if p.strip()))


# --------------------------------------------------------------------------- staff


def _staff_section(path: Path, repository: SqliteRepository | None, reconcile: Reconcile) -> None:
    _heading(
        "Staff",
        path,
        "Who teaches, as their names appear in the calendar, and their hourly wage.",
    )
    if message := st.session_state.pop(f"{STAFF_KEY}-saved", None):
        st.success(message)
    try:
        current = read_staff_file(path)
    except ConfigError as exc:
        st.error(f"staff.yaml can't be read, so it can't be edited here: {exc}")
        return
    edits: _StaffEdits | None = st.session_state.get(STAFF_KEY)
    if edits is None or (edits.mtime_ns != current.mtime_ns and not edits.dirty):
        edits = _StaffEdits(
            mtime_ns=current.mtime_ns,
            owners=current.owner_names,
            read_staff=current.staff,
            staff=list(current.staff),
        )
        st.session_state[STAFF_KEY] = edits

    show_former = st.toggle("Show former staff", key=f"{STAFF_KEY}-former")
    shown = [m for m in edits.staff if show_former or not m.has_left]
    if not shown:
        st.info("No staff yet. Add one below.")
    for member in shown:
        _staff_row(edits, member)

    if edits.editing is not None:
        open_member = next((m for m in edits.staff if m.staff_id == edits.editing), None)
        if open_member is not None:
            _staff_form(edits, open_member)
    else:
        with st.expander("Add staff member"):
            _staff_form(edits, None)

    if edits.dirty:
        save, cancel = st.columns(2)
        if save.button("Save", key=f"{STAFF_KEY}-save", type="primary"):
            _save_staff(path, edits, repository, reconcile)
        if cancel.button("Cancel", key=f"{STAFF_KEY}-cancel"):
            st.session_state.pop(STAFF_KEY, None)
            st.rerun()


def _staff_row(edits: _StaffEdits, member: Staff) -> None:
    wage = f"${member.hourly_wage:.2f}/h" if member.hourly_wage is not None else "wage not set"
    details = [wage]
    if member.aliases:
        details.append("also written " + ", ".join(member.aliases))
    style = ' style="opacity:.5"' if member.has_left else ""
    with st.container(border=True, key=f"{STAFF_KEY}-row-{member.staff_id}"):
        info, edit, leave = st.columns([5, 1, 2], vertical_alignment="center")
        info.markdown(
            f"<div{style}><b>{escape(member.name)}</b>"
            + (" (former staff)" if member.has_left else "")
            + f'<div class="it-help">{escape(" · ".join(details))}</div></div>',
            unsafe_allow_html=True,
        )
        if edit.button("Edit", key=f"{STAFF_KEY}-edit-{member.staff_id}"):
            edits.editing = member.staff_id
            edits.rev += 1
            st.rerun()
        label = "Mark as current" if member.has_left else "Mark as left"
        if leave.button(label, key=f"{STAFF_KEY}-left-{member.staff_id}"):
            _replace_staff(edits, member.model_copy(update={"has_left": not member.has_left}))
            st.rerun()


def _replace_staff(edits: _StaffEdits, member: Staff) -> None:
    edits.staff = [member if m.staff_id == member.staff_id else m for m in edits.staff]


def _staff_form(edits: _StaffEdits, member: Staff | None) -> None:
    """Add (``member`` None) or edit one staff member. Applies to the edits only;
    **Save** writes the file."""
    key = f"{STAFF_KEY}-form-{edits.rev}-{member.staff_id if member else 'new'}"
    with st.form(key, border=member is not None):
        if member is not None:
            st.markdown(f"**Edit {escape(member.name)}**")
        name = st.text_input(
            "Name",
            value=member.name if member else "",
            help="First and last name, as in the calendar's lesson titles.",
        )
        aliases = st.text_input(
            "Aliases",
            value=", ".join(member.aliases) if member else "",
            help="Other ways the calendar writes the name (nicknames, initials), "
            "comma-separated. Optional.",
        )
        wage = st.text_input(
            "Hourly wage ($)",
            value=f"{member.hourly_wage:.2f}" if member and member.hourly_wage is not None else "",
            help="Pay per hour taught, e.g. 25.00. Blank: wage not set, so their pay shows "
            "no amount owed.",
        )
        submitted = st.form_submit_button("Update" if member else "Add", type="primary")
    if member is not None and st.button("Stop editing", key=f"{key}-stop"):
        edits.editing = None
        edits.rev += 1
        st.rerun()
    if not submitted:
        return
    try:
        candidate = Staff.model_validate(
            {
                "staff_id": member.staff_id if member else next_staff_id(edits.staff),
                "name": name.strip(),
                "aliases": _split(aliases),
                "hourly_wage": _wage(wage),
                # Not in the form; any already in staff.yaml are kept.
                "payee_names": member.payee_names if member else (),
                "has_left": member.has_left if member else False,
            }
        )
    except (ValueError, ValidationError) as exc:
        st.error(_staff_error(exc))
        return
    roster = (
        [candidate if m.staff_id == candidate.staff_id else m for m in edits.staff]
        if member
        else [*edits.staff, candidate]
    )
    if problems := staff_problems(edits.owners, roster):
        st.error(" ".join(problems))
        return
    edits.staff = roster
    edits.editing = None
    edits.rev += 1
    st.rerun()


def _wage(text: str) -> Decimal | None:
    text = text.strip().lstrip("$").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError("The hourly wage must be a number, e.g. 25.00.") from None


def _staff_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        fields = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
        if "name" in fields:
            return "Every staff member needs a name."
        if "hourly_wage" in fields:
            return "The hourly wage must be 0 or more, with at most 2 decimals."
        return "Those details can't be saved."
    return str(exc)


def _save_staff(
    path: Path, edits: _StaffEdits, repository: SqliteRepository | None, reconcile: Reconcile
) -> None:
    try:
        save_staff_file(path, edits.owners, edits.staff, read_mtime_ns=edits.mtime_ns)
    except StaleFileError as exc:
        st.error(str(exc))
        return
    except ConfigError as exc:
        st.error(f"Not saved: {exc}")
        return
    st.session_state[f"{STAFF_KEY}-saved"] = (
        NEEDS_RUN if _names_changed(edits) else "Saved. Staff pay updated."
    )
    st.session_state.pop(STAFF_KEY, None)
    _after_save(repository, reconcile)
    st.rerun()


def _names_changed(edits: _StaffEdits) -> bool:
    """True if a change only takes effect when the next run reads the calendar and
    payment emails again: a new member, or a name, alias or payee name."""

    def names(staff: Sequence[Staff]) -> dict[str, tuple[object, ...]]:
        return {m.staff_id: (m.name, m.aliases, m.payee_names) for m in staff}

    return names(edits.staff) != names(edits.read_staff)


# --------------------------------------------------------------------------- cash families


def _cash_section(
    path: Path,
    students: Sequence[Student],
    repository: SqliteRepository | None,
    reconcile: Reconcile,
    select: Select,
) -> None:
    _heading(
        "Cash and cheque families",
        path,
        "Families who pay by cash or cheque. Once their invoice for a month is sent, a "
        "card in the Review queue waits until you click Paid.",
    )
    if message := st.session_state.pop(f"{CASH_KEY}-saved", None):
        st.success(message)
    try:
        current = read_cash_families_file(path)
    except ConfigError as exc:
        st.error(f"payment_method.yaml can't be read, so it can't be edited here: {exc}")
        return
    edits: _CashEdits | None = st.session_state.get(CASH_KEY)
    if edits is None or (edits.mtime_ns != current.mtime_ns and not edits.dirty):
        edits = _CashEdits(
            mtime_ns=current.mtime_ns,
            read_families=current.families,
            families=list(current.families),
        )
        st.session_state[CASH_KEY] = edits

    index = HouseholdIndex.build(students)
    labels = family_labels(students)

    def label(family_id: str) -> str:
        household = index.household_for_family(family_id)
        found = labels.get(household) if household else None
        return found or f"Family not found ({family_id})"

    if not edits.families:
        st.info("No family pays by cash or cheque. Add one below.")
    for n, (family_id, note) in enumerate(list(edits.families)):
        with st.container(border=True, key=f"{CASH_KEY}-row-{n}"):
            info, note_col, remove = st.columns([3, 3, 1], vertical_alignment="center")
            info.markdown(f"**{escape(label(family_id))}**")
            new_note = note_col.text_input(
                "Note",
                value=note,
                key=f"{CASH_KEY}-note-{edits.rev}-{family_id}",
                help="For you only: the tracker ignores it.",
            )
            if new_note.strip() != note:
                edits.families[n] = (family_id, new_note.strip())
            if remove.button("Remove", key=f"{CASH_KEY}-remove-{family_id}"):
                edits.confirm_remove = family_id
                st.rerun()
            if edits.confirm_remove == family_id:
                _confirm_remove(edits, family_id, label(family_id), index, repository)

    listed = {index.household_for_family(f) or f for f, _ in edits.families}
    with st.expander("Add family"):
        choices = family_choices(students, exclude=listed)
        if not choices:
            st.caption(
                "No family to add. New students appear after the next `invoice-tracking run`."
            )
        else:
            names = {c.household_id: c.label for c in choices}
            chosen = select(
                "Family",
                list(names),
                format_func=lambda h: names[h],
                key=f"{CASH_KEY}-add-family-{edits.rev}",
            )
            st.caption(
                "Type part of the parent's or a student's name. Not there? New students "
                "appear after the next `invoice-tracking run`."
            )
            if chosen is not None:
                note = st.text_input(
                    "Note",
                    value=names[chosen],
                    key=f"{CASH_KEY}-add-note-{edits.rev}-{chosen}",
                    help="For you only: the tracker ignores it.",
                )
                if st.button("Add family", key=f"{CASH_KEY}-add", type="primary"):
                    edits.families.append((chosen, note.strip()))
                    edits.rev += 1
                    st.rerun()

    if edits.dirty:
        save, cancel = st.columns(2)
        if save.button("Save", key=f"{CASH_KEY}-save", type="primary"):
            _save_cash(path, edits, repository, reconcile)
        if cancel.button("Cancel", key=f"{CASH_KEY}-cancel"):
            st.session_state.pop(CASH_KEY, None)
            st.rerun()


def _pending_cash_cards(
    family_id: str, index: HouseholdIndex, repository: SqliteRepository | None
) -> int:
    if repository is None:
        return 0
    household = index.household_for_family(family_id) or family_id
    prefix = f"cash_payment:{household}:"
    return sum(
        1
        for item in repository.list_review_items()  # pending only
        if item.source.source_id.startswith(prefix) and item.decision is ReviewDecision.PENDING
    )


def _confirm_remove(
    edits: _CashEdits,
    family_id: str,
    family: str,
    index: HouseholdIndex,
    repository: SqliteRepository | None,
) -> None:
    pending = _pending_cash_cards(family_id, index, repository)
    if pending:
        months = "1 month" if pending == 1 else f"{pending} months"
        st.warning(
            f"{family} has {months} not marked paid. Their cards stay in the Review queue "
            "until answered."
        )
    else:
        st.warning(f"Remove {family} from the cash and cheque families?")
    yes, no = st.columns(2)
    if yes.button("Yes, remove", key=f"{CASH_KEY}-remove-yes-{family_id}", type="primary"):
        edits.families = [(f, n) for f, n in edits.families if f != family_id]
        edits.confirm_remove = None
        edits.rev += 1
        st.rerun()
    if no.button("Keep", key=f"{CASH_KEY}-remove-no-{family_id}"):
        edits.confirm_remove = None
        st.rerun()


def _save_cash(
    path: Path, edits: _CashEdits, repository: SqliteRepository | None, reconcile: Reconcile
) -> None:
    try:
        save_cash_families_file(path, edits.families, read_mtime_ns=edits.mtime_ns)
    except StaleFileError as exc:
        st.error(str(exc))
        return
    except ConfigError as exc:
        st.error(f"Not saved: {exc}")
        return
    st.session_state[f"{CASH_KEY}-saved"] = "Saved. The Review queue and Invoices are updated."
    st.session_state.pop(CASH_KEY, None)
    _after_save(repository, reconcile)
    st.rerun()


# --------------------------------------------------------------------------- notes


def _notes_section(settings: Settings, repository: SqliteRepository | None) -> None:
    _heading(
        "Notes for the developer",
        None,
        "A problem, or a change you'd like? Write it here and it's emailed to the developer.",
    )
    from invoice_tracking.connectors.email.oauth import token_account
    from invoice_tracking.services.notes import notes_problem

    try:
        address = load_developer_email(settings.config_dir / "notes.yaml", settings.manager_email)
    except ConfigError:
        address = None
    problem = notes_problem(address, token_account(settings.gmail_notes_token))
    if repository is None:
        problem = problem or "no database yet"

    if message := st.session_state.pop(NOTE_MESSAGE_KEY, None):
        kind, text = message
        (st.success if kind == "ok" else st.error)(text)

    if repository is not None:
        for note in repository.list_unsent_notes():
            reason = note.last_error or "sending was interrupted"
            with st.container(border=True, key=f"ops-unsent-{note.note_id}"):
                st.warning(f"This note wasn't sent: {reason}.")
                st.markdown(
                    f'<div class="it-help">Written {note.written_at.astimezone():%a %d %b, %H:%M}'
                    f"</div><blockquote>{escape(note.text)}</blockquote>",
                    unsafe_allow_html=True,
                )
                st.button(
                    "Retry",
                    key=f"ops-note-retry-{note.note_id}",
                    disabled=problem is not None,
                    on_click=_retry,
                    args=(settings, address, note.note_id),
                )

    st.text_area(
        "What should the developer know or change?",
        key=NOTE_TEXT_KEY,
        height=150,
        disabled=problem is not None,
    )
    if problem is not None:
        st.caption(NOT_SET_UP)
    st.button(
        "Send",
        key="ops-note-send",
        type="primary",
        disabled=problem is not None,
        on_click=_send,
        args=(settings, address),
    )


def _notes_sender(settings: Settings, address: str) -> Any:
    from invoice_tracking.connectors.email import gmail_notes_sender

    return gmail_notes_sender.GmailNotesSender(
        token_path=settings.gmail_notes_token, developer_email=address
    )


def _repo(settings: Settings) -> SqliteRepository:
    from invoice_tracking.storage.db import make_engine

    return SqliteRepository(make_engine(settings.db_path))


def _send(settings: Settings, address: str | None) -> None:
    """**Send** (a callback, so the box can be emptied before it's drawn again)."""
    from invoice_tracking.services.notes import send_note

    text = str(st.session_state.get(NOTE_TEXT_KEY) or "")
    if not text.strip():
        st.session_state[NOTE_MESSAGE_KEY] = ("error", "Write something first.")
        return
    if address is None:
        st.session_state[NOTE_MESSAGE_KEY] = ("error", NOT_SET_UP)
        return
    sent = send_note(_repo(settings), _notes_sender(settings, address), text, now=datetime.now(UTC))
    st.session_state[NOTE_TEXT_KEY] = ""  # a failed note is kept below, with Retry
    if sent:
        st.session_state[NOTE_MESSAGE_KEY] = ("ok", SENT)


def _retry(settings: Settings, address: str | None, note_id: str) -> None:
    from invoice_tracking.services.notes import retry_note

    if address is None:
        return
    if retry_note(_repo(settings), _notes_sender(settings, address), note_id):
        st.session_state[NOTE_MESSAGE_KEY] = ("ok", SENT)
