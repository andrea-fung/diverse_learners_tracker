# 0010. Use the Gmail API with one narrow token: read sent mail, send only to yourself

- **Status:** Accepted (revised Dec 2026: one token with `gmail.send.self`, replacing two
  separate tokens)
- **Date:** 2026-11-12, revised 2026-12-04

## Context

The manager uses Gmail. The system needs to **read sent mail** (to find invoice emails)
and **send reminders** to the manager. Each capability should have the narrowest
permission it can.

The first version used two tokens: `gmail.readonly` and `gmail.send`. `gmail.send` can
email *anyone*, so a single token holding both would have been able to read the mailbox
and email families. Keeping them apart limited the damage of a leak or a bug.

In Dec 2026 the manager's Google Cloud project offered **`gmail.send.self`** ("Send email
to yourself"). It can only send to the signed-in account, and reminders only ever go to
the manager. (It wasn't in Google's public scope list we checked; it was confirmed in the
project's Data access page, and is verified by `invoice-tracking auth test-email`.)

## Decision

- Use the **Gmail API** (google-api-python-client + google-auth-oauthlib, the `gmail` extra)
  with an OAuth client of type *Desktop app*.
- **One login, one token**: `invoice-tracking auth gmail` grants `gmail.readonly` and
  `gmail.send.self` together and saves `secrets/gmail_token.json` (owner-only).
- `GmailReader` and `GmailSender` load that token, each checking only for its own scope.
  The reader has no send method and the sender no read method (tested). Only the
  reminder service receives an `EmailSender`.
- Reminders are addressed to `INVOICE_TRACKING_MANAGER_EMAIL`, which must be the
  signed-in account: login, `auth test-email` and `remind --live` check this and stop
  if they differ.
- Reading uses Gmail search (`in:sent (invoice OR statement OR bill) after:<epoch>`) to
  fetch only candidate messages, headers and attachment filenames only.

## Consequences

- One consent flow instead of two.
- A leaked token can read the mailbox and send email **to the manager only**: it can't
  email families or anyone else.
- If Google ever removes `gmail.send.self`, fall back to a separate `gmail.send` token
  (the original design) rather than adding `gmail.send` to this one.
- The Operations tab's notepad has its own, second token, to the developer's account,
  also `gmail.send.self` only (ADR 0020, 11 Dec 2026). This token is unchanged.
- Needs a Google Cloud project. An unverified app for personal use is fine at this scale.
  Refresh tokens of apps in "testing" status expire after 7 days, so publish the app or
  re-authorise.

## Alternatives considered

- **Two tokens, `gmail.readonly` + `gmail.send`** (the original decision): strongest
  separation, one extra login; `gmail.send` is broader than needed.
- **One token with `gmail.readonly` + `gmail.send`:** could email anyone; rejected.
- **IMAP/SMTP:** needs an app password, which grants full mailbox access. Search is weaker.
