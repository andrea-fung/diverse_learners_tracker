-- invoice_tracking schema, version 1.
-- Applied by storage/db.py:init_db. Every statement is idempotent (IF NOT EXISTS).
-- Natural keys (source, source_id) make every ingestion upsert idempotent.
-- content_hash lets an upsert tell "unchanged" from "updated" cheaply.
-- Dates are ISO-8601 TEXT, money is INTEGER minor units.

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------- TutorBird data

CREATE TABLE IF NOT EXISTS students (
    student_id    TEXT PRIMARY KEY,           -- TutorBird student ID
    source        TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    display_name  TEXT NOT NULL,
    family_id     TEXT,                       -- TutorBird family ID; siblings share it
    family_name   TEXT,
    family_email  TEXT,
    parent_contact_name TEXT,                 -- links households (docs/adr/0015)
    active        INTEGER NOT NULL DEFAULT 1,
    started_on    TEXT,
    inactive_on   TEXT,
    content_hash  TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS ix_students_family ON students (family_id);

CREATE TABLE IF NOT EXISTS staff (
    staff_id      TEXT PRIMARY KEY,           -- from config/staff.yaml
    name          TEXT NOT NULL,
    aliases_json  TEXT NOT NULL DEFAULT '[]',
    content_hash  TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id      TEXT PRIMARY KEY,         -- TutorBird invoice ID
    family_id       TEXT NOT NULL,
    student_id      TEXT,                     -- not in the Zapier Table: NULL
    invoice_number  TEXT,
    issued_on       TEXT NOT NULL,
    due_on          TEXT,
    amount_cents    INTEGER NOT NULL CHECK (amount_cents >= 0),
    currency        TEXT NOT NULL,
    void            INTEGER NOT NULL DEFAULT 0,
    source          TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS ix_invoices_family_issued ON invoices (family_id, issued_on);

-- ---------------------------------------------------------------- parsed evidence

-- One row per invoice attachment that names a known student and billing month
-- (docs/adr/0014). event_key = '<message_id>:<attachment_name>'. First-choice evidence.
CREATE TABLE IF NOT EXISTS student_invoice_events (
    event_key          TEXT PRIMARY KEY,
    email_message_id   TEXT NOT NULL,
    attachment_name    TEXT NOT NULL,         -- personal data: names the student
    sent_on            TEXT NOT NULL,
    billing_month      TEXT NOT NULL,         -- first day of the month, e.g. 2026-10-01
    target_student_id  TEXT,
    score              REAL NOT NULL,
    confidence         TEXT NOT NULL,
    source_text        TEXT NOT NULL,
    rule_id            TEXT NOT NULL,
    content_hash       TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_student_invoice_student
    ON student_invoice_events (target_student_id, billing_month);

-- Family-level summary: one row per invoice email.
-- event_key = '<message_id>:<family_id|unmatched>'.
-- invoice_attachments   = all invoice files (0 = none attached -> review)
-- unnamed_invoice_count = files naming no known student (family fallback)
-- unnamed_by_month_json = of those, the ones whose filename gives a month
-- billing_months_json   = months covered, e.g. ["2026-08-01", "2026-09-01"]
CREATE TABLE IF NOT EXISTS invoice_sent_events (
    event_key              TEXT PRIMARY KEY,
    email_message_id       TEXT NOT NULL,
    sent_on                TEXT NOT NULL,
    invoice_attachments    INTEGER NOT NULL CHECK (invoice_attachments >= 0),
    unnamed_invoice_count  INTEGER NOT NULL
        CHECK (unnamed_invoice_count BETWEEN 0 AND invoice_attachments),
    unnamed_by_month_json  TEXT NOT NULL DEFAULT '[]',  -- [["2026-10-01", 1], ...]
    billing_months_json    TEXT NOT NULL DEFAULT '[]',
    target_family_id   TEXT,
    score              REAL NOT NULL,
    confidence         TEXT NOT NULL,
    source_text        TEXT NOT NULL,
    rule_id            TEXT NOT NULL,
    content_hash       TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_invoice_sent_family ON invoice_sent_events (target_family_id, sent_on);

-- One row per (calendar event, matched staff member).
-- Headers of sent invoice emails (v3), so the review queue can show the email next to
-- its review item. Headers and attachment filenames only: never the body or contents
-- (docs/adr/0010). Only emails that need review are kept; the sync drops an email's
-- headers once a re-read shows it no longer does.
CREATE TABLE IF NOT EXISTS sent_emails (
    message_id        TEXT PRIMARY KEY,
    sent_at           TEXT NOT NULL,
    to_json           TEXT NOT NULL DEFAULT '[]',
    subject           TEXT NOT NULL DEFAULT '',
    attachments_json  TEXT NOT NULL DEFAULT '[]',
    content_hash      TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff_payments (
    event_key          TEXT PRIMARY KEY,
    calendar_event_id  TEXT NOT NULL,
    paid_on            TEXT NOT NULL,
    target_staff_id    TEXT,
    score              REAL NOT NULL,
    confidence         TEXT NOT NULL,
    source_text        TEXT NOT NULL,
    rule_id            TEXT NOT NULL,
    content_hash       TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_staff_payments_staff ON staff_payments (target_staff_id, paid_on);

CREATE TABLE IF NOT EXISTS review_items (
    review_id          TEXT PRIMARY KEY,
    source             TEXT NOT NULL,
    source_id          TEXT NOT NULL,
    target_id          TEXT,
    score              REAL NOT NULL,
    confidence         TEXT NOT NULL,
    source_text        TEXT NOT NULL,
    rule_id            TEXT NOT NULL,
    decision           TEXT NOT NULL DEFAULT 'pending',
    decided_target_id  TEXT,
    decided_at         TEXT,
    issue_key          TEXT,   -- same issue -> same key (v2); NULL = one-off
    UNIQUE (source, source_id)
);

-- Remembered review decisions (v2): an ACCEPTED or REASSIGNED decision on an item with
-- an issue_key applies to every future item with that key, which arrives decided.
-- Addresses the manager confirmed or corrected in review (v4), to add in TutorBird.
-- Shown on the dashboard until the address appears in the students Table.
CREATE TABLE IF NOT EXISTS address_notes (
    household_id  TEXT NOT NULL,
    address       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (household_id, address)
);

-- Months the manager ticked for an email whose invoices named no month (v5). Applied
-- when reading invoice_sent_events (becomes its billing_months), so a re-sync can't
-- overwrite it.
CREATE TABLE IF NOT EXISTS invoice_month_corrections (
    email_message_id  TEXT PRIMARY KEY,
    months_json       TEXT NOT NULL,
    decided_at        TEXT NOT NULL,
    invoices          INTEGER  -- v6: invoices counted for an email with none attached
);

-- Short invoice emails the manager marked "Resolved" on the dashboard (v7): hidden from
-- the incomplete-emails list for good, even as reconcile recomputes the email checks.
CREATE TABLE IF NOT EXISTS resolved_email_checks (
    email_message_id  TEXT PRIMARY KEY,
    resolved_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_rules (
    issue_key   TEXT PRIMARY KEY,
    decision    TEXT NOT NULL,
    target_id   TEXT,
    decided_at  TEXT NOT NULL
);

-- ---------------------------------------------------------------- reconciliation output

-- One row per (level, subject, due date) (docs/adr/0014).
-- level 'student': subject_id = student_id, expected 1.
-- level 'family':  subject_id = family_id, expected = unresolved siblings due,
--                  found = unnamed invoice attachments in the window.
CREATE TABLE IF NOT EXISTS invoice_findings (
    level             TEXT NOT NULL CHECK (level IN ('student', 'family')),
    subject_id        TEXT NOT NULL,
    family_id         TEXT NOT NULL,
    scheduled_on      TEXT NOT NULL,
    student_ids_json  TEXT NOT NULL,
    expected          INTEGER NOT NULL CHECK (expected >= 1),
    found             INTEGER NOT NULL CHECK (found >= 0),
    status            TEXT NOT NULL,
    sent_on           TEXT,
    last_sent_on      TEXT,   -- v8: latest send that counted
    computed_at       TEXT NOT NULL,
    PRIMARY KEY (level, subject_id, scheduled_on)
);
CREATE INDEX IF NOT EXISTS ix_invoice_findings_family ON invoice_findings (family_id);

-- One row per invoice email with known billing months: expected = active students due
-- per month covered, summed (students x months); found = invoice attachments.
CREATE TABLE IF NOT EXISTS invoice_email_checks (
    email_message_id  TEXT PRIMARY KEY,
    family_id         TEXT NOT NULL,
    sent_on           TEXT NOT NULL,
    billing_months_json TEXT NOT NULL,
    expected          INTEGER NOT NULL CHECK (expected >= 0),
    found             INTEGER NOT NULL CHECK (found >= 0),
    missing_json      TEXT NOT NULL DEFAULT '[]',   -- [[student_id, "YYYY-MM-01"], ...]
    computed_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff_payment_findings (
    staff_id      TEXT NOT NULL,
    period_start  TEXT NOT NULL,
    period_end    TEXT NOT NULL,
    due_on        TEXT NOT NULL,
    status        TEXT NOT NULL,
    paid_on       TEXT,
    computed_at   TEXT NOT NULL,
    PRIMARY KEY (staff_id, period_start)
);

-- ---------------------------------------------------------------- reminders (append-only log)

CREATE TABLE IF NOT EXISTS reminder_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key    TEXT NOT NULL,
    kind          TEXT NOT NULL,
    subject_id    TEXT NOT NULL,
    due_on        TEXT NOT NULL,
    outcome       TEXT NOT NULL,
    attempted_at  TEXT NOT NULL,
    message_id    TEXT
);
CREATE INDEX IF NOT EXISTS ix_reminder_log_key ON reminder_log (dedupe_key, outcome);
-- Database-level guarantee: a given dedupe_key can be *sent* at most once.
CREATE UNIQUE INDEX IF NOT EXISTS ux_reminder_log_sent_once
    ON reminder_log (dedupe_key) WHERE outcome = 'sent';
