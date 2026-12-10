# 0005. Isolate fuzzy matching, score every match, and send uncertain ones to review

- **Status:** Accepted
- **Date:** 2026-11-12

## Context

Calendar notes ("paid Casey", "Mo paid - Oct", "staff member paid") and invoice
emails ("Statement for Jordon attached") are messy. Calendar notes are the *only*
record of staff payments, so a wrong silent match means a wrong "paid" status.

*Updated 9–10 Dec 2026:* calendar "paid" notes were never built; payments come from
e-transfer emails instead ([ADR 0016](0016-payments-from-interac-email-headers.md)). The
same rule applies there: payer names, staff names in
Beem subjects and students in lesson events are matched here, and anything uncertain
goes to the review queue.

## Decision

- All matching logic lives in `matching/`. All patterns and thresholds live in
  `config/matching_rules.yaml`, and each rule has an ID.
- Every result is a `ParsedMatch(target_id, score, confidence, source_text, rule_id)`.
  `confidence` is bucketed by thresholds: ≥ `accept` gives HIGH, ≥ `review` gives MEDIUM,
  and anything lower gives LOW.
- **Only HIGH matches with a target are accepted automatically.** Everything else is stored
  as a `ReviewItem` and shown in the dashboard's review queue. Ties between candidates
  are downgraded to MEDIUM.
- Generic phrases that name nobody ("staff member paid") are always sent to review.
- Email matching prefers exact recipient-address matches (score 1.0) over name text.
- Scoring uses rapidfuzz over each person's name and aliases (`config/staff.yaml`).

## Consequences

- Every automatic decision can be audited back to its text and rule.
- Behaviour is tuned by editing YAML, not code. Adding an alias fixes a recurring miss.
- The manager must clear the review queue for those items to count.

## Alternatives considered

- **Exact string matching only:** misses "Mo", typos and word order.
- **LLM classification:** more flexible, but sends personal data to a third party and is
  non-deterministic. It could be revisited as an optional second opinion feeding the same review queue.
