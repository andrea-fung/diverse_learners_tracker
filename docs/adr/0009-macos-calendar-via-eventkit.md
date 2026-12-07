# 0009. Read the macOS Calendar through EventKit (pyobjc)

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

Staff-payment notes live in the manager's personal calendar (iCloud or "On My Mac"),
and they are the only record of staff payments. We need event titles **and notes** over a
date range, reliably, on macOS.

## Decision

Use **EventKit** via `pyobjc-framework-EventKit` (the `calendar` extra), behind `CalendarSource`.

- It reads every account synced into Calendar.app (iCloud, local, even Google), so iCloud
  and local calendars behave the same.
- Calendars to scan come from `INVOICE_TRACKING_CALENDAR_NAMES`.
- **Permissions:** the first access triggers the macOS prompt. The user grants **Full
  Calendar Access** to the app running Python (Terminal / VS Code, or the venv's Python
  binary under launchd) in System Settings → Privacy & Security → Calendars. If access was
  denied, it must be re-enabled there. The connector raises `PermissionError` with that hint.

## Consequences

- Fast, native date-range queries, and the notes field is available.
- macOS-only, isolated behind the port. Tests use `FakeCalendarSource`.
- The permission is per-app, so running from launchd may need a separate grant.

## Alternatives considered

| Option | Trade-off |
|---|---|
| **AppleScript / `osascript`** | No extra dependency, but very slow on large calendars, brittle text parsing, and needs Automation + Calendar permissions |
| **iCloud CalDAV** | Cross-platform, but needs an app-specific password (a broad credential), covers only iCloud calendars (not "On My Mac"), and means parsing iCalendar |
| **Google Calendar API** | Only if the notes moved to Google Calendar. Not the case |
