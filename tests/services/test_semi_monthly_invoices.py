"""Semi-monthly invoice schedules, end to end. DISABLED (Dec 2026).

Semi-monthly schedules are not needed for now, so every test below is commented
out. To restore: uncomment this file and ``SemiMonthlySchedule`` in
domain/schedules.py.
"""

# """Semi-monthly invoice schedules, end to end through reconciliation.
#
# Scenario (fictional): the Example Family. Alex (``a``) is invoiced semi-monthly on the
# 1st and 16th; Jamie (``j``) monthly on the 1st. With ``billing_month: previous``, both
# of Alex's November due dates (Nov 1 and Nov 16) bill October, so October needs **two**
# invoices for Alex and one for Jamie. Invoice filenames only name the month
# (``Invoice to Alex_October 2026.pdf``), so the k-th due date in a billing month is
# resolved by the k-th invoice for that month, by send date (docs/adr/0014).
# """
#
# from __future__ import annotations
#
# from collections.abc import Mapping
# from datetime import date
#
# import pytest
#
# from invoice_tracking.domain.enums import (
#     BillingMonth,
#     Confidence,
#     InvoiceMatchLevel,
#     InvoiceStatus,
# )
# from invoice_tracking.domain.models import InvoiceFinding, InvoiceSentEvent, ParsedMatch, Student
# from invoice_tracking.domain.schedules import (
#     InvoiceScheduleBook,
#     SemiMonthlySchedule,
#     scheduled_dates,
# )
# from invoice_tracking.services.reconciliation import (
#     check_invoice_email,
#     count_family_invoices,
#     due_by_billing_month,
#     family_due_dates,
#     match_student_invoices,
# )
# from tests.fakes.fixtures import load_models
# from tests.todo import todo
#
# OCT, NOV = date(2026, 10, 1), date(2026, 11, 1)
# NOV1, NOV16, DEC1 = date(2026, 11, 1), date(2026, 11, 16), date(2026, 12, 1)
# STUDENT, FAMILY = InvoiceMatchLevel.STUDENT, InvoiceMatchLevel.FAMILY
#
# #: Alex semi-monthly (1st + 16th), Jamie monthly (1st): due dates in November.
# DUE = {NOV1: ("a", "j"), NOV16: ("a",)}
# #: Alex alone.
# ALEX_ONLY = {NOV1: ("a",), NOV16: ("a",)}
#
# SCHEDULES = InvoiceScheduleBook.from_config(
#     {
#         "defaults": {"cadence": "monthly", "day": 1},
#         "students": [{"student_id": "TB-S-0001", "cadence": "semi-monthly", "days": [1, 16]}],
#     }
# )
#
# Row = tuple[InvoiceMatchLevel, str, date, int, int, InvoiceStatus]
#
#
# def _rows(findings: list[InvoiceFinding]) -> list[Row]:
#     return [
#         (f.level, f.subject_id, f.scheduled_on, f.expected, f.found, f.status) for f in findings
#     ]
#
#
# # ---- schedule: two due dates a month
#
#
# def test_student_semi_monthly_schedule_loads_from_config() -> None:
#     assert SCHEDULES.schedule_for("TB-S-0001") == SemiMonthlySchedule(days=(1, 16))
#     assert SCHEDULES.schedule_for("TB-S-0004").cadence == "monthly"
#
#
# @todo
# def test_semi_monthly_window_is_inclusive_at_both_ends() -> None:
#     assert scheduled_dates(SemiMonthlySchedule(days=(1, 16)), NOV1, NOV16) == [NOV1, NOV16]
#
#
# @todo
# def test_semi_monthly_dates_cross_the_year_end() -> None:
#     dates = scheduled_dates(
#         SemiMonthlySchedule(days=(1, 16)), date(2026, 12, 10), date(2027, 1, 20)
#     )
#     assert dates == [date(2026, 12, 16), date(2027, 1, 1), date(2027, 1, 16)]
#
#
# @todo
# def test_semi_monthly_sibling_shares_the_1st_with_a_monthly_sibling() -> None:
#     students = load_models("tutorbird/students.json", Student)
#     example = [s for s in students if s.family_id == "fam-example"]
#     due = family_due_dates(example, SCHEDULES, NOV1, date(2026, 11, 30))
#     assert due == {NOV1: ("TB-S-0001", "TB-S-0004"), NOV16: ("TB-S-0001",)}
#
#
# # ---- billing months: two invoices per month for a semi-monthly student
#
#
# @pytest.mark.parametrize(
#     ("mode", "month"), [(BillingMonth.PREVIOUS, OCT), (BillingMonth.SAME, NOV)]
# )
# def test_semi_monthly_student_is_expected_twice_in_one_billing_month(
#     mode: BillingMonth, month: date
# ) -> None:
#     assert due_by_billing_month(DUE, mode) == {month: ("a", "a", "j")}
#
#
# # ---- step 1: per student, k-th due date takes the k-th invoice for that month
#
#
# def _match(
#     sent: Mapping[tuple[str, date], list[date]], due: Mapping[date, tuple[str, ...]] = ALEX_ONLY
# ) -> tuple[list[Row], dict[date, tuple[str, ...]]]:
#     findings, remaining = match_student_invoices(
#         "fam", due, sent, billing_month=BillingMonth.PREVIOUS
#     )
#     return _rows(findings), remaining
#
#
# @todo
# def test_two_october_invoices_resolve_both_due_dates() -> None:
#     rows, remaining = _match({("a", OCT): [NOV1, NOV16]})
#     assert rows == [
#         (STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),
#         (STUDENT, "a", NOV16, 1, 1, InvoiceStatus.SENT_ON_TIME),
#     ]
#     assert remaining == {}
#
#
# @todo
# def test_both_halves_sent_together_early_count_on_time() -> None:
#     rows, remaining = _match({("a", OCT): [NOV1, NOV1]})
#     assert [r[5] for r in rows] == [InvoiceStatus.SENT_ON_TIME, InvoiceStatus.SENT_ON_TIME]
#     assert remaining == {}
#
#
# @todo
# def test_one_october_invoice_resolves_only_the_first_due_date() -> None:
#     rows, remaining = _match({("a", OCT): [date(2026, 11, 3)]})
#     assert rows == [(STUDENT, "a", NOV1, 1, 1, InvoiceStatus.SENT_LATE)]
#     assert remaining == {NOV16: ("a",)}
#
#
# @todo
# def test_second_invoice_sent_after_the_16th_is_late() -> None:
#     rows, _ = _match({("a", OCT): [NOV1, date(2026, 11, 20)]})
#     assert rows[1] == (STUDENT, "a", NOV16, 1, 1, InvoiceStatus.SENT_LATE)
#
#
# @todo
# def test_monthly_sibling_is_unaffected() -> None:
#     rows, remaining = _match({("a", OCT): [NOV1, NOV16], ("j", OCT): [NOV1]}, DUE)
#     assert (STUDENT, "j", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME) in rows
#     assert remaining == {}
#
#
# # ---- email check: active students x months, counting a semi-monthly student twice
#
#
# def _email(invoices: int, unnamed: int = 0) -> InvoiceSentEvent:
#     match = ParsedMatch(
#         target_id="fam",
#         score=1.0,
#         confidence=Confidence.HIGH,
#         source_text="recipient",
#         rule_id="recipient_email",
#     )
#     return InvoiceSentEvent(
#         email_message_id="m-oct",
#         sent_on=NOV1,
#         invoice_attachments=invoices,
#         unnamed_invoice_count=unnamed,
#         billing_months=(OCT,),
#         match=match,
#     )
#
#
# def _check(
#     named: list[tuple[str, date]], due_by_month: Mapping[date, tuple[str, ...]]
# ) -> tuple[int, int, tuple[tuple[str, date], ...], bool] | None:
#     result = check_invoice_email("fam", _email(len(named)), named, due_by_month)
#     if result is None:
#         return None
#     return (result.expected, result.found, result.missing, result.complete)
#
#
# @todo
# def test_october_email_for_a_semi_monthly_student_expects_two() -> None:
#     named = [("a", OCT), ("a", OCT)]
#     assert _check(named, {OCT: ("a", "a")}) == (2, 2, (), True)
#
#
# @todo
# def test_october_email_with_one_of_two_halves_is_short() -> None:
#     assert _check([("a", OCT)], {OCT: ("a", "a")}) == (2, 1, (("a", OCT),), False)
#
#
# @todo
# def test_semi_monthly_and_monthly_siblings_expect_three_per_month() -> None:
#     named = [("a", OCT), ("a", OCT), ("j", OCT)]
#     assert _check(named, {OCT: ("a", "a", "j")}) == (3, 3, (), True)
#
#
# @todo
# def test_missing_second_half_is_named_even_when_the_sibling_is_there() -> None:
#     named = [("a", OCT), ("j", OCT)]
#     assert _check(named, {OCT: ("a", "a", "j")}) == (3, 2, (("a", OCT),), False)
#
#
# # ---- step 2: family fallback for unnamed invoices
#
#
# def _count(
#     evidence: list[InvoiceSentEvent],
#     today: date,
#     due: Mapping[date, tuple[str, ...]] = ALEX_ONLY,
# ) -> list[Row]:
#     findings = count_family_invoices(
#         "fam",
#         due,
#         DEC1,
#         evidence,
#         billing_month=BillingMonth.PREVIOUS,
#         early_days=2,
#         today=today,
#         reminder_delay_days=1,
#     )
#     return _rows(findings)
#
#
# @todo
# def test_unnamed_october_invoices_fill_both_halves_earliest_first() -> None:
#     """Two unnamed files saying "October", sent Nov 3: Nov 1 is late, Nov 16 early."""
#     email = _email(2, unnamed=2).model_copy(
#         update={"sent_on": date(2026, 11, 3), "unnamed_by_month": ((OCT, 2),)}
#     )
#     assert _count([email], today=date(2026, 11, 20)) == [
#         (FAMILY, "fam", NOV1, 1, 1, InvoiceStatus.SENT_LATE),
#         (FAMILY, "fam", NOV16, 1, 1, InvoiceStatus.SENT_ON_TIME),
#     ]
#
#
# @todo
# def test_unnamed_invoice_without_a_month_counts_by_send_window() -> None:
#     """Sent Nov 15 (early_days 2 -> inside Nov 16's window): Nov 1 has nothing."""
#     email = _email(1, unnamed=1).model_copy(
#         update={"sent_on": date(2026, 11, 15), "billing_months": ()}
#     )
#     assert _count([email], today=date(2026, 11, 20)) == [
#         (STUDENT, "a", NOV1, 1, 0, InvoiceStatus.OVERDUE),
#         (FAMILY, "fam", NOV16, 1, 1, InvoiceStatus.SENT_ON_TIME),
#     ]
#
#
# @todo
# def test_second_half_not_yet_due_before_the_16th() -> None:
#     email = _email(1, unnamed=1).model_copy(update={"unnamed_by_month": ((OCT, 1),)})
#     assert _count([email], today=date(2026, 11, 10)) == [
#         (FAMILY, "fam", NOV1, 1, 1, InvoiceStatus.SENT_ON_TIME),
#         (STUDENT, "a", NOV16, 1, 0, InvoiceStatus.DUE),
#     ]
