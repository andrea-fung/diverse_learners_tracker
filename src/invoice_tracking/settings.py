"""The single entry point for configuration.

Two kinds of configuration, both loaded and validated here:

1. **Environment / secrets** (``Settings``): read from environment variables
   prefixed ``INVOICE_TRACKING_`` and from ``<home>/.env`` (see ``.env.example``).

All data lives in one **home** folder (``home_dir()``, docs/DESKTOP_APP.md section 4):
``~/Library/Application Support/Diverse-learners/Invoice Tracker`` unless
``INVOICE_TRACKING_HOME`` says otherwise. Relative paths in ``Settings`` (database,
config folder, Gmail files) resolve against it, so every program (CLI, launchd job,
desktop app) finds the same files whatever folder it starts in. An absolute path, or an
environment variable holding one, is used as written.
2. **Business rules** (YAML under ``config/``):
   - ``rules.yaml``: lateness rules (``LatenessRules``)
   - ``matching_rules.yaml``: fuzzy-matching rules (``MatchingRules``)
   - ``invoice_schedules.yaml``: per-student invoice schedules (personal, gitignored)
   - ``staff.yaml``: staff roster (personal, gitignored)

No other module reads environment variables or config files directly.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator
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
    "default_config_dir",
    "get_settings",
    "home_dir",
    "load_config",
    "load_invoice_schedules",
    "load_matching_rules",
    "load_rules",
    "load_staff_roster",
    "logs_dir",
    "seed_home",
    "unmigrated_files",
    "unmigrated_message",
]

STAFF_SOURCE_ID = "config/staff.yaml"


class ConfigError(RuntimeError):
    """A configuration file is missing or invalid. The message says how to fix it."""


# --------------------------------------------------------------------------- home

#: Where the data lives unless ``INVOICE_TRACKING_HOME`` is set (decided Dec 2026).
_ORG_FOLDER = "Diverse-learners"
_APP_FOLDER = "Invoice Tracker"
#: The repository root (``src/invoice_tracking/settings.py`` -> repo). Code, not data.
REPO_ROOT = Path(__file__).resolve().parents[2]


def default_home_dir() -> Path:
    """The data home when ``INVOICE_TRACKING_HOME`` isn't set."""
    return Path.home() / "Library" / "Application Support" / _ORG_FOLDER / _APP_FOLDER


def home_dir() -> Path:
    """The one folder holding the database, config, ``.env`` and secrets."""
    override = os.environ.get("INVOICE_TRACKING_HOME")
    if override:
        return Path(override).expanduser()
    return default_home_dir()


def logs_dir() -> Path:
    """Where the desktop app and the launchd job write their logs."""
    return Path.home() / "Library" / "Logs" / _ORG_FOLDER / _APP_FOLDER


def _in(base: Path, path: Path) -> Path:
    path = path.expanduser()
    return path if path.is_absolute() else base / path


# --------------------------------------------------------------------------- environment


class Settings(BaseSettings):
    """Environment-driven settings. Secrets are ``SecretStr`` so they never print.

    ``get_settings()`` reads ``.env`` from the home only; tests pass ``_env_file=None``.
    """

    model_config = SettingsConfigDict(
        env_prefix="INVOICE_TRACKING_",
        env_file=None,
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

    @model_validator(mode="after")
    def _resolve_paths(self) -> Self:
        """Data paths resolve against the home; the Zapier bridge (code) against the
        repository. Absolute paths are kept as written."""
        home = home_dir()
        self.db_path = _in(home, self.db_path)
        self.config_dir = _in(home, self.config_dir)
        self.gmail_client_secrets = _in(home, self.gmail_client_secrets)
        self.gmail_token = _in(home, self.gmail_token)
        self.zapier_bridge_dir = _in(REPO_ROOT, self.zapier_bridge_dir)
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, read once (``.env`` from the home only). Tests should
    build ``Settings`` explicitly."""
    return Settings(_env_file=home_dir() / ".env")


#: Folders created in a new home.
HOME_FOLDERS = ("data", "config", "secrets", "run")
#: Default config copied into a new home: ``(file in the defaults folder, name in the home)``.
#: The personal files start from their fictional examples.
DEFAULT_CONFIG_FILES = (
    ("rules.yaml", "rules.yaml"),
    ("matching_rules.yaml", "matching_rules.yaml"),
    ("invoice_schedules.example.yaml", "invoice_schedules.yaml"),
    ("staff.example.yaml", "staff.yaml"),
)


def default_config_dir() -> Path:
    """The default config files ``seed_home`` copies: the repository's ``config/``
    (the desktop app passes its bundled copy instead)."""
    return REPO_ROOT / "config"


def seed_home(home: Path, defaults_dir: Path) -> list[Path]:
    """Prepare ``home`` for a first launch: create its folders and copy the default
    config files from ``defaults_dir`` (the repo's ``config/`` in development, a bundled
    copy in the desktop app). A file that already exists is **never** overwritten.
    Returns the files it created."""
    for folder in HOME_FOLDERS:
        (home / folder).mkdir(parents=True, exist_ok=True)
    created = []
    for source, name in DEFAULT_CONFIG_FILES:
        target = home / "config" / name
        if not target.exists():
            shutil.copyfile(defaults_dir / source, target)
            created.append(target)
    return created


#: Where the data lived before the home (relative to the folder a command starts in).
_OLD_LAYOUT = (Path("data") / "invoice_tracking.db", Path(".env"))


def unmigrated_files(start_dir: Path, settings: Settings) -> list[Path]:
    """Files from the old project-folder layout that haven't moved to the home yet:
    the old database or ``.env`` exists in ``start_dir`` while the home has no
    database. Commands stop on these instead of silently starting a second, empty
    database (docs/DESKTOP_APP.md section 4)."""
    if settings.db_path.exists():
        return []
    return [start_dir / p for p in _OLD_LAYOUT if (start_dir / p).exists()]


def unmigrated_message(files: list[Path]) -> str:
    """What to tell the user when ``unmigrated_files`` finds something."""
    found = ", ".join(str(f) for f in files)
    return (
        f"Your data is still in the project folder ({found}), but the tracker now keeps "
        f"it in {home_dir()}. Move it with `invoice-tracking home migrate` (it copies; "
        "the originals stay). Until then, set INVOICE_TRACKING_HOME to the project "
        "folder to keep using the old files."
    )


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
