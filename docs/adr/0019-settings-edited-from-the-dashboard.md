# 0019. Edit staff and cash/cheque families from the dashboard

- **Status:** Accepted
- **Date:** 2026-12-11

## Context

- The manager changes `staff.yaml` (new staff, wages, a staff member leaving) and
  `payment_method.yaml` (a family starting or stopping cash or cheque) a few times a
  year. Editing YAML by hand is error-prone: one bad indent stops every run.
- The dashboard's only writes were review decisions (ADR 0011).
- Lessons are matched to staff by name on every run, over the last 186 days of
  calendar. Deleting a staff member turns their recent lessons into "Which staff member
  taught this?" cards.

## Decision

1. **The Operations tab edits both files** (docs/OPERATIONS_TAB.md sections 3 and 4).
   Edits stay on screen until **Save**; **Cancel** throws them away.
2. **One save path, `config_edit.py`:** build the file (the example file's header, then
   the data), check it with the loader every command uses, refuse if the file changed
   since it was read, back up the old copy to `config/backup/<name>.<time>`, then write
   a temporary file and rename it over the old one (owner-only). Reconcile runs after a
   save, as after a review decision.
3. **Staff are never deleted from the tab.** **Mark as left** sets `has_left: true`, so
   their lessons and payments still match them; they're hidden under "Show former
   staff". A new staff member gets the next free `staff-NNN`; an ID never changes.
4. **Cash/cheque families are added by name** (a search over the families in the
   database), never by typing a family ID.
5. `.env`, `rules.yaml`, `matching_rules.yaml`, `invoice_schedules.yaml` and
   `notes.yaml` stay hand-edited.

## Consequences

- Comments the manager wrote between entries are lost on the first save; the fixed
  header explains every field, and the old file is in `config/backup/`. No new
  dependency (PyYAML only).
- A hand edit and a dashboard edit can't silently overwrite each other: the save is
  refused and the tab asks to reload.
- `update-rules` never touches these files, so dashboard edits survive app updates.
- Names, wages and family IDs are never logged: a log line says only which file was
  saved and how many entries it has.

## Alternatives considered

- **`ruamel.yaml`, to keep the manager's comments:** a new dependency in the app
  bundle, for comments the files don't need. Rejected (11 Dec 2026).
- **A real Remove for staff:** creates review cards for every recent lesson and drops
  them from the pay balance. Rejected; `has_left` instead.
- **Moving the settings into the database:** a second place for the same facts, and
  the CLI and launchd job read the YAML. Rejected.
