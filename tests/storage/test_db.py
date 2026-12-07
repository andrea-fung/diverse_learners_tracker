from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import Engine, inspect

from invoice_tracking.settings import Settings
from invoice_tracking.storage.db import SCHEMA_VERSION, current_schema_version, init_db

EXPECTED_TABLES = {
    "schema_meta",
    "students",
    "staff",
    "invoices",
    "student_invoice_events",
    "invoice_sent_events",
    "staff_payments",
    "review_items",
    "review_rules",
    "sent_emails",
    "address_notes",
    "invoice_month_corrections",
    "resolved_email_checks",
    "invoice_findings",
    "invoice_email_checks",
    "staff_payment_findings",
    "reminder_log",
}


def test_init_creates_all_tables(engine: Engine) -> None:
    assert set(inspect(engine).get_table_names()) >= EXPECTED_TABLES
    assert current_schema_version(engine) == SCHEMA_VERSION


def test_init_is_idempotent(engine: Engine) -> None:
    assert init_db(engine) == SCHEMA_VERSION
    assert init_db(engine) == SCHEMA_VERSION


def test_database_refuses_sending_same_reminder_twice(settings: Settings, engine: Engine) -> None:
    insert = (
        "INSERT INTO reminder_log (dedupe_key, kind, subject_id, due_on, outcome, attempted_at) "
        "VALUES ('k', 'invoice_not_sent', 's', '2026-11-15', ?, '2026-11-16T12:00:00+00:00')"
    )
    with sqlite3.connect(settings.db_path) as conn:
        conn.execute(insert, ("dry_run",))
        conn.execute(insert, ("dry_run",))  # dry runs may repeat
        conn.execute(insert, ("sent",))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("sent",))


def test_upsert_is_keyed_on_natural_key(settings: Settings, engine: Engine) -> None:
    insert = (
        "INSERT INTO invoices (invoice_id, family_id, issued_on, amount_cents, currency, "
        "source, source_id, content_hash, updated_at) "
        "VALUES (?, 'f', '2026-11-01', 100, 'USD', 'tutorbird_zapier_tables', 'TB-I-1', 'h', 'now')"
    )
    with sqlite3.connect(settings.db_path) as conn:
        conn.execute(insert, ("TB-I-1",))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("TB-I-1-dup",))  # same (source, source_id)


def test_wal_mode_enabled(settings: Settings, engine: Engine) -> None:
    with engine.connect() as conn:
        mode = conn.exec_driver_sql("PRAGMA journal_mode").scalar()
    assert mode == "wal"


def test_version_1_database_is_upgraded_in_place(settings: Settings) -> None:
    """A database created before issue keys (v1) gains them on the next start."""
    with sqlite3.connect(settings.db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO schema_meta VALUES ('schema_version', '1');
            CREATE TABLE review_items (
                review_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                target_id TEXT, score REAL NOT NULL, confidence TEXT NOT NULL,
                source_text TEXT NOT NULL, rule_id TEXT NOT NULL,
                decision TEXT NOT NULL DEFAULT 'pending', decided_target_id TEXT,
                decided_at TEXT, UNIQUE (source, source_id)
            );
            INSERT INTO review_items (review_id, source, source_id, score, confidence,
                source_text, rule_id) VALUES ('r1', 'gmail', 'x', 0.5, 'low', 't', 'rule');
            """
        )
    from invoice_tracking.storage.db import make_engine

    engine = make_engine(settings.db_path)
    assert init_db(engine) == SCHEMA_VERSION == 8
    columns = {c["name"] for c in inspect(engine).get_columns("review_items")}
    assert "issue_key" in columns
    assert "review_rules" in inspect(engine).get_table_names()
    with sqlite3.connect(settings.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM review_items").fetchone() == (1,)  # kept
