# 0017. Track staff pay as a running balance of lessons and payments

- **Status:** Accepted
- **Date:** 2026-12-10

## Context

- Staff are paid by e-transfer about twice a month, on a weekend near the 1st and the
  15th. The date moves by a few days, and an amount doesn't line up with any fixed
  period.
- The first build (9 Dec 2026) used pay periods: 1st–14th and 15th–end, each due the
  day after it ended, with "overdue" findings and reminders. A second version tried
  periods ending on the weekend nearest the 1st and 15th. Both flagged payments as
  late or short when nothing was wrong.
- What a staff member is owed comes from the lessons calendar (ADR 0009): one event per
  lesson, its title naming the teacher, its length the time worked. Payments come from
  Beem confirmations (ADR 0016).
- Lessons are 50 minutes but charged as 60. Three 50-minute lessons at $60/h were paid
  $180.

## Decision

1. **No pay periods, due dates, overdue status or staff reminders.** Each staff member
   has one running balance (`staff_balance` in `services/reconciliation.py`).
2. **Every lesson adds what it's worth:** minutes charged × hourly wage from
   `staff.yaml`, rounded to the cent. `staff_payments.charged_minutes` in `rules.yaml`
   maps a lesson length to the minutes charged (`50: 60`); other lengths count as they
   are.
3. **Which lessons count:** lessons that have started, from `reconciliation.start_on`.
   The owner's lessons (`owner_names`) are skipped. An absent lesson counts unless
   TutorBird's attendance says "Absent, notice given". A group lesson counts once.
4. **Every payment pays off the oldest unpaid lessons first.** Payments beyond what's
   owed are credit. A balance within `staff_payments.amount_tolerance` of zero is paid
   up.
5. **Stored per staff member with weekly totals** (`staff_balances`, schema v16):
   Monday-to-Sunday weeks, what each week's lessons are worth, and how much of that is
   still unpaid.
6. **The dashboard shows it as a matrix:** staff down, the latest
   `dashboard.staff_weeks` weeks (12) across. A week is coloured once all its lessons are
   paid. The "Staff pay owed" tile adds up everyone's unpaid lessons.

## Consequences

- Payments no longer have to match a period, so an early, late or combined payment is
  simply applied to the oldest lessons.
- Nothing reminds the manager about unpaid staff. Unpaid weeks stay uncoloured on the
  matrix, and the tile shows the total owed.
- The balance is recomputed on every reconcile, so a lesson added or cancelled late can
  move a paid week back to unpaid, or create credit.
- A staff member with no `hourly_wage` shows "wage not set". Their hours still show.
- Paying a staff member for a different length than the lesson needs a
  `charged_minutes` entry. Group lessons by a staff member at a different rate would
  need a group rate in `staff.yaml` (not needed today: only the owner teaches groups).

## Alternatives considered

- **Fixed periods (1st–14th, 15th–end) with due dates** (the first build): flagged
  normal payments as late or short. Replaced.
- **Periods ending on the nearest weekend:** closer, but a payment a few days off still
  landed in the wrong period.
- **Matching each payment to the lessons since the previous payment:** breaks when a
  payment is split, missed or covers less than everything taught.
