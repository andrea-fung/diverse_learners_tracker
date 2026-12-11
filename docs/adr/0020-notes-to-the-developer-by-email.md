# 0020. Notes to the developer by email, from the developer's own account

- **Status:** Accepted
- **Date:** 2026-12-11

## Context

- The manager uses the real tracker's Mac; the developer works on another Mac
  (DESKTOP_APP.md section 12). The two share no data: code goes one way through
  GitHub, and each keeps its own database.
- The manager wants to send the developer a problem or a change request from the
  dashboard.
- The business Gmail sign-in has `gmail.readonly` + `gmail.send.self` (ADR 0010):
  `gmail.send.self` can only send to the business account itself, which is what
  guarantees the tracker can never email a family.

## Decision

1. **A notepad in the Operations tab** (docs/OPERATIONS_TAB.md section 5): a text box
   and **Send**. Sent notes aren't listed; a note that fails stays, with its reason and
   **Retry**, until it's sent.
2. **Notes are sent from the developer's own Gmail account to itself**, with a second
   sign-in that has only `gmail.send.self`: `invoice-tracking auth gmail-notes`, run
   once on the real tracker's Mac by the developer. Its token
   (`secrets/gmail_notes_token.json`) is apart from the business token.
3. **The address is `developer_email` in `config/notes.yaml`**, edited by hand; the tab
   never shows it. The login also asks for `openid` and `userinfo.email`, only so it
   can check the account that signed in is that address; it records the account in
   the token file and refuses (saving nothing) if they differ.
4. **Kept only until sent:** a note is saved in `unsent_notes` (schema v19) just before
   it's sent and deleted once Gmail accepts it. Sent notes live only in the developer's
   Gmail.
5. **The sender uses Gmail's REST endpoint through `google-auth`**, not the Google API
   client, so the desktop app (which sends notes from its window) needn't bundle that
   client. `connectors/email/oauth.py` is now bundled; the reader and the reminder
   sender still aren't.
6. **The developer reads notes in their inbox.** Nothing on the development Mac reads
   them.

## Consequences

- The business account's permissions don't change. The new token can send only to the
  developer's own address and can't read mail; Google enforces both.
- Notes never pass through the business Gmail, so sync (which reads its Sent folder for
  invoice emails) can never mistake a note for an invoice.
- If the Google Cloud app is in "testing" status, the developer's address must be a
  test user, and the sign-in expires after 7 days (as for the business sign-in).
- Changing `developer_email` means signing in again; until then the tab says notes
  aren't set up.
- A note's text, its subject and the developer's address are never logged.

## Alternatives considered

- **The business account sends to the developer's address:** needs `gmail.send`, which
  could email anyone, families included. Rejected.
- **A shared cloud folder, or a Zapier "Messages" table:** no email, but a folder
  shared between two cloud accounts, or one more Zapier table and a write bridge.
  Rejected (11 Dec 2026).
- **Pulling notes into a file in the project** (`notes pull` with a read sign-in to the
  developer's Gmail on the development Mac): not needed; the inbox is enough.
