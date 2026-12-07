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

SCHEMA_VERSION = 8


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


def _v3_sent_emails(raw: sqlite3.Connection) -> None:
    """v2 -> v3: the ``sent_emails`` table is created by schema.sql; nothing to alter."""


def _v4_address_notes(raw: sqlite3.Connection) -> None:
    """v3 -> v4: the ``address_notes`` table is created by schema.sql."""


_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    2: _v2_review_issue_keys,
    3: _v3_sent_emails,
    4: _v4_address_notes,
    5: lambda raw: None,  # v4 -> v5: invoice_month_corrections is created by schema.sql
    6: lambda raw: _add_column(raw, "invoice_month_corrections", "invoices", "INTEGER"),
    7: lambda raw: None,  # v6 -> v7: resolved_email_checks is created by schema.sql
    8: lambda raw: _add_column(raw, "invoice_findings", "last_sent_on", "TEXT"),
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
