# Test fixtures

**Everything here is fictional** unless the table below says otherwise. Names (Alex and Jamie
Example, Jordan Sample, Riley Placeholder, Casey Tutor, Morgan Teacher, Sam Instructor),
addresses (`*.example.test`), IDs and amounts are invented.

Built-in scenarios: `fam-example` has two siblings (Alex, and Jamie who started 2026-09-01);
Riley (`fam-placeholder`) went inactive on 2026-11-01. Emails use the real attachment naming
(`Invoice to <student>_<Month> <Year>.pdf`, docs/adr/0014):
`msg-fake-001` names both siblings; `msg-fake-002` has an unnamed invoice PDF plus a
non-invoice file (family fallback); `msg-fake-004` has no attachment (goes to review);
`msg-fake-005` covers two months, without "to" and with a missing year; `msg-fake-006` names
someone who isn't a student (family fallback); `msg-fake-007` is a reply with no attachment
(skipped); `msg-fake-008` has the subject "October 2026" but an invoice attachment (counted);
`msg-fake-009` covers September and October for both siblings but carries 3 of the 4
invoices (Jamie's October one is missing).

| Path | Shape | Used by |
|---|---|---|
| `tutorbird/*.json` | Domain models (`Student`, `Invoice`) as a `TutorBirdSource` returns them | `FakeTutorBirdSource`, storage/sync tests |
| `zapier_tables/invoices_bridge_output.json` | Output of `bridges/zapier_tables/read.mjs` (Zapier SDK `listTableRecords`) for the invoices Table. **Field names are the real 18 fields** (fictional values); the first real run confirmed `data` is keyed by field name | `ZapierTablesSource` tests |
| `zapier_tables/students_bridge_output.json` | Bridge output for the students Table, the **only** source of students. Real field names; fictional values: two siblings, `""` and `null` empties, an `Email` holding a phone number. Date format of `Date Started`/`Inactive Date` is a guess (blank in the real Table) | `ZapierTablesSource` student tests |
| `emails/sent_messages.json` | `RawEmail` list | `FakeEmailReader`, email parser tests |
| `emails/expected.json` | What the parser should extract from each message | email parser tests (next task) |
| `calendar/events.json` | `RawCalendarEvent` list, including messy notes | `FakeCalendarSource`, calendar parser tests |
| `calendar/expected.json` | What the parser should extract from each event | calendar parser tests (next task) |
