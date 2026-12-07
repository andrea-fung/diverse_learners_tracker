"""The single entry point for configuration.

Two kinds of configuration, both loaded and validated here:

1. **Environment / secrets** (``Settings``): read from environment variables
   prefixed ``INVOICE_TRACKING_`` and from ``.env`` (gitignored; see ``.env.example``).
2. **Business rules** (YAML under ``config/``):
   - ``rules.yaml``: lateness rules (``LatenessRules``)
   - ``matching_rules.yaml``: fuzzy-matching rules (``MatchingRules``)
   - ``invoice_schedules.yaml``: per-student invoice schedules (personal, gitignored)
   - ``staff.yaml``: staff roster (personal, gitignored)

No other module reads environment variables or config files directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from invoice_tracking.domain.enums import BillingMonth, PayPeriodKind, Source
from invoice_tracking.domain.models import SourceRef, Staff
from invoice_tracking.domain.schedules import InvoiceScheduleBook
from invoice_tracking.matching.rules import MatchingRules

__all__ = [
    "AppConfig",
    "ConfigError",
    "LatenessRules",
    "Settings",
    "get_settings",
    "load_config",
    "load_invoice_schedules",
    "load_matching_rules",
    "load_rules",
    "load_staff_roster",
]

STAFF_SOURCE_ID = "config/staff.yaml"


class ConfigError(RuntimeError):
    """A configuration file is missing or invalid. The message says how to fix it."""


# --------------------------------------------------------------------------- environment


class Settings(BaseSettings):
    """Environment-driven settings. Secrets are ``SecretStr`` so they never print."""

    model_config = SettingsConfigDict(
        env_prefix="INVOICE_TRACKING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True

    db_path: Path = Path("data/invoice_tracking.db")
    config_dir: Path = Path("config")

    # Reminders: dry-run is ON unless explicitly disabled (docs/adr/0007).
    dry_run: bool = True
    manager_email: str | None = None

    # TutorBird via Zapier Tables (docs/adr/0002).
    zapier_client_id: SecretStr | None = None
    zapier_client_secret: SecretStr | None = None
    zapier_table_invoices: str | None = None
    zapier_table_students: str | None = None
    zapier_bridge_dir: Path = Path("bridges/zapier_tables")

    # Gmail: one token for reading sent mail and sending reminders to yourself
    # (gmail.readonly + gmail.send.self, docs/adr/0010).
    gmail_client_secrets: Path = Path("secrets/gmail_client_secret.json")
    gmail_token: Path = Path("secrets/gmail_token.json")

    # macOS Calendar via EventKit (docs/adr/0009).
    calendar_names: list[str] = Field(default_factory=lambda: ["Personal"])


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, read once. Tests should build ``Settings`` explicitly."""
    return Settings()


# --------------------------------------------------------------------------- lateness rules


class _RulesModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class InvoiceRules(_RulesModel):
    """When a scheduled invoice counts as late."""

    reminder_delay_days: int = Field(default=1, ge=0)
    #: Emails up to this many days before a due date count for it. Must be shorter than
    #: the shortest schedule (config-check will warn once it inspects schedules).
    early_days: int = Field(default=2, ge=0)
    #: Which month an invoice due on a date bills for: ``previous`` (due Nov 1 -> the
    #: October invoice) or ``same``. Used to match named attachments (docs/adr/0014).
    billing_month: BillingMonth = BillingMonth.PREVIOUS
    re_remind_after_days: int | None = Field(default=None, ge=1)


class StaffPaymentRules(_RulesModel):
    """When a staff member's pay for a period counts as late."""

    pay_period: PayPeriodKind = PayPeriodKind.MONTHLY
    due_days_after_period_end: int = Field(default=7, ge=0)


class ReconciliationRules(_RulesModel):
    """Scope of a reconcile run."""

    lookback_days: int = Field(default=120, ge=1)


class LatenessRules(_RulesModel):
    """Root of ``config/rules.yaml``."""

    #: Currency of every amount (TutorBird sources carry none), e.g. ``CAD``.
    currency: str = Field(default="CAD", pattern=r"^[A-Z]{3}$")
    invoices: InvoiceRules = InvoiceRules()
    staff_payments: StaffPaymentRules = StaffPaymentRules()
    reconciliation: ReconciliationRules = ReconciliationRules()


# --------------------------------------------------------------------------- loaders


def _read_yaml(path: Path, *, hint: str = "") -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}{(' (' + hint + ')') if hint else ''}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def _personal_file_hint(path: Path) -> str:
    example = path.with_name(path.stem + ".example" + path.suffix)
    return f"copy {example} to {path} and fill in real values"


def load_rules(path: Path) -> LatenessRules:
    """Load and validate ``rules.yaml``."""
    try:
        return LatenessRules.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise ConfigError(f"invalid lateness rules in {path}:\n{exc}") from exc


def load_matching_rules(path: Path) -> MatchingRules:
    """Load and validate ``matching_rules.yaml``."""
    try:
        return MatchingRules.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise ConfigError(f"invalid matching rules in {path}:\n{exc}") from exc


def load_invoice_schedules(path: Path) -> InvoiceScheduleBook:
    """Load and validate the per-student invoice schedules."""
    data = _read_yaml(path, hint=_personal_file_hint(path))
    try:
        return InvoiceScheduleBook.from_config(data)
    except (ValidationError, ValueError, KeyError) as exc:
        raise ConfigError(f"invalid invoice schedules in {path}:\n{exc}") from exc


def load_staff_roster(path: Path) -> tuple[Staff, ...]:
    """Load and validate the staff roster. Staff IDs must be unique."""
    data = _read_yaml(path, hint=_personal_file_hint(path))
    try:
        roster = tuple(Staff.model_validate(entry) for entry in data.get("staff") or [])
    except ValidationError as exc:
        raise ConfigError(f"invalid staff roster in {path}:\n{exc}") from exc
    ids = [s.staff_id for s in roster]
    if len(ids) != len(set(ids)):
        raise ConfigError(f"duplicate staff_id in {path}")
    return roster


def staff_source_ref(staff_id: str) -> SourceRef:
    """Natural key for a staff member defined in config."""
    return SourceRef(source=Source.CONFIG, source_id=f"{STAFF_SOURCE_ID}#{staff_id}")


# --------------------------------------------------------------------------- aggregate


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Everything a command needs: environment settings plus validated rule files."""

    settings: Settings
    rules: LatenessRules
    matching: MatchingRules

    @property
    def invoice_schedules_path(self) -> Path:
        return self.settings.config_dir / "invoice_schedules.yaml"

    @property
    def staff_roster_path(self) -> Path:
        return self.settings.config_dir / "staff.yaml"

    def invoice_schedules(self) -> InvoiceScheduleBook:
        """Load personal invoice schedules (needed by reconcile, not by sync)."""
        return load_invoice_schedules(self.invoice_schedules_path)

    def staff_roster(self) -> tuple[Staff, ...]:
        """Load the personal staff roster (needed by calendar parsing and reconcile)."""
        return load_staff_roster(self.staff_roster_path)


def load_config(settings: Settings | None = None) -> AppConfig:
    """Load settings and the shared (non-personal) rule files. Raises ``ConfigError``."""
    settings = settings or get_settings()
    return AppConfig(
        settings=settings,
        rules=load_rules(settings.config_dir / "rules.yaml"),
        matching=load_matching_rules(settings.config_dir / "matching_rules.yaml"),
    )
