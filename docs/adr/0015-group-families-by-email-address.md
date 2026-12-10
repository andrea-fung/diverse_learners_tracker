# 0015. Group families into households by email address and parent name

- **Status:** Accepted (amends [0013](0013-track-invoices-per-family.md))
- **Date:** 2026-12-03

## Context

- ADRs 0013 and 0014 group siblings by TutorBird's family ID.
- The first read of the real Zapier students Table (Dec 2026) had 18 students and 18
  different family IDs. At least one pair of siblings with the same parent had
  **separate family IDs**: TutorBird can put siblings in separate family accounts.
- Invoice emails go to the parent's address. The email is what the manager actually
  uses to reach a family, so it is the better grouping key.
- That sibling pair's two addresses differed by two swapped letters, a typo. Grouping
  by email only works if typos are caught.

## Decision

1. Students are grouped into **households** (`domain/households.py`,
   `HouseholdIndex.build`). Two students are in the same household if they share any
   of these (links are transitive):
   - a family email address (compared lower-case and trimmed);
   - a Parent Contact 1 name, first **and** last (compared lower-case, spaces
     collapsed; ignored unless both parts are filled in);
   - a TutorBird family ID.
2. A value in the email field that isn't shaped like an address (TutorBird lets a phone
   number in) counts as no email. Students with no email or parent name stay grouped by
   family ID.
3. A household's ID is its **smallest TutorBird family ID** (or its smallest student
   ID if it has no family ID). The address is never the ID, so emails stay out of
   database keys, reminder dedupe keys and logs.
4. Everything ADRs 0013 and 0014 call a "family" is now a household:
   - due dates and sibling counts;
   - which family an email was sent to (recipient address → household);
   - "different family" checks;
   - findings, email checks and reminders.

   A Zapier invoice's family ID maps to its household through `HouseholdIndex.by_family`.
5. `near_duplicate_emails` finds addresses on the same domain whose local parts differ by
   at most 2 letter edits (a swap counts as one), ignoring short local parts. Each pair
   becomes a review item at sync ("Family email may be mistyped", built 10 Dec 2026;
   its ID is a hash of the pair, never the addresses). Addresses are **never merged
   automatically**: the manager fixes the address in TutorBird and the Zapier Table,
   and the card closes on the next sync, or answers "Not a typo".

## Consequences

- Siblings TutorBird split across family accounts are counted and reminded together.
- A household's ID can change if its smallest family ID leaves (for example, a sibling's
  account is deleted). Findings are recomputed on every reconcile, so the only effect is
  that a reminder may be sent again under the new ID.
- Two unrelated families who share an address (for example, a shared office email), or
  whose Parent Contact 1 has exactly the same first and last name, would be merged. Not
  seen in the data; revisit if it happens (a "never merge" list in config would fix it).
- The parent name also covers an email typo: siblings whose addresses differ still
  group when the parent's name matches. The near-duplicate review still flags the typo,
  because invoices sent to the wrong address may never arrive.
- A changed email address in TutorBird regroups students on the next sync, once the
  Zapier Table has been updated.

## Alternatives considered

- **TutorBird family ID only (ADRs 0013/0014):** splits siblings with separate accounts.
- **A manual mapping in config:** exact, but has to be maintained by hand, and every new
  split family is missed until someone notices.
- **Parent name alone:** catches the observed pair, but misses siblings whose parent name
  was entered differently, so it is used alongside email and family ID instead.
