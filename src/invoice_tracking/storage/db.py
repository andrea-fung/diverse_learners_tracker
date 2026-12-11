"""SQLite engine creation and schema initialisation.

``make_engine(path)`` returns a SQLAlchemy engine with foreign keys and WAL mode
on (WAL lets the dashboard read while a sync writes). ``init_db(engine)`` applies
``schema.sql``. It is idempotent and records the schema version in ``schema_meta``.

Migrations: bump ``SCHEMA_VERSION`` and add an ``ALTER``/``CREATE`` step in
``_MIGRATIONS``. Alembic was deliberately left out for now (docs/adr/0003).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, create_engine, event, text

SCHEMA_VERSION = 19


def _v2_review_issue_keys(raw: sqlite3.Connection) -> None:
    """v1 -> v2: review items get an ``issue_key`` (review_rules is in schema.sql)."""
    columns = {row[1] for row in raw.execute("PRAGMA table_info(review_items)")}
    if "issue_key" not in columns:
        raw.execute("ALTER TABLE review_items ADD COLUMN issue_key TEXT")


#: version -> function applying the upgrade from (version - 1).
def _add_column(raw: sqlite3.Connection, table: str, column: str, kind: str) -> None:
    """Add ``column`` to ``table`` unless it's there (fresh databases have it already)."""
    if column not in {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}:
        raw.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _has_table(raw: sqlite3.Connection, table: str) -> bool:
    found = raw.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return found.fetchone() is not None


def _v3_sent_emails(raw: sqlite3.Connection) -> None:
    """v2 -> v3: the ``sent_emails`` table is created by schema.sql; nothing to alter."""


def _v4_address_notes(raw: sqlite3.Connection) -> None:
    """v3 -> v4: the ``address_notes`` table is created by schema.sql."""


def _v10_staff_payments(raw: sqlite3.Connection) -> None:
    """v9 -> v10: staff payments come from bank emails, not calendar notes. The old
    ``staff_payments`` table was never filled (the notes parser was never built), so it
    is replaced; its pending review items, if any, are left to the sync's cleanup.
    Findings gain hours, owed, paid, credit and payment dates (until v15 drops them)."""
    columns = {row[1] for row in raw.execute("PRAGMA table_info(staff_payments)")}
    if "calendar_event_id" in columns:
        raw.execute("DROP TABLE staff_payments")
        raw.execute("DROP INDEX IF EXISTS ix_staff_payments_staff")
        raw.executescript(_schema_sql())  # recreates it, with its index
    for column, kind in (
        ("minutes", "INTEGER NOT NULL DEFAULT 0"),
        ("owed_cents", "INTEGER"),
        ("paid_cents", "INTEGER NOT NULL DEFAULT 0"),
        ("credit_cents", "INTEGER NOT NULL DEFAULT 0"),
        ("paid_dates_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if _has_table(raw, "staff_payment_findings"):
            _add_column(raw, "staff_payment_findings", column, kind)


def _v15_staff_balances(raw: sqlite3.Connection) -> None:
    """v14 -> v15: staff pay is a running balance (``staff_balances``, created by
    schema.sql); the period findings, recomputed on every reconcile, are dropped."""
    raw.execute("DROP TABLE IF EXISTS staff_payment_findings")


def _v16_staff_weeks(raw: sqlite3.Connection) -> None:
    """v15 -> v16: staff balances keep weekly totals instead of unpaid lessons. The
    table is rebuilt (balances are recomputed on every reconcile)."""
    raw.execute("DROP TABLE IF EXISTS staff_balances")
    raw.executescript(_schema_sql())


def _v18_cash_marks(raw: sqlite3.Connection) -> None:
    """v17 -> v18: a cash/cheque mark keeps only the day it was clicked (``marked_on``);
    the date received and the method are no longer asked. Rebuilds a table made with
    the first v17 layout, keeping its marks (their date received becomes ``marked_on``)."""
    if not _has_table(raw, "cash_payments"):
        return
    columns = {row[1] for row in raw.execute("PRAGMA table_info(cash_payments)")}
    if "marked_on" in columns:
        return
    raw.execute("ALTER TABLE cash_payments RENAME TO cash_payments_v17")
    raw.executescript(_schema_sql())
    raw.execute(
        "INSERT INTO cash_payments (household_id, billing_month, marked_on) "
        "SELECT household_id, billing_month, paid_on FROM cash_payments_v17"
    )
    raw.execute("DROP TABLE cash_payments_v17")


_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    2: _v2_review_issue_keys,
    3: _v3_sent_emails,
    4: _v4_address_notes,
    5: lambda raw: None,  # v4 -> v5: invoice_month_corrections is created by schema.sql
    6: lambda raw: _add_column(raw, "invoice_month_corrections", "invoices", "INTEGER"),
    7: lambda raw: None,  # v6 -> v7: resolved_email_checks is created by schema.sql
    8: lambda raw: _add_column(raw, "invoice_findings", "last_sent_on", "TEXT"),
    9: lambda raw: None,  # v8 -> v9: lessons is created by schema.sql
    10: _v10_staff_payments,
    11: lambda raw: None,  # v10 -> v11: family_payments is created by schema.sql
    # v11 -> v12: lessons keep their students; attendance is created by schema.sql
    12: lambda raw: _add_column(raw, "lessons", "students_json", "TEXT NOT NULL DEFAULT '[]'"),
    # v12 -> v13: invoices keep their billing period start; family_payment_findings is
    # created by schema.sql
    13: lambda raw: _add_column(raw, "invoices", "period_start", "TEXT"),
    14: lambda raw: None,  # v13 -> v14: parent_names is created by schema.sql
    # v14 -> v15: staff pay is a running balance, not periods; staff_balances is created
    # by schema.sql, and the period findings (recomputed on every reconcile) go
    15: _v15_staff_balances,
    16: _v16_staff_weeks,
    17: lambda raw: None,  # v16 -> v17: cash_payments is created by schema.sql
    18: _v18_cash_marks,
    19: lambda raw: None,  # v18 -> v19: unsent_notes is created by schema.sql
}

#: Run after the migrations, so they can rely on columns a migration added.
_POST_MIGRATION_SQL = (
    "CREATE INDEX IF NOT EXISTS ix_review_items_issue ON review_items (issue_key, decision)"
)


def make_engine(db_path: Path | str) -> Engine:
    """Create an engine for ``db_path`` (``":memory:"`` for tests), creating parent dirs."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path}")

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        if str(db_path) != ":memory:":
            cursor.execute("PRAGMA journal_mode = WAL")
        cursor.close()

    return engine


def _schema_sql() -> str:
    return resources.files("invoice_tracking.storage").joinpath("schema.sql").read_text("utf-8")


def current_schema_version(engine: Engine) -> int | None:
    """Return the applied schema version, or ``None`` for an uninitialised database."""
    with engine.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'")
        ).first()
        if exists is None:
            return None
        row = conn.execute(
            text("SELECT value FROM schema_meta WHERE key = 'schema_version'")
        ).first()
        return int(row[0]) if row else None


def init_db(engine: Engine) -> int:
    """Create or upgrade the schema. Safe to run repeatedly. Returns the schema version."""
    before = current_schema_version(engine)
    # executescript manages its own transaction, so use the raw DBAPI connection
    # rather than a SQLAlchemy transaction.
    pooled = engine.raw_connection()
    try:
        raw = cast(sqlite3.Connection, pooled.driver_connection)
        raw.executescript(_schema_sql())
        for version in range((before or SCHEMA_VERSION) + 1, SCHEMA_VERSION + 1):
            _MIGRATIONS[version](raw)
        raw.execute(_POST_MIGRATION_SQL)
        raw.execute(
            "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
        raw.commit()
    finally:
        pooled.close()
    return SCHEMA_VERSION
