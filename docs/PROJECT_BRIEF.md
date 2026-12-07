# Task: Scaffold the `invoice_tracking` repository

Create a well-structured, production-quality repository at `Automation_projects/invoice_tracking`. This first task covers the **structure and foundations only**: folders, configuration, interfaces, stubs, tests and documentation. Do not implement full business logic yet. A clean skeleton with clear boundaries matters more right now than working features. Each component will be built out in later tasks.

## Context: what this system will do

This automates admin for a tutoring business that uses TutorBird for scheduling and billing. The finished system will:

1. **TutorBird ingestion** — Connect to TutorBird via MCP to pull students, staff, staff payments and invoices.
2. **Email parsing** — Read emails sent by the manager to identify which invoices have been sent to which students.
3. **Calendar parsing** — Read the manager's personal macOS Calendar and detect event notes such as "staff member paid" to determine when each staff member was paid.
4. **Tracker dashboard** — Combine all three sources into an invoice and staff-payment tracker shown as a dashboard that refreshes when new data arrives.
5. **Reminders** — If the manager is late sending invoices or paying staff, send them a reminder email.

## Before writing any files

1. Check whether TutorBird provides an MCP server or a public API, and tell me what you find. Do not assume one exists. Whatever the answer, put TutorBird access behind an interface so the data source can change without affecting the rest of the code.
2. Propose the folder tree, the tech stack and the key design decisions, each with a one-line justification. Then **stop and wait for my approval** before creating anything.
3. List any assumptions you're making and any questions whose answers would change the design.

## Architecture requirements

- **Layered, decoupled design.** Keep these layers separate:
  - *connectors*: TutorBird, email, calendar
  - *parsers/extractors*: turn raw emails and calendar notes into structured records
  - *domain models*: Student, Staff, Invoice, StaffPayment, Reminder
  - *storage*
  - *reconciliation logic*: matching invoices and payments against what was expected
  - *dashboard*
  - *notifications*
- Business logic must never call external services directly. It depends on interfaces, so every connector can be swapped for a fake in tests.
- **Single source of truth.** One local store, such as SQLite, that all connectors write to and the dashboard reads from. Ingestion must be idempotent: re-running it never creates duplicates.
- **Lateness rules live in configuration, not code.** Examples: invoices due by the Nth of the month, staff paid within X days of a session.
- **Reminders must be safe.**
  - Include a dry-run mode that is on by default.
  - Deduplicate so the same reminder isn't sent twice.
  - Log every reminder that is sent.
- **Fuzzy text gets its own module.** Calendar notes like "paid Sarah" or "staff member paid" and invoice emails are messy. Keep matching rules in one place, and have the parser return a confidence level with each match plus the source text. Low-confidence matches should be flagged for review rather than silently accepted.
- **macOS Calendar access.** Choose an approach (EventKit, AppleScript/`osascript`, or iCloud CalDAV) and explain the trade-offs, including the permissions the user must grant.
- **Email access.** Recommend Gmail API vs IMAP and explain why. Use separate read and send capabilities so each has the narrowest permission scope it needs.

## Quality standards

- **Stack:** Python 3.11+ unless you have a strong reason otherwise. Use `pyproject.toml`, type hints throughout, and pydantic, or dataclasses, for models.
- **Tooling:** ruff for linting and formatting, mypy, pytest, and pre-commit hooks.
- **Tests:** a `tests/` tree that mirrors `src/`, with fixtures containing sample, fake TutorBird responses, emails and calendar events. Include at least one placeholder test per module so the test suite runs green from day one.
- **Secrets:**
  - Nothing sensitive is committed.
  - Provide `.env.example` and add `.env` and credential files to `.gitignore`.
  - Load configuration through a single settings module.
- **Personal data:** the data includes students' and staff names and payment information. Don't log it, and keep sample fixtures fully fictional.
- **Logging:** structured logging configured in one place.
- **Entry points:** a CLI with commands such as `sync`, `reconcile`, `dashboard` and `remind`, so each stage runs independently. Also provide a `Makefile` or equivalent for common tasks.
- **Documentation:**
  - `README.md` covering purpose, an architecture overview (an ASCII or Mermaid diagram), setup, and how to run each stage.
  - A `docs/` folder containing one architecture decision record per major choice.
- **Stubs:** each stub has a docstring explaining its responsibility, inputs and outputs, and a `NotImplementedError` or `TODO` marking what the next task should build.

## Definition of done

- The approved folder tree exists, with all config and tooling files in place.
- `pip install -e .`, linting, type checking and `pytest` all pass.
- The README lets someone new understand the system and its build order.
- You finish with a summary that includes:
  - what you created
  - any deviations from this brief and why
  - a recommended order for implementing the five components
