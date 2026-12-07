from __future__ import annotations

from pathlib import Path

import pytest

from invoice_tracking.domain.enums import PayPeriodKind
from invoice_tracking.settings import (
    ConfigError,
    LatenessRules,
    Settings,
    load_config,
    load_invoice_schedules,
    load_matching_rules,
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
    assert config.rules.staff_payments.pay_period is PayPeriodKind.MONTHLY
    assert config.matching.thresholds.accept > config.matching.thresholds.review
    assert len(config.staff_roster()) == 3
    assert config.invoice_schedules().students  # the example lists at least one student


def test_semi_monthly_pay_period_loads() -> None:
    rules = LatenessRules.model_validate({"staff_payments": {"pay_period": "semi-monthly"}})
    assert rules.staff_payments.pay_period is PayPeriodKind.SEMI_MONTHLY


def test_biweekly_pay_period_is_rejected() -> None:
    with pytest.raises(ValueError, match="pay_period"):
        LatenessRules.model_validate({"staff_payments": {"pay_period": "biweekly"}})


def test_unknown_rule_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="extra"):
        LatenessRules.model_validate({"invoices": {"reminder_delay_dayz": 1}})


def test_missing_personal_file_explains_fix(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"copy .*staff\.example\.yaml"):
        load_staff_roster(tmp_path / "staff.yaml")


def test_invalid_regex_fails_at_load(tmp_path: Path, config_dir: Path) -> None:
    bad = config_dir / "matching_rules.yaml"
    bad.write_text(bad.read_text().replace(r"\bpaid\s+", r"\bpaid(\s+"), encoding="utf-8")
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
