"""Streamlit tracker dashboard. Run with ``invoice-tracking dashboard`` (or ``make dashboard``).

Local only (http://localhost:8501). Reads the store through ``view_model``. It writes
review decisions, and from the Operations tab (``operations``) ``staff.yaml``,
``payment_method.yaml`` and notes waiting to be sent to the developer. Every 60 s it
checks ``last_sync_at`` and reruns the page when new data has arrived.

It shows the data saved by the last ``sync`` / ``reconcile``. Only when there is no
database yet does it show fictional placeholder data, with a banner.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st

from invoice_tracking.dashboard.operations import show_operations
from invoice_tracking.dashboard.view_model import (
    CASH_PAYMENT_KIND,
    EMAIL_TYPO_KIND,
    FORMER_CASH_PAYMENT_KIND,
    LESSON_KIND,
    MONTHS_FROM_EMAIL_KIND,
    PARENT_NAME_KIND,
    PAYER_NOT_ON_FILE_KIND,
    PAYER_SEVERAL_KIND,
    STATUS_LABELS,
    DashboardData,
    EmailPreview,
    InvoiceMatrix,
    MatrixCell,
    ReviewRow,
    StaffMatrix,
    load_dashboard_data,
    money,
    placeholder_data,
)
from invoice_tracking.domain.households import normalize_email
from invoice_tracking.domain.models import OWNER_TARGET
from invoice_tracking.ports.clock import SystemClock
from invoice_tracking.services.reconciliation import ReconciliationService
from invoice_tracking.services.review import (
    LinkedStudent,
    add_parent_name,
    dismiss_cash_payment,
    dismiss_email_typo,
    dismiss_parent_name,
    mark_cash_paid,
    reject_not_invoice,
    resolve_family_payer,
    resolve_guessed_months,
    resolve_lesson_teacher,
    resolve_no_attachment,
    resolve_other_family_student,
    resolve_several_families,
    resolve_staff_payment,
    resolve_unknown_recipient,
    resolve_which_student,
)
from invoice_tracking.settings import (
    get_settings,
    load_cash_families,
    load_config,
    load_rules,
    unmigrated_files,
    unmigrated_message,
)
from invoice_tracking.storage.db import (
    SCHEMA_VERSION,
    current_schema_version,
    init_db,
    make_engine,
)
from invoice_tracking.storage.sqlite_repository import SqliteRepository

REFRESH_SECONDS = 60


def _repository() -> SqliteRepository:
    return SqliteRepository(make_engine(get_settings().db_path))


def _load() -> DashboardData:
    engine = make_engine(get_settings().db_path)
    version = current_schema_version(engine)
    if version is None:  # no database yet
        return placeholder_data(date.today())
    if version < SCHEMA_VERSION:  # an older database: add the new tables (safe to repeat)
        init_db(engine)
    rules = load_rules(get_settings().config_dir / "rules.yaml")
    return load_dashboard_data(
        SqliteRepository(engine),
        billing_month=rules.invoices.billing_month,
        matrix_months=rules.dashboard.matrix_months,
        first_month=rules.dashboard.first_month,
        staff_weeks=rules.dashboard.staff_weeks,
        cash_families=load_cash_families(get_settings().config_dir / "payment_method.yaml"),
    )


def _rows(items: Any) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        row = asdict(item)
        if "status" in row:
            row["status"] = STATUS_LABELS[row["status"]]
        rows.append(row)
    return rows


#: Styles for the review cards. Neutral, semi-transparent colours so they read well in
#: both the light and dark themes.
_CARD_CSS = """
<style>
.it-email { border: 1px solid rgba(128,128,128,.28); border-radius: 10px;
  padding: .75rem 1rem; margin-bottom: .6rem; background: rgba(128,128,128,.06); }
.it-row { display: flex; gap: .75rem; line-height: 1.55; }
.it-label { flex: 0 0 4.2rem; font-size: .78rem; text-transform: uppercase;
  letter-spacing: .06em; opacity: .6; padding-top: .12rem; }
.it-subject { font-weight: 600; }
.it-chips { margin-top: .5rem; display: flex; flex-wrap: wrap; gap: .4rem; }
.it-chip { font-size: .82rem; padding: .15rem .55rem; border-radius: 999px;
  border: 1px solid rgba(128,128,128,.3); background: rgba(128,128,128,.10); }
.it-muted { opacity: .6; font-size: .88rem; }
.it-issue { font-weight: 800; text-transform: uppercase; letter-spacing: .05em;
  font-size: 1.02rem; margin-bottom: .35rem; }
.it-help { opacity: .75; font-size: .9rem; margin-bottom: .8rem; }
.it-suggest { font-size: .95rem; margin-bottom: .6rem; }
</style>
"""

#: The look: a small palette used sparingly on lots of white space. Colours are
#: semi-transparent where they fill, so the page reads well in light and dark mode.
PALETTE = {
    "violet": "#6D5DF6",
    "coral": "#FF7A6B",
    "teal": "#2EC4B6",
    "amber": "#F5B83D",
    "sky": "#4EA8DE",
}

#: Each kind of review item has its own accent: a stripe on the card and its title.
_KIND_ACCENT = {
    "Recipient not on file": ("recipient", PALETTE["coral"]),
    "Sent to several families": ("several", PALETTE["coral"]),
    "Which student?": ("student", PALETTE["violet"]),
    "Student from another family": ("otherfamily", PALETTE["sky"]),
    "No invoice attached": ("noattach", PALETTE["amber"]),
    "Months guessed from send date": ("months", PALETTE["teal"]),
    MONTHS_FROM_EMAIL_KIND: ("emailmonths", PALETTE["teal"]),
    EMAIL_TYPO_KIND: ("typo", PALETTE["coral"]),
    "Staff payment": ("staff", PALETTE["sky"]),
    LESSON_KIND: ("lesson", PALETTE["teal"]),
    PAYER_NOT_ON_FILE_KIND: ("payer", PALETTE["coral"]),
    PAYER_SEVERAL_KIND: ("payers", PALETTE["coral"]),
    PARENT_NAME_KIND: ("parentname", PALETTE["amber"]),
    CASH_PAYMENT_KIND: ("cash", PALETTE["teal"]),
    FORMER_CASH_PAYMENT_KIND: ("formercash", PALETTE["amber"]),
}

#: Summary tiles: (key, label, accent).
_TILES = (
    ("todo", "Invoices to send", PALETTE["coral"]),
    ("review", "Awaiting review", PALETTE["violet"]),
)
#: The tabs, in order, each in its own coloured box.
TAB_NAMES = ("Review queue", "Invoices", "Staff pay", "Operations")
_TAB_COLOURS = (PALETTE["violet"], PALETTE["coral"], PALETTE["teal"], PALETTE["amber"])


#: Review queue cards are white, with their own dark text and light buttons and fields,
#: so they read the same whether the Mac is in light or dark mode.
_CARDS = ('[class*="st-key-rv-"]', '[class*="st-key-short-"]')
_WHITE_CARDS = "\n".join(
    (
        ", ".join(_CARDS) + " { background: #fff !important; color: #262730;"
        " border-color: rgba(49,51,63,.18) !important; }",
        ", ".join(
            f"{c} {t}"
            for c in _CARDS
            for t in (
                '[data-testid="stMarkdownContainer"]',
                '[data-testid="stWidgetLabel"]',
                "label",
            )
        )
        + " { color: #262730 !important; }",
        ", ".join(f"{c} button" for c in _CARDS)
        + " { background: #fff !important; color: #262730 !important;"
        " border-color: rgba(49,51,63,.25) !important; }",
        ", ".join(f"{c} button:hover" for c in _CARDS) + " { border-color: #262730 !important; }",
        ", ".join(
            f"{c} {t}"
            for c in _CARDS
            for t in (
                '[data-baseweb="select"] > div',
                '[data-baseweb="input"]',
                "input",
                "textarea",
            )
        )
        + " { background: #fff !important; color: #262730 !important;"
        " -webkit-text-fill-color: #262730; }",
        ", ".join(f"{c} svg" for c in _CARDS) + " { color: #262730; }",
    )
)


def _theme_css() -> str:
    """Page-wide styling: a faint two-colour wash, the title in a gradient banner,
    accent-topped tiles, tabs as coloured boxes, each tab's page tinted in its colour,
    colour-striped review cards, and softer tables and chips."""
    p = PALETTE
    kinds = "".join(
        f'[class*="st-key-rv-{slug}-"] {{ border-left: 5px solid {colour} !important; }}'
        for slug, colour in _KIND_ACCENT.values()
    )
    tiles = "".join(
        f".st-key-tile-{key} {{ border-top: 4px solid {colour} !important; }}"
        for key, _, colour in _TILES
    )
    tabs = "".join(
        f'[data-testid="stTab"]:nth-child({n}) {{ color: {colour}; border-color: {colour}; '
        f"background: {colour}1f; }}"
        f'[data-testid="stTab"]:nth-child({n})[aria-selected="true"] '
        f"{{ background: {colour}; color: #fff; }}"
        for n, colour in enumerate(_TAB_COLOURS, start=1)
    )
    # Each tab's page is tinted with its tab's colour.
    # "nth-child(n of ...)" counts only the panels, not the tab bar before them.
    panels = "".join(
        f'[data-testid="stTabPanel"]:nth-child({n} of [data-testid="stTabPanel"]) '
        f"{{ background: {colour}22; }}"
        for n, colour in enumerate(_TAB_COLOURS, start=1)
    )
    return f"""
<style>
.stApp {{
  background-image:
    radial-gradient(circle at 0% 0%, {p["violet"]}1f 0, transparent 38%),
    radial-gradient(circle at 100% 0%, {p["coral"]}1a 0, transparent 34%),
    radial-gradient(circle at 100% 100%, {p["teal"]}14 0, transparent 30%);
  background-attachment: fixed;
}}
.it-banner {{ background: linear-gradient(100deg, {p["violet"]}, {p["coral"]});
  border-radius: 22px; padding: 1.5rem 2rem; margin: 0 0 1.6rem;
  box-shadow: 0 10px 30px {p["violet"]}33; }}
.it-title {{ font-size: 3.3rem; font-weight: 800; text-transform: uppercase;
  letter-spacing: .01em; line-height: 1.05; color: #fff; text-align: center; }}
.it-section {{ font-weight: 800; font-size: 1.15rem; margin: 1.6rem 0 .2rem; }}
[class*="st-key-tile-"] {{ border-radius: 18px !important; padding: .9rem 1.1rem !important;
  background: rgba(128,128,128,.05); }}
[data-testid="stMetricValue"] {{ font-weight: 800; }}
[class*="st-key-tile-"] [data-testid="stMetric"] {{ text-align: center; }}
[class*="st-key-tile-"] [data-testid="stMetricLabel"],
[class*="st-key-tile-"] [data-testid="stMetricValue"] {{ display: flex; width: 100%;
  justify-content: center; }}
[class*="st-key-rv-"] {{ border-radius: 16px !important; }}
[class*="st-key-short-"] {{ border-radius: 16px !important;
  border-left: 5px solid {p["amber"]} !important; }}
{_WHITE_CARDS}
[data-testid="stTab"] {{ text-transform: uppercase; letter-spacing: .06em;
  border: 2px solid; border-radius: 0; padding: .5rem 1.1rem !important;
  margin-right: .6rem; }}
[data-testid="stTab"] p {{ color: inherit !important; font-weight: 800 !important; }}
[data-testid="stTabPanel"] {{ border-radius: 0; padding: 1.2rem 1.4rem 1.6rem;
  margin-top: .4rem; }}
[data-testid="stDataFrame"] {{ border-radius: 14px; overflow: hidden; }}
.it-chip {{ background: {p["violet"]}14 !important; border-color: {p["violet"]}40 !important; }}
{kinds}{tiles}{tabs}{panels}
</style>
"""


#: One line explaining each kind of review item, shown under its title.
_ISSUE_HELP = {
    "Recipient not on file": "This address isn't a family email in TutorBird. "
    "Which family was it for?",
    "Sent to several families": "The email went to more than one family.",
    "No invoice attached": "The subject looks like an invoice, but nothing was attached.",
    "Which student?": "The attachment names a student the tracker couldn't confirm.",
    "Student from another family": "The attachment names a student from a different "
    "family than the one it was sent to.",
    MONTHS_FROM_EMAIL_KIND: "Some invoices name no month, so the tracker counted them "
    "for the months in the subject or the other invoices' names. Untick any month they "
    "don't cover, tick any they do.",
    EMAIL_TYPO_KIND: "These two family emails differ by a letter or two. If one is a "
    "typo, the tracker treats siblings with them as separate families, and invoices may "
    "not arrive. Fix it in TutorBird (and the Zapier students Table): this card then "
    "closes on the next sync.",
    "Months guessed from send date": "No month in the filenames or subject, so the "
    "month was guessed from when it was sent.",
    "Staff payment": "A bank e-transfer confirmation to someone who isn't in staff.yaml. "
    "Who was paid? The answer is remembered for that name.",
    LESSON_KIND: "The lesson's title names a teacher who isn't in staff.yaml, or no "
    "teacher. Pick who taught it; the answer is for this lesson only.",
    PAYER_NOT_ON_FILE_KIND: "An e-transfer from someone whose name and email don't match "
    "a family in TutorBird. The answer is remembered for this payer.",
    PAYER_SEVERAL_KIND: "The payer's name matches more than one family. Which one paid? "
    "The answer is remembered for this payer.",
    PARENT_NAME_KIND: "TutorBird has no parent's name for this family, so the tracker "
    "shows the student's name instead and can't match the parent's e-transfers by name. "
    "Type the name here, or add it in TutorBird.",
    CASH_PAYMENT_KIND: "This family pays by cash or cheque, so the tracker can't see the "
    "payment. Has this invoice been paid? Leave the card until it is.",
    FORMER_CASH_PAYMENT_KIND: "This family no longer pays by cash or cheque, but this "
    "invoice was sent while they did. Was it paid by cash or cheque? If they will pay it "
    "another way (e.g. e-transfer), choose Not paid by cash/cheque.",
}


def _email_card(email: EmailPreview) -> str:
    """One email as HTML: recipients, subject and attachment chips (all escaped)."""
    chips = (
        "".join(f'<span class="it-chip">📎 {escape(a)}</span>' for a in email.attachments)
        if email.attachments
        else '<span class="it-muted">No attachments</span>'
    )
    return (
        '<div class="it-email">'
        f'<div class="it-row"><span class="it-label">To</span>'
        f"<span>{escape(email.to) or '<span class=it-muted>(no recipients)</span>'}</span></div>"
        f'<div class="it-row"><span class="it-label">Subject</span>'
        f'<span class="it-subject">{escape(email.subject) or "(no subject)"}</span></div>'
        f'<div class="it-chips">{chips}</div>'
        "</div>"
    )


def _show_emails(item: ReviewRow) -> None:
    """Left side of a review card: the email(s) behind it (headers and attachment
    filenames only), or the calendar note for a staff item."""
    if item.emails:
        st.markdown("".join(_email_card(e) for e in item.emails), unsafe_allow_html=True)
    elif item.kind == LESSON_KIND:
        when = (
            f"{item.lesson_starts_at.astimezone():%a %d %b %Y, %H:%M}"
            if item.lesson_starts_at
            else "?"
        )
        length = f"{item.lesson_minutes} min" if item.lesson_minutes is not None else "?"
        st.markdown(
            '<div class="it-email">'
            f'<div class="it-row"><span class="it-label">Lesson</span>'
            f'<span class="it-subject">{escape(item.source_text)}</span></div>'
            f'<div class="it-row"><span class="it-label">When</span><span>{escape(when)}</span>'
            f"</div>"
            f'<div class="it-row"><span class="it-label">Length</span>'
            f"<span>{escape(length)}</span></div></div>",
            unsafe_allow_html=True,
        )
    elif item.kind == EMAIL_TYPO_KIND:
        st.markdown(
            '<div class="it-email">'
            + "".join(
                f'<div class="it-row"><span class="it-label">Email</span>'
                f"<span>{escape(a.address)}"
                + (f' <span class="it-muted">({escape(a.parent)})</span>' if a.parent else "")
                + "</span></div>"
                for a in item.addresses
            )
            + "</div>",
            unsafe_allow_html=True,
        )
    elif item.kind in (CASH_PAYMENT_KIND, FORMER_CASH_PAYMENT_KIND):
        rows = (
            ("Family", item.proposed or "?"),
            ("Students", item.source_text),
            ("Invoice", f"{item.invoice_month:%B %Y}" if item.invoice_month else "?"),
            ("Sent", f"{item.invoice_sent_on:%a %d %b %Y}" if item.invoice_sent_on else "?"),
        )
        st.markdown(
            '<div class="it-email">'
            + "".join(
                f'<div class="it-row"><span class="it-label">{label}</span>'
                f"<span>{escape(value)}</span></div>"
                for label, value in rows
            )
            + "</div>",
            unsafe_allow_html=True,
        )
    elif item.kind == PARENT_NAME_KIND:
        st.markdown(
            '<div class="it-email"><div class="it-row"><span class="it-label">Students</span>'
            f'<span class="it-subject">{escape(item.source_text)}</span></div></div>',
            unsafe_allow_html=True,
        )
    elif item.kind in (PAYER_NOT_ON_FILE_KIND, PAYER_SEVERAL_KIND):
        received = f"{item.payment_on:%a %d %b %Y}" if item.payment_on else "?"
        amount = money(item.payment_cents) if item.payment_cents is not None else "?"
        rows = (
            ("From", item.payer_name or "?"),
            ("Amount", amount),
            ("Received", received),
            ("Subject", item.source_text),
        )
        st.markdown(
            '<div class="it-email">'
            + "".join(
                f'<div class="it-row"><span class="it-label">{label}</span>'
                f"<span>{escape(value)}</span></div>"
                for label, value in rows
            )
            + "</div>",
            unsafe_allow_html=True,
        )
    elif item.kind == "Staff payment":
        deposited = f"{item.payment_on:%a %d %b %Y}" if item.payment_on else "?"
        st.markdown(
            f'<div class="it-email"><div class="it-row"><span class="it-label">Subject</span>'
            f'<span class="it-subject">{escape(item.source_text)}</span></div>'
            f'<div class="it-row"><span class="it-label">Deposited</span>'
            f"<span>{escape(deposited)}</span></div></div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown('<div class="it-muted">Email details not stored.</div>', unsafe_allow_html=True)


def _show_issue(item: ReviewRow) -> None:
    """Right side of a review card: the issue (bold capitals), what it means, and the
    suggested match."""
    suggestion = (
        f'<div class="it-suggest">Suggested: <b>{escape(item.proposed)}</b></div>'
        if item.proposed
        else ""  # nothing to suggest: no line at all
    )
    st.markdown(
        f'<div class="it-issue" style="color:{_KIND_ACCENT.get(item.kind, ("", "inherit"))[1]}">'
        f"{escape(item.kind)}</div>"
        f'<div class="it-help">{escape(_ISSUE_HELP.get(item.kind, ""))}</div>'
        f"{suggestion}",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------- review actions
# Review decisions (and the address notes that go with them). The flows are in
# ``services.review``; this only asks the questions. The Operations tab's writes (config
# files, notes) are in ``operations``.


def _reconcile(repo: SqliteRepository) -> None:
    """Recompute findings and email checks, as ``invoice-tracking reconcile`` does."""
    config = load_config(get_settings())
    ReconciliationService(
        repository=repo,
        rules=config.rules,
        schedules=config.invoice_schedules(),
        clock=SystemClock(),
        staff_roster=config.staff_roster(),
        cash_families=config.cash_families(),
    ).run()


def _save(key: str, action: Callable[[SqliteRepository], None]) -> None:
    """Run a review decision, then re-run reconcile so the Invoices tab and tiles
    reflect it at once; forget the card's answers and reload. If reconcile fails the
    decision is still saved (a warning says the counts update on the next run)."""
    repo = _repository()
    try:
        action(repo)
    except ValueError as exc:
        st.error(str(exc))
        return
    st.session_state.pop(key, None)
    try:
        _reconcile(repo)
    except Exception as exc:
        st.session_state["reconcile_warning"] = (
            f"Saved, but the invoices couldn't be updated ({type(exc).__name__}); "
            "they will on the next `invoice-tracking run`."
        )
    else:
        st.toast("Saved. Invoices updated.")
    st.rerun()


def _select(label: str, options: Sequence[Any], **kwargs: Any) -> Any:
    """Every drop-down on the page: typing finds the options that contain the typed
    text anywhere, ignoring case (e.g. a parent's last name, or a child's name in the
    parent list)."""
    return st.selectbox(
        label,
        options,
        filter_mode="contains",
        placeholder="Type to search",
        **kwargs,
    )


def _linked(item: ReviewRow) -> list[LinkedStudent]:
    """The students named in the email's attachments, each kept as suggested (no
    drop-down: "Yes, it's an invoice" goes straight to the next question)."""
    return [
        LinkedStudent(review_id=s.review_id, household_id=s.household_id) for s in item.students
    ]


def _step_invoice(key: str, item: ReviewRow, state: dict[str, Any]) -> None:
    """Step 1: is it an invoice for a student? Yes/No straight under the question;
    "Yes" goes straight to step 2."""
    st.markdown("**1. Is this an invoice for a student?**")
    if state.get("step", 1) > 1:
        st.caption("Yes, it's an invoice.")
        return
    yes, no = st.columns(2)
    if yes.button("Yes, it's an invoice", key=f"{key}-yes", type="primary"):
        state.update(step=2)
        st.rerun()
    if no.button("No", key=f"{key}-no"):
        _save(
            key,
            lambda repo: reject_not_invoice(
                repo, review_id=item.review_id, linked_students=_linked(item)
            ),
        )


def _parent_picker(item: ReviewRow, data: DashboardData, state: dict[str, Any], key: str) -> str:
    ids = [p.household_id for p in data.parents]
    labels = {p.household_id: p.label for p in data.parents}
    suggested = next((s.household_id for s in item.students if s.household_id in labels), None)
    chosen: str = _select(
        "Parent",
        ids,
        index=ids.index(suggested) if suggested in ids else 0,
        format_func=lambda h: labels[h],
        key=f"{key}-parent",
    )
    return chosen


def _recipient_not_on_file(item: ReviewRow, data: DashboardData) -> None:
    key = f"flow-{item.review_id}"
    state = st.session_state.setdefault(key, {"step": 1})
    _step_invoice(key, item, state)
    if state["step"] < 2:
        return
    addresses = [a.address for a in item.addresses] or [item.source_text]
    st.markdown(
        f"**2. Is {escape(', '.join(addresses))} the right address for this family?**",
        unsafe_allow_html=True,
    )
    if state["step"] == 2:
        yes, no = st.columns(2)
        if yes.button("Yes, it's right", key=f"{key}-addr-yes", type="primary"):
            state.update(step=3, address_correct=True)
            st.rerun()
        if no.button("No, it's wrong", key=f"{key}-addr-no"):
            state.update(address_correct=False, step=2.5)
            st.rerun()
        return
    if state["step"] == 2.5 or not state.get("address_correct", True):
        corrected = st.text_input(
            "Correct address", key=f"{key}-correct", placeholder="name@example.com"
        )
        if state["step"] == 2.5:
            if st.button("Continue", key=f"{key}-addr-next", type="primary"):
                if normalize_email(corrected) is None:
                    st.error("Enter the correct email address, e.g. name@example.com")
                else:
                    state.update(step=3, correct_address=corrected)
                    st.rerun()
            return
    else:
        st.caption("Yes, it's right.")
    st.markdown("**3. Which parent is it for?**")
    household = _parent_picker(item, data, state, key)
    if st.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_unknown_recipient(
                repo,
                review_id=item.review_id,
                linked_students=_linked(item),
                is_invoice=True,
                address_correct=state.get("address_correct", True),
                correct_address=state.get("correct_address"),
                household_id=household,
            ),
        )


def _sent_to_several_families(item: ReviewRow, data: DashboardData) -> None:
    key = f"flow-{item.review_id}"
    state = st.session_state.setdefault(key, {"step": 1})
    _step_invoice(key, item, state)
    if state["step"] < 2:
        return
    on_file = [a for a in item.addresses if a.household_id]
    st.markdown("**2. Was it meant for >1 family?**")
    if state["step"] == 2:
        yes, no = st.columns(2)
        if yes.button("Yes, all of them", key=f"{key}-all", type="primary"):
            _save(
                key,
                lambda repo: resolve_several_families(
                    repo,
                    review_id=item.review_id,
                    households=[a.household_id for a in on_file if a.household_id],
                    linked_students=_linked(item),
                    is_invoice=True,
                    intended_for_all=True,
                ),
            )
        if no.button("No", key=f"{key}-one"):
            state.update(step=3)
            st.rerun()
        return
    st.markdown("**3. Which address was it meant for?**")
    labels = {a.address: f"{a.address} ({a.parent})" for a in on_file}
    chosen = _select("Address", list(labels), format_func=lambda a: labels[a], key=f"{key}-address")
    household = next((a.household_id for a in on_file if a.address == chosen), None)
    if st.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_several_families(
                repo,
                review_id=item.review_id,
                households=[],
                linked_students=_linked(item),
                is_invoice=True,
                intended_for_all=False,
                chosen_household=household,
            ),
        )


def _which_student(item: ReviewRow, data: DashboardData) -> None:
    """1. Is it an invoice for a student? (No -> rejected.) 2. Which student? (drop-down,
    pre-selected with the suggestion), shown only after "Yes"."""
    key = f"flow-{item.review_id}"
    state = st.session_state.setdefault(key, {"step": 1})
    _step_invoice(key, item, state)
    if state["step"] < 2:
        return
    labels = {o.student_id: o.label for o in data.students}
    ids = list(labels)
    st.markdown("**2. Which student is this invoice for?**")
    chosen = _select(
        "Student",
        ids,
        index=ids.index(item.proposed_id) if item.proposed_id in ids else 0,
        format_func=lambda sid: labels[sid],
        key=f"{key}-student",
    )
    if st.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_which_student(repo, review_id=item.review_id, student_id=chosen),
        )


def _which_teacher(item: ReviewRow, data: DashboardData) -> None:
    """ "Which staff member taught this?": a drop-down of the staff and the owner, then
    Confirm; or "Not a lesson" (it doesn't count)."""
    key = f"flow-{item.review_id}"
    labels = {o.staff_id: o.label for o in data.staff_options}
    labels[OWNER_TARGET] = "The owner (not paid here)"
    ids = list(labels)
    st.markdown("**Who taught this lesson?**")
    chosen = _select("Taught by", ids, format_func=lambda sid: labels[sid], key=f"{key}-staff")
    confirm, not_lesson = st.columns(2)
    if confirm.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_lesson_teacher(repo, review_id=item.review_id, taught_by=chosen),
        )
    if not_lesson.button("Not a lesson", key=f"{key}-not-lesson"):
        _save(
            key,
            lambda repo: resolve_lesson_teacher(repo, review_id=item.review_id, taught_by=None),
        )


def _which_payee(item: ReviewRow, data: DashboardData) -> None:
    """ "Staff payment": a drop-down of the staff, then Confirm (remembered for this
    payee name); or "Not a staff payment" (it doesn't count)."""
    key = f"flow-{item.review_id}"
    labels = {o.staff_id: o.label for o in data.staff_options}
    if not labels:
        st.markdown('<div class="it-muted">No staff in staff.yaml.</div>', unsafe_allow_html=True)
        return
    ids = list(labels)
    st.markdown("**Who was paid?**")
    chosen = _select("Paid to", ids, format_func=lambda sid: labels[sid], key=f"{key}-staff")
    confirm, not_staff = st.columns(2)
    if confirm.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_staff_payment(repo, review_id=item.review_id, staff_id=chosen),
        )
    if not_staff.button("Not a staff payment", key=f"{key}-not-staff"):
        _save(
            key,
            lambda repo: resolve_staff_payment(repo, review_id=item.review_id, staff_id=None),
        )


def _parent_name_missing(item: ReviewRow) -> None:
    """ "Parent name missing": type the parent's name here (used until TutorBird has
    one), fix it in TutorBird (the card then closes on the next sync), or "No parent to
    add" (never asked again for this family)."""
    key = f"flow-{item.review_id}"
    household = item.proposed_id
    st.markdown(
        "**Who is the parent?** Type their first and last name, as on their e-transfers. "
        "It's used until TutorBird has one (Parent Contact 1)."
    )
    name = st.text_input("Parent's name", key=f"{key}-name", placeholder="First Last")
    save, none = st.columns(2)
    if save.button("Save name", key=f"{key}-save", type="primary", disabled=household is None):
        _save(
            key,
            lambda repo: add_parent_name(
                repo, review_id=item.review_id, household_id=str(household), name=name
            ),
        )
    if none.button("No parent to add", key=f"{key}-dismiss"):
        _save(key, lambda repo: dismiss_parent_name(repo, review_id=item.review_id))


def _cash_payment(item: ReviewRow) -> None:
    """ "Cash/cheque payment": **Paid** once the money has come. Not paid yet: leave the
    card; it stays until it is. "Former cash/cheque family" also has **Not paid by
    cash/cheque** (the family will pay that month another way)."""
    key = f"flow-{item.review_id}"
    household, month = item.proposed_id, item.invoice_month
    former = item.kind == FORMER_CASH_PAYMENT_KIND
    paid_col, other_col = st.columns(2) if former else (st.container(), None)
    if other_col is not None and other_col.button("Not paid by cash/cheque", key=f"{key}-dismiss"):
        _save(key, lambda repo: dismiss_cash_payment(repo, review_id=item.review_id))
    if (
        paid_col.button("Paid", key=f"{key}-paid", type="primary", disabled=household is None)
        and household is not None
        and month is not None
    ):
        _save(
            key,
            lambda repo: mark_cash_paid(
                repo,
                review_id=item.review_id,
                household_id=household,
                billing_month=month,
                marked_on=date.today(),
            ),
        )


def _which_family(item: ReviewRow, data: DashboardData) -> None:
    """ "Payer not on file" / "Payer matches several families": a drop-down of the
    families (for several, only those the name matched), then Confirm; or "Not a family
    payment". Either answer is remembered for this payer."""
    key = f"flow-{item.review_id}"
    labels = {p.household_id: p.label for p in data.parents}
    if item.payer_candidates and set(item.payer_candidates) & set(labels):
        labels = {h: label for h, label in labels.items() if h in item.payer_candidates}
    payer = item.payer_name or "this payer"
    st.markdown(f"**Is {escape(payer)} paying for a student's family?**")
    chosen: str | None = None
    if labels:
        ids = list(labels)
        chosen = _select("Family", ids, format_func=lambda h: labels[h], key=f"{key}-family")
    confirm, not_family = st.columns(2)
    if labels and confirm.button("Yes, this family", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_family_payer(repo, review_id=item.review_id, household_id=chosen),
        )
    if not_family.button("Not a family payment", key=f"{key}-not-family"):
        _save(
            key,
            lambda repo: resolve_family_payer(repo, review_id=item.review_id, household_id=None),
        )


def _student_from_another_family(item: ReviewRow) -> None:
    key = f"flow-{item.review_id}"
    state = st.session_state.setdefault(key, {"step": 1})
    review_id = item.review_id
    st.markdown("**1. Is this an invoice for a student?**")
    if state["step"] == 1:
        yes, no = st.columns(2)
        if yes.button("Yes, it's an invoice", key=f"{key}-yes", type="primary"):
            state.update(step=2)
            st.rerun()
        if no.button("No", key=f"{key}-no"):
            _save(
                key,
                lambda repo: resolve_other_family_student(
                    repo, review_id=review_id, is_invoice=False
                ),
            )
        return
    st.caption("Yes, it's an invoice.")
    st.markdown("**2. Was the wrong student's invoice attached?**")
    family = item.recipient_family or "the family it went to"
    st.caption(
        f"Yes: this invoice doesn't count. No: {family}'s invoices count as sent for that month."
    )
    wrong, right = st.columns(2)
    if wrong.button("Yes, wrong invoice", key=f"{key}-wrong"):
        _save(
            key,
            lambda repo: resolve_other_family_student(
                repo, review_id=review_id, is_invoice=True, wrong_student_attached=True
            ),
        )
    if right.button("No, it's right", key=f"{key}-right", type="primary"):
        _save(
            key,
            lambda repo: resolve_other_family_student(
                repo,
                review_id=review_id,
                is_invoice=True,
                wrong_student_attached=False,
                recipient_students=item.recipient_students,
            ),
        )


def _guessed_months(item: ReviewRow) -> None:
    key = f"flow-{item.review_id}"
    st.markdown("**Which months does this invoice cover?**")
    if not item.month_options or not item.email_message_id:
        st.caption("The email's details aren't stored, so its months can't be offered.")
        return
    ticked = _month_checklist(item, key)
    review_id, message_id = item.review_id, item.email_message_id
    if st.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(
            key,
            lambda repo: resolve_guessed_months(
                repo, review_id=review_id, email_message_id=message_id, months=ticked
            ),
        )


def _month_checklist(item: ReviewRow, key: str) -> list[date]:
    """Checkboxes for the 4 months up to the send month, the guess (or the months taken
    from the email) pre-ticked."""
    return [
        month
        for month in item.month_options
        if st.checkbox(
            f"{month:%B %Y}",
            value=month == item.guessed_month or month in item.deduced_months,
            key=f"{key}-{month:%Y-%m}",
        )
    ]


def _email_typo(item: ReviewRow) -> None:
    """ "Family email may be mistyped": fix it in TutorBird (the card closes on the next
    sync), or "Not a typo" (never asked again for this pair)."""
    key = f"flow-{item.review_id}"
    st.markdown("**Is one of these a typo?** If so, fix it in TutorBird.")
    if st.button("Not a typo: both are right", key=f"{key}-dismiss"):
        _save(key, lambda repo: dismiss_email_typo(repo, review_id=item.review_id))


def _no_invoice_attached(item: ReviewRow) -> None:
    key = f"flow-{item.review_id}"
    state = st.session_state.setdefault(key, {"step": 1})
    review_id, message_id = item.review_id, item.email_message_id or ""
    st.markdown("**1. Is this an invoice for a student?**")
    if state["step"] == 1:
        yes, no = st.columns(2)
        if yes.button("Yes, it's an invoice", key=f"{key}-yes", type="primary"):
            state.update(step=2)
            st.rerun()
        if no.button("No", key=f"{key}-no"):
            _save(
                key,
                lambda repo: resolve_no_attachment(
                    repo, review_id=review_id, email_message_id=message_id, is_invoice=False
                ),
            )
        return
    st.caption("Yes, it's an invoice.")
    st.markdown("**2. Is an attachment missing?**")
    if state["step"] == 2:
        missing, not_missing = st.columns(2)
        if missing.button("Yes, it's missing", key=f"{key}-missing"):
            _save(
                key,
                lambda repo: resolve_no_attachment(
                    repo,
                    review_id=review_id,
                    email_message_id=message_id,
                    is_invoice=True,
                    attachment_missing=True,
                ),
            )
        if not_missing.button("No, nothing's missing", key=f"{key}-sent", type="primary"):
            if item.known_months:  # the subject names the months: count them now
                _save(key, lambda repo: _count_as_sent(repo, item, months=()))
            else:
                state.update(step=3)
                st.rerun()
        return
    st.caption("No, nothing's missing.")
    st.markdown("**3. Which months does this invoice cover?**")
    if not item.month_options:
        st.caption("The email's details aren't stored, so its months can't be offered.")
        return
    ticked = _month_checklist(item, key)
    if st.button("Confirm", key=f"{key}-confirm", type="primary"):
        _save(key, lambda repo: _count_as_sent(repo, item, months=ticked))


def _count_as_sent(repo: SqliteRepository, item: ReviewRow, months: Sequence[date]) -> None:
    resolve_no_attachment(
        repo,
        review_id=item.review_id,
        email_message_id=item.email_message_id or "",
        is_invoice=True,
        attachment_missing=False,
        students=len(item.recipient_students),
        known_months=item.known_months,
        ticked_months=months,
    )


def _review_actions(item: ReviewRow, data: DashboardData) -> None:
    """The questions for this kind of item; other kinds keep their buttons disabled."""
    if item.kind == "Recipient not on file" and data.parents:
        _recipient_not_on_file(item, data)
    elif item.kind == "Sent to several families":
        _sent_to_several_families(item, data)
    elif item.kind == "Student from another family":
        _student_from_another_family(item)
    elif item.kind == "Which student?" and data.students:
        _which_student(item, data)
    elif item.kind in ("Months guessed from send date", MONTHS_FROM_EMAIL_KIND):
        _guessed_months(item)
    elif item.kind == "No invoice attached":
        _no_invoice_attached(item)
    elif item.kind == LESSON_KIND and not data.is_placeholder:
        _which_teacher(item, data)
    elif item.kind == "Staff payment" and not data.is_placeholder:
        _which_payee(item, data)
    elif item.kind in (PAYER_NOT_ON_FILE_KIND, PAYER_SEVERAL_KIND) and not data.is_placeholder:
        _which_family(item, data)
    elif item.kind == PARENT_NAME_KIND and not data.is_placeholder:
        _parent_name_missing(item)
    elif item.kind in (CASH_PAYMENT_KIND, FORMER_CASH_PAYMENT_KIND) and not data.is_placeholder:
        _cash_payment(item)
    elif item.kind == EMAIL_TYPO_KIND and not data.is_placeholder:
        _email_typo(item)
    else:
        accept, reject = st.columns(2)
        # TODO(task: dashboard): call ReviewDecisions.decide, offer Reassign.
        # TODO(task: dashboard): confirm deduced invoice months. For review
        # items of kind "months deduced" (rule 3 TODO in
        # services/reconciliation.py):
        # 1. Show the family, the email subject and its invoice filenames, and
        #    the deduced count per month, e.g. "August 2, September 1".
        # 2. Confirm button -> ReviewDecisions.decide(review_id, ACCEPTED).
        # 3. Correct button -> a number input per month the email could cover
        #    (the deduced months, plus any month the manager adds). The total
        #    must equal the email's month-less invoice count; show an error
        #    otherwise. Save with ReviewDecisions.correct_invoice_months, then
        #    tell the manager the counts update on the next reconcile run.
        # 4. On the Invoices tab, mark rows that still depend on an unanswered
        #    item "months unconfirmed".

        accept.button("Accept", key=f"accept-{item.review_id}", disabled=True)
        reject.button("Reject", key=f"reject-{item.review_id}", disabled=True)


def _show_short_emails(data: DashboardData) -> None:
    """Below the review cards: invoice emails that carried fewer invoices than due, each
    with a "Resolved" button that hides it for good."""
    if not data.short_emails:
        return
    st.markdown(
        '<div class="it-section">Incomplete emails</div>'
        '<div class="it-help">These emails had fewer invoices than were due. Mark one '
        "resolved once you've dealt with it.</div>",
        unsafe_allow_html=True,
    )
    for n, email in enumerate(data.short_emails):
        with st.container(border=True, key=f"short-{n}"):
            info, action = st.columns([4, 1], vertical_alignment="center")
            found, expected = email.invoices.split("/")
            missing = (
                f'<div class="it-help">Missing: <b>{escape(email.missing)}</b></div>'
                if email.missing
                else ""
            )
            info.markdown(
                f'<div class="it-issue" style="color:{PALETTE["amber"]}">'
                f"{escape(email.family)}</div>"
                f'<div class="it-help">Sent {email.sent_on:%d %b %Y} · {escape(email.months)} · '
                f"{found} of {expected} invoices</div>{missing}",
                unsafe_allow_html=True,
            )
            message_id = email.email_message_id
            if action.button("Resolved", key=f"resolved-{n}"):
                _save(
                    f"short-{n}",
                    lambda repo, m=message_id: repo.resolve_email_check(m),  # type: ignore[misc]
                )


#: Extra width on top of autofit for every table column: about two inches at a standard
#: 96 pixels per inch.
EXTRA_COLUMN_WIDTH_PX = 192
#: Rough width of one character of table text, and the cell padding, in pixels.
_CHAR_PX, _PADDING_PX = 8, 24


def _column_widths(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Each column's autofit width (its longest value or header, estimated from the
    number of characters) plus ``EXTRA_COLUMN_WIDTH_PX``."""
    widths: dict[str, int] = {}
    for row in rows:
        for column, value in row.items():
            chars = max(len(column), len("" if value is None else str(value)))
            widths[column] = max(widths.get(column, 0), chars)
    return {
        column: chars * _CHAR_PX + _PADDING_PX + EXTRA_COLUMN_WIDTH_PX
        for column, chars in widths.items()
    }


def _table(items: Any) -> None:
    """Every table on the page: each column autofits its contents plus about two inches
    (``EXTRA_COLUMN_WIDTH_PX``); the table is only as wide as its columns, and centred."""
    rows = _rows(items)
    widths = _column_widths(rows)
    with st.container(horizontal_alignment="center"):  # centred on the page
        st.dataframe(
            rows,
            width="content",
            hide_index=True,
            column_config={
                column: st.column_config.Column(width=px) for column, px in widths.items()
            },
        )


#: Invoices matrix cell colours. Semi-transparent, so they read in light and dark mode.
MATRIX_COLOURS = {
    MatrixCell.PAID: "rgba(52, 199, 123, .38)",  # green: sent and paid
    MatrixCell.INVOICED: "rgba(245, 184, 61, .45)",  # yellow: sent, not (fully) paid
    MatrixCell.TODO: "rgba(255, 99, 99, .28)",  # light red: due or overdue
}

_MATRIX_CSS = """
<style>
.it-matrix-wrap { overflow-x: auto; max-width: 100%; border-radius: 14px;
  border: 1px solid rgba(128,128,128,.25); }
.it-matrix { border-collapse: collapse; font-size: .9rem; white-space: nowrap; }
.it-matrix th, .it-matrix td { padding: .45rem .8rem; text-align: center;
  border: 1px solid rgba(128,128,128,.18); }
.it-matrix thead th { font-weight: 700; background: rgba(128,128,128,.08); }
.it-matrix th[scope="row"] { text-align: left; font-weight: 600; }
.it-matrix td { font-weight: 700; letter-spacing: .04em; min-width: 6.5rem; }
.it-matrix .it-week { font-weight: 400; font-size: .78rem; opacity: .7; }
.it-matrix td.it-unpaid { font-weight: 500; opacity: .8; }
.it-legend { display: flex; flex-wrap: wrap; gap: 1rem; margin: .2rem 0 .8rem;
  font-size: .88rem; opacity: .85; }
.it-swatch { display: inline-block; width: .9rem; height: .9rem; border-radius: 3px;
  vertical-align: -.12rem; margin-right: .35rem; border: 1px solid rgba(128,128,128,.3); }
</style>
"""


#: Hover text of a matrix cell counted from months not confirmed yet.
_UNCONFIRMED_HINT = (
    "Months unconfirmed: this month was counted from months the tracker worked out. "
    "Answer its months question in the Review queue."
)


def _matrix_html(matrix: InvoiceMatrix) -> str:
    """The Invoices matrix as an HTML table: students down, invoice months across.
    Every name is escaped."""
    head = "".join(f'<th scope="col">{m:%b %Y}</th>' for m in matrix.months)
    body = []
    for student, cells in matrix.rows:
        tds = "".join(
            "<td></td>"
            if c is None
            else f'<td style="background:{MATRIX_COLOURS[c]}" title="{_UNCONFIRMED_HINT}">'
            f"{c.value} ?</td>"
            if (student, month) in matrix.unconfirmed
            else f'<td style="background:{MATRIX_COLOURS[c]}">{c.value}</td>'
            for c, month in zip(cells, matrix.months, strict=True)
        )
        body.append(f'<tr><th scope="row">{escape(student)}</th>{tds}</tr>')
    return (
        '<div class="it-matrix-wrap"><table class="it-matrix">'
        f'<thead><tr><th scope="col">Student</th>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def _staff_matrix_html(matrix: StaffMatrix) -> str:
    """The Staff pay matrix as an HTML table: staff down, weeks across. A cell
    shows what that week's lessons are worth, green once they're all paid; hovering
    shows the hours and what's unpaid. Every name is escaped."""
    head = "".join(
        f'<th scope="col">{m.day} {m:%b}<br><span class="it-week">'
        f"to {(m + timedelta(days=6)).day} {(m + timedelta(days=6)):%b}</span></th>"
        for m in matrix.weeks
    )
    paid = MATRIX_COLOURS[MatrixCell.PAID]
    body = []
    for name, cells in matrix.rows:
        tds = "".join(
            "<td></td>"
            if c is None
            else f'<td title="{escape(c.detail)}"'
            + (f' style="background:{paid}"' if c.paid else ' class="it-unpaid"')
            + f">{escape(c.text)}</td>"
            for c in cells
        )
        body.append(f'<tr><th scope="row">{escape(name)}</th>{tds}</tr>')
    return (
        '<div class="it-matrix-wrap"><table class="it-matrix">'
        f'<thead><tr><th scope="col">Staff</th>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def _show_staff(matrix: StaffMatrix) -> None:
    """The Staff pay tab: the weekly matrix (docs/PAYMENTS.md section 5)."""
    if not matrix.rows:
        st.info("No staff lessons yet.")
        return
    swatch = '<span class="it-swatch" style="background:{}"></span>'
    st.markdown(
        _MATRIX_CSS
        + '<div class="it-legend">'
        + f"<span>{swatch.format(MATRIX_COLOURS[MatrixCell.PAID])}Paid: every lesson "
        "that week is paid</span>"
        + "<span>Uncoloured: not (fully) paid yet; hover for what's unpaid</span></div>"
        + _staff_matrix_html(matrix),
        unsafe_allow_html=True,
    )


def _show_invoice_matrix(matrix: InvoiceMatrix) -> None:
    if not matrix.rows:
        st.info("No invoices due yet.")
        return
    swatch = '<span class="it-swatch" style="background:{}"></span>'
    st.markdown(
        _MATRIX_CSS
        + '<div class="it-legend">'
        + f"<span>{swatch.format(MATRIX_COLOURS[MatrixCell.PAID])}PAID: sent, and the "
        "family's e-transfers cover that month</span>"
        + f"<span>{swatch.format(MATRIX_COLOURS[MatrixCell.INVOICED])}INVOICED: sent "
        "(on time or late), not paid in full yet</span>"
        + f"<span>{swatch.format(MATRIX_COLOURS[MatrixCell.TODO])}TODO: not sent "
        "(due or overdue)</span>"
        + "<span>Blank: no invoice due that month</span>"
        + (
            "<span>?: months unconfirmed, a question waits in the Review queue</span>"
            if matrix.unconfirmed
            else ""
        )
        + "</div>"
        + _matrix_html(matrix),
        unsafe_allow_html=True,
    )


@st.fragment(run_every=REFRESH_SECONDS)
def _auto_refresh() -> None:
    """Rerun the whole page when a sync has written new data since the last render."""
    try:
        latest = _repository().get_last_sync_at()
    except Exception:  # store not initialised yet: nothing to watch
        return
    seen = st.session_state.get("last_sync_seen")
    st.session_state["last_sync_seen"] = latest
    if seen is not None and latest != seen:
        st.rerun(scope="app")


def main() -> None:
    st.set_page_config(page_title="Diverse Learners Tracker", page_icon="🧾", layout="wide")
    st.markdown(_theme_css(), unsafe_allow_html=True)
    if warning := st.session_state.pop("reconcile_warning", None):
        st.warning(warning)
    if unmigrated := unmigrated_files(Path.cwd(), get_settings()):
        st.error(unmigrated_message(unmigrated))  # never show an empty second database
        st.stop()
    data = _load()
    if data.is_placeholder:
        st.info(
            "No data yet: run `invoice-tracking run` (or `sync` then `reconcile`). "
            "Showing fictional placeholder data meanwhile."
        )
    _auto_refresh()

    s = data.summary
    st.markdown(
        '<div class="it-banner"><div class="it-title">Diverse Learners Tracker</div></div>',
        unsafe_allow_html=True,
    )
    values: dict[str, tuple[int | str, str | None]] = {
        "todo": (data.invoice_matrix.todo, "Not sent yet: the TODO cells on the Invoices tab"),
        "review": (s.review_pending, None),
    }
    for col, (key, label, _) in zip(st.columns(len(_TILES), gap="medium"), _TILES, strict=True):
        with col, st.container(border=True, key=f"tile-{key}"):
            value, hint = values[key]
            st.metric(label, value, help=hint)

    review_tab, invoices_tab, staff_tab, operations_tab = st.tabs(list(TAB_NAMES))
    with review_tab:
        st.markdown(_CARD_CSS, unsafe_allow_html=True)
        if not data.review and not data.short_emails:
            st.success("Nothing to review.")
        for n, item in enumerate(data.review):
            slug = _KIND_ACCENT.get(item.kind, ("other", ""))[0]
            with st.container(border=True, key=f"rv-{slug}-{n}"):
                email_col, item_col = st.columns([3, 2], gap="large")
                with email_col:
                    _show_emails(item)
                with item_col:
                    _show_issue(item)
                    _review_actions(item, data)
        _show_short_emails(data)
    with invoices_tab:
        _show_invoice_matrix(data.invoice_matrix)
    with staff_tab:
        _show_staff(data.staff)
    with operations_tab:
        st.markdown(_CARD_CSS, unsafe_allow_html=True)
        repo = None if data.is_placeholder else _repository()
        show_operations(
            settings=get_settings(),
            students=repo.list_students() if repo is not None else (),
            repository=repo,
            reconcile=_reconcile,
            select=_select,
        )


if __name__ == "__main__":
    main()
