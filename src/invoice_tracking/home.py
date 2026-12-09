"""Moving the data into the home, and describing it (docs/DESKTOP_APP.md section 4).

``migrate_home`` copies the old project-folder layout (``data/invoice_tracking.db``,
``config/``, ``secrets/``, ``.env``) into the home. It only ever **copies**: the
originals stay where they are. It refuses when the home already has a database, so
there is never a second one.

``describe_home`` lists where every file is expected and whether it exists. It never
reads a value from ``.env`` or a secret file.

``update_rules`` brings the home's ``rules.yaml`` and ``matching_rules.yaml`` up to the
project's current defaults after a code update, keeping a backup of each one it replaces.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from invoice_tracking.settings import (
    DEFAULT_CONFIG_FILES,
    Settings,
    home_dir,
    logs_dir,
)

#: The old layout, relative to the project folder.
OLD_DB = Path("data") / "invoice_tracking.db"
OLD_CONFIG = Path("config")
OLD_SECRETS = Path("secrets")
OLD_ENV = Path(".env")
#: Files in the old folders that are documentation, not data.
_NOT_DATA = frozenset({"README.md", ".DS_Store", ".gitkeep"})


class MigrationError(RuntimeError):
    """The data can't be moved; nothing harmful was written. The message says why."""


@dataclass
class MigrationReport:
    """What ``migrate_home`` did, file by file (paths only)."""

    copied: list[Path] = field(default_factory=list)
    #: Already in the home with different contents: left alone.
    kept: list[Path] = field(default_factory=list)
    #: Expected in the old layout but not there.
    missing: list[Path] = field(default_factory=list)


def _files(folder: Path) -> Iterator[Path]:
    if folder.is_dir():
        yield from sorted(p for p in folder.iterdir() if p.is_file() and p.name not in _NOT_DATA)


def _is_seeded_default(target: Path, defaults_dir: Path) -> bool:
    """True when ``target`` is an untouched copy of a default config file (made by
    ``seed_home``), so the real file from the project folder may replace it."""
    for source, name in DEFAULT_CONFIG_FILES:
        if target.name == name:
            default = defaults_dir / source
            return default.is_file() and default.read_bytes() == target.read_bytes()
    return False


def _copy_file(
    source: Path, target: Path, report: MigrationReport, *, defaults_dir: Path, private: bool
) -> None:
    if target.exists():
        same = target.read_bytes() == source.read_bytes()
        if not same and not _is_seeded_default(target, defaults_dir):
            report.kept.append(target)
            return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    if private:
        os.chmod(target, 0o600)
    report.copied.append(target)


def copy_database(source: Path, target: Path) -> None:
    """Copy a SQLite database with SQLite's own backup (safe while it's open), then
    check the copy. A copy that fails the check is deleted."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)
        (result,) = dst.execute("PRAGMA integrity_check").fetchone()
    if result != "ok":
        target.unlink(missing_ok=True)
        raise MigrationError(f"the copied database failed its integrity check ({result})")


def migrate_home(
    source: Path, settings: Settings, *, defaults_dir: Path, home: Path | None = None
) -> MigrationReport:
    """Copy the old layout under ``source`` into the home. Raises ``MigrationError``
    (before copying anything) if the home already has a database, or ``source`` has
    none of the old files."""
    home = home or home_dir()
    db_target = settings.db_path
    if db_target.exists():
        raise MigrationError(
            f"the home already has a database ({db_target}); nothing was copied, so "
            "there is never a second one"
        )
    old = [source / p for p in (OLD_DB, OLD_CONFIG, OLD_SECRETS, OLD_ENV)]
    if not any(p.exists() for p in old):
        raise MigrationError(f"no tracker data found in {source}")

    report = MigrationReport()
    if (source / OLD_DB).is_file():
        copy_database(source / OLD_DB, db_target)
        report.copied.append(db_target)
    else:
        report.missing.append(source / OLD_DB)

    for folder, target_dir, private in (
        (OLD_CONFIG, settings.config_dir, False),
        (OLD_SECRETS, home / "secrets", True),
    ):
        if not (source / folder).is_dir():
            report.missing.append(source / folder)
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        if private:
            os.chmod(target_dir, 0o700)
        for file in _files(source / folder):
            _copy_file(
                file, target_dir / file.name, report, defaults_dir=defaults_dir, private=private
            )

    if (source / OLD_ENV).is_file():
        home.mkdir(parents=True, exist_ok=True)
        _copy_file(source / OLD_ENV, home / ".env", report, defaults_dir=defaults_dir, private=True)
    else:
        report.missing.append(source / OLD_ENV)
    return report


@dataclass(frozen=True, slots=True)
class HomeEntry:
    """One expected location and whether something is there."""

    label: str
    path: Path
    exists: bool


def describe_home(settings: Settings) -> list[HomeEntry]:
    """Every location the tracker uses, for ``invoice-tracking home show``. Paths and
    whether they exist only: no file is read."""
    home = home_dir()
    config = settings.config_dir
    entries = [
        ("Home", home),
        ("Settings file (.env)", home / ".env"),
        ("Database", settings.db_path),
        ("Config folder", config),
        *((f"  {name}", config / name) for _, name in DEFAULT_CONFIG_FILES),
        ("Gmail app file", settings.gmail_client_secrets),
        ("Gmail login", settings.gmail_token),
        ("Logs", logs_dir()),
        ("Zapier bridge (code)", settings.zapier_bridge_dir),
    ]
    return [HomeEntry(label, path, path.exists()) for label, path in entries]


# --------------------------------------------------------------------------- rules

#: The default config files that belong to the code, so an update may replace them in
#: the home. The personal files (``staff.yaml``, ``invoice_schedules.yaml``) never are.
RULE_FILES = ("rules.yaml", "matching_rules.yaml")
#: Where ``update_rules`` keeps the copies it replaced, inside the config folder.
RULES_BACKUP_DIR = "backup"


@dataclass
class RulesUpdate:
    """What ``update_rules`` did (or, with ``check``, would do), file by file."""

    #: Replaced with the project's current default (or would be, with ``check``).
    updated: list[Path] = field(default_factory=list)
    #: The previous copy of each replaced file, under ``config/backup/``.
    backups: list[Path] = field(default_factory=list)
    #: Missing from the home: copied in (or would be).
    added: list[Path] = field(default_factory=list)
    #: Already the same as the default.
    unchanged: list[Path] = field(default_factory=list)


def update_rules(
    config_dir: Path, defaults_dir: Path, *, check: bool = False, now: datetime | None = None
) -> RulesUpdate:
    """Bring the home's rule files (``RULE_FILES``) up to the project's current defaults.

    ``seed_home`` never overwrites, so changed defaults don't reach an existing home on
    their own (docs/DESKTOP_APP.md section 4). This does it on purpose: each file that
    differs is first copied to ``config/backup/<name>.<time>`` (so a hand edit is never
    lost), then replaced. With ``check``, nothing is written; the result says what would
    change. The personal config files, ``.env`` and the database are never touched."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    result = RulesUpdate()
    for name in RULE_FILES:
        default = defaults_dir / name
        target = config_dir / name
        if not target.exists():
            if not check:
                config_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(default, target)
            result.added.append(target)
            continue
        if target.read_bytes() == default.read_bytes():
            result.unchanged.append(target)
            continue
        if not check:
            backup = config_dir / RULES_BACKUP_DIR / f"{name}.{stamp}"
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, backup)
            shutil.copyfile(default, target)
            result.backups.append(backup)
        result.updated.append(target)
    return result
