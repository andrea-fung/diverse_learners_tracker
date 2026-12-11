# 0011. Build the tracker as a local Streamlit dashboard

- **Status:** Accepted (amended by 0019 and 0020, 11 Dec 2026: the Operations tab also writes `staff.yaml`, `payment_method.yaml` and unsent notes)
- **Date:** 2026-11-12

## Context

The manager needs one place to see invoice and staff-payment status, clear the review
queue, and check what reminders went out. It must refresh when new data arrives, and it
must not expose personal data beyond the Mac.

## Decision

- **Streamlit**, served on `localhost` only (`invoice-tracking dashboard`).
- `dashboard/view_model.py` is pure Python (testable without Streamlit). `dashboard/app.py` only renders.
- **Sections:** summary tiles · invoice tracker · staff payment tracker · review queue ·
  reminder log · on-time trend.
- **Refresh:** a fragment polls `last_sync_at` every 60 s and reruns the page when it changes.
- **Writes:** only review decisions, through the narrow `ReviewDecisions` port. Everything
  else is read-only.
- Until storage exists, the page renders fictional placeholder data with a banner.
  `tests/dashboard/test_app.py` smoke-tests it with Streamlit's `AppTest`.

## Consequences

- No frontend build, and quick to iterate.
- Streamlit is a heavy dependency, kept in the optional `dashboard` extra.

## Alternatives considered

- **FastAPI + HTMX:** more control, much more code.
- **Google Sheets / Zapier Interfaces:** would push personal data to third parties and
  spend Zapier tasks.
- **Static HTML report:** no review actions and no live refresh.
