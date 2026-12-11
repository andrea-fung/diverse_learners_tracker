from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from invoice_tracking.settings import (
    REPO_ROOT,
    ConfigError,
    LatenessRules,
    Settings,
    load_config,
    load_invoice_schedules,
    load_matching_rules,
    load_owner_names,
    load_staff_roster,
)


def test_defaults_are_safe() -> None:
    settings = Settings(_env_file=None)
    assert settings.dry_run is True
    assert settings.zapier_client_secret is None


def test_env_vars_override_with_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_DRY_RUN", "false")
    monkeypatch.setenv("INVOICE_TRACKING_CALENDAR_NAMES", '["Work", "Personal"]')
    settings = Settings(_env_file=None)
    assert settings.dry_run is False
    assert settings.calendar_names == ["Work", "Personal"]


def test_secrets_never_appear_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_ZAPIER_CLIENT_SECRET", "super-secret-value")
    settings = Settings(_env_file=None)
    assert "super-secret-value" not in repr(settings)
    assert settings.zapier_client_secret is not None
    assert settings.zapier_client_secret.get_secret_value() == "super-secret-value"


def test_repo_config_files_load(settings: Settings) -> None:
    config = load_config(settings)
    assert config.rules.invoices.reminder_delay_days == 7
    assert config.rules.staff_payments.amount_tolerance == 1
    assert config.matching.thresholds.accept > config.matching.thresholds.review
    assert len(config.staff_roster()) == 3
    assert config.invoice_schedules().students  # the example lists at least one student


def test_pay_periods_are_gone() -> None:
    """Staff pay is a running balance (10 Dec 2026): an old rules file must be updated."""
    with pytest.raises(ValueError, match="pay_period"):
        LatenessRules.model_validate({"staff_payments": {"pay_period": "semi-monthly"}})


def test_unknown_rule_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="extra"):
        LatenessRules.model_validate({"invoices": {"reminder_delay_dayz": 1}})


def test_missing_personal_file_explains_fix(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"copy .*staff\.example\.yaml"):
        load_staff_roster(tmp_path / "staff.yaml")


def test_invalid_regex_fails_at_load(tmp_path: Path, config_dir: Path) -> None:
    bad = config_dir / "matching_rules.yaml"
    bad.write_text(bad.read_text().replace(r"\binvoices?\b", r"\binvoices?(\b"), encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid regex"):
        load_matching_rules(bad)


def test_duplicate_student_schedule_rejected(tmp_path: Path) -> None:
    path = tmp_path / "invoice_schedules.yaml"
    path.write_text(
        "defaults: {cadence: monthly, day: 1}\n"
        "students:\n"
        "  - {student_id: A, cadence: monthly, day: 2}\n"
        "  - {student_id: A, cadence: monthly, day: 3}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="duplicate"):
        load_invoice_schedules(path)


def test_early_days_defaults_to_two_and_rejects_negative() -> None:
    assert LatenessRules().invoices.early_days == 2
    with pytest.raises(ValueError, match="early_days"):
        LatenessRules.model_validate({"invoices": {"early_days": -1}})


def test_currency_defaults_to_cad_and_must_be_a_three_letter_code() -> None:
    assert LatenessRules().currency == "CAD"
    with pytest.raises(ValueError, match="currency"):
        LatenessRules.model_validate({"currency": "cad"})


def test_staff_wage_is_optional(tmp_path: Path) -> None:
    """``hourly_wage`` is optional (docs/PAYMENTS.md section 5.3)."""
    path = tmp_path / "staff.yaml"
    path.write_text(
        "staff:\n"
        "  - staff_id: s1\n    name: Casey Tutor\n    hourly_wage: 25.50\n"
        "  - staff_id: s2\n    name: Morgan Teacher\n"
    )
    casey, morgan = load_staff_roster(path)
    assert casey.hourly_wage == Decimal("25.50")
    assert morgan.hourly_wage is None
    assert load_owner_names(path) == ()


def test_staff_students_are_no_longer_accepted(tmp_path: Path) -> None:
    """The calendar names the teacher now (9 Dec 2026), so ``students`` was removed."""
    path = tmp_path / "staff.yaml"
    path.write_text("staff:\n  - staff_id: s1\n    name: Casey Tutor\n    students: [A B]\n")
    with pytest.raises(ConfigError, match="students"):
        load_staff_roster(path)


@pytest.mark.parametrize("value", ["Pat Owner", "[1]", '[""]'])
def test_owner_names_must_be_a_list_of_names(tmp_path: Path, value: str) -> None:
    path = tmp_path / "staff.yaml"
    path.write_text(f"owner_names: {value}\nstaff: []\n")
    with pytest.raises(ConfigError, match="owner_names"):
        load_owner_names(path)


@pytest.mark.parametrize("wage", ["-1", "12.345"])
def test_staff_wage_must_be_dollars_and_cents(tmp_path: Path, wage: str) -> None:
    path = tmp_path / "staff.yaml"
    path.write_text(f"staff:\n  - staff_id: s1\n    name: Casey Tutor\n    hourly_wage: {wage}\n")
    with pytest.raises(ConfigError, match="hourly_wage"):
        load_staff_roster(path)


def test_example_staff_file_loads() -> None:
    roster = load_staff_roster(REPO_ROOT / "config" / "staff.example.yaml")
    assert roster[0].hourly_wage == Decimal("25.00")
    assert load_owner_names(REPO_ROOT / "config" / "staff.example.yaml") == ("Pat Owner",)


def test_load_developer_email(tmp_path: Path) -> None:
    from invoice_tracking.settings import ConfigError, load_developer_email

    path = tmp_path / "notes.yaml"
    assert load_developer_email(path) is None  # no file: not set
    path.write_text('developer_email: ""\n')
    assert load_developer_email(path) is None  # blank: not set
    path.write_text('developer_email: " Dev@Example.test "\n')
    assert load_developer_email(path, "manager@example.test") == "dev@example.test"
    path.write_text('developer_email: "dev@example.test, other@example.test"\n')
    with pytest.raises(ConfigError, match="one email address"):
        load_developer_email(path)
    path.write_text('developer_email: "Manager@example.test"\n')
    with pytest.raises(ConfigError, match="business account"):
        load_developer_email(path, "manager@example.test")


def test_the_notes_example_leaves_notes_off() -> None:
    """It's copied into a new home as notes.yaml: no fictional address may be "set"."""
    from invoice_tracking.settings import load_developer_email

    assert load_developer_email(REPO_ROOT / "config" / "notes.example.yaml") is None


def test_cash_families_with_notes_keep_the_first_of_a_repeat(tmp_path: Path) -> None:
    from invoice_tracking.settings import load_cash_families_with_notes

    path = tmp_path / "payment_method.yaml"
    path.write_text(
        "cash_or_cheque:\n"
        '  - family_id: " fml_A "\n    note: " Kamani "\n'
        '  - family_id: "fml_B"\n'
        '  - family_id: "fml_A"\n    note: "again"\n'
    )
    assert load_cash_families_with_notes(path) == (("fml_A", "Kamani"), ("fml_B", ""))
