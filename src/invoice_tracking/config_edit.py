"""Saving config files edited in the dashboard's Operations tab (docs/OPERATIONS_TAB.md
section 6): ``staff.yaml`` and ``payment_method.yaml``.

Each save:

1. builds the new file: the example file's header comment, then the data (comments of
   the manager's own aren't kept; the header explains every field);
2. checks it with the same loader every command uses (and, for staff, the rules in
   ``staff_problems``) before anything is written;
3. refuses if the file changed since it was read (``StaleFileError``): edited by hand
   or in another window;
4. copies the current file to ``config/backup/<name>.<YYYYMMDD-HHMMSS>`` (as
   ``update-rules`` does);
5. writes a temporary file and renames it over the old one, owner-only (0600), so a
   crash never leaves half a file.

The dashboard holds no file logic: it calls the ``read_*`` and ``save_*`` functions.
Nothing here logs names, wages or family IDs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from invoice_tracking.domain.models import Staff
from invoice_tracking.home import RULES_BACKUP_DIR
from invoice_tracking.logging_config import get_logger
from invoice_tracking.settings import (
    ConfigError,
    load_cash_families_with_notes,
    load_owner_names,
    load_staff_roster,
)

log = get_logger(__name__)

__all__ = [
    "CashFamiliesFile",
    "StaffFile",
    "StaleFileError",
    "next_staff_id",
    "read_cash_families_file",
    "read_staff_file",
    "save_cash_families_file",
    "save_staff_file",
    "staff_problems",
]

#: A new staff member's ID: ``staff-NNN``.
_STAFF_ID = re.compile(r"staff-(\d+)")

#: Used when the example file isn't there to copy the header from.
_FALLBACK_HEADERS = {
    "staff.yaml": "# Staff roster (docs/PAYMENTS.md section 5.3). Edited in the dashboard's\n"
    "# Operations tab; see config/staff.example.yaml for what each field means.\n",
    "payment_method.yaml": "# Families who pay by cash or cheque (docs/PAYMENTS.md section 7).\n"
    "# Edited in the dashboard's Operations tab; see config/payment_method.example.yaml.\n",
}


class StaleFileError(ConfigError):
    """The file changed after the dashboard read it (a hand edit, another window).
    Nothing was written."""


@dataclass(frozen=True, slots=True)
class StaffFile:
    """``staff.yaml`` as read: the owner's name(s), the roster, and the file's
    modification time (what ``save_staff_file`` checks against)."""

    owner_names: tuple[str, ...]
    staff: tuple[Staff, ...]
    mtime_ns: int | None


@dataclass(frozen=True, slots=True)
class CashFamiliesFile:
    """``payment_method.yaml`` as read: ``(family_id, note)`` per family, in file
    order, and the file's modification time. A missing file is an empty list."""

    families: tuple[tuple[str, str], ...]
    mtime_ns: int | None


# --------------------------------------------------------------------------- staff


def read_staff_file(path: Path) -> StaffFile:
    """Read ``staff.yaml``. Raises ``ConfigError`` if it's missing or invalid."""
    mtime = _mtime(path)
    return StaffFile(
        owner_names=load_owner_names(path), staff=load_staff_roster(path), mtime_ns=mtime
    )


def staff_problems(owner_names: Sequence[str], staff: Sequence[Staff]) -> list[str]:
    """What stops this roster being saved (docs/OPERATIONS_TAB.md section 3.4), in
    words for the manager; empty if it can be saved.

    - every staff member has a name (not just spaces);
    - no two staff members share a name, alias or payee name (ignoring case and
      spaces), or one calendar title could name two people;
    - no staff name or alias is an owner name.
    Wage rules are the ``Staff`` model's own (0 or more, at most 2 decimals).
    """
    problems: list[str] = []
    owners = {_key(n) for n in owner_names if n.strip()}
    if len(owners) != len([n for n in owner_names if n.strip()]):
        problems.append("The owner's names repeat one another.")
    seen: dict[str, str] = {}  # name key -> staff_id using it
    for member in staff:
        if not member.name.strip():
            problems.append("Every staff member needs a name.")
            continue
        texts = {_key(t): t for t in (member.name, *member.aliases, *member.payee_names)}
        for key, text in texts.items():
            if not key:
                continue
            other = seen.get(key)
            if other is not None and other != member.staff_id:
                problems.append(f'"{text.strip()}" is used for two staff members.')
            seen[key] = member.staff_id
        for text in (member.name, *member.aliases):
            if _key(text) in owners:
                problems.append(f"\"{text.strip()}\" is the owner's name; staff can't use it.")
    return list(dict.fromkeys(problems))


def next_staff_id(staff: Sequence[Staff]) -> str:
    """The next free ``staff-NNN`` (one more than the highest in use)."""
    numbers = [int(m.group(1)) for s in staff if (m := _STAFF_ID.fullmatch(s.staff_id))]
    taken = {s.staff_id for s in staff}
    n = max(numbers, default=0) + 1
    while f"staff-{n:03d}" in taken:
        n += 1
    return f"staff-{n:03d}"


def save_staff_file(
    path: Path,
    owner_names: Sequence[str],
    staff: Sequence[Staff],
    *,
    read_mtime_ns: int | None,
    defaults_dir: Path | None = None,
    now: datetime | None = None,
) -> Path | None:
    """Save the roster (section 6). Returns the backup made (None if there was no file
    before). Raises ``ConfigError`` (nothing written) if ``staff_problems`` or the
    loader rejects it, ``StaleFileError`` if the file changed since it was read."""
    if problems := staff_problems(owner_names, staff):
        raise ConfigError(" ".join(problems))
    text = _header(path.name, defaults_dir) + _staff_yaml(owner_names, staff)

    def check(candidate: Path) -> None:
        load_owner_names(candidate)
        load_staff_roster(candidate)

    backup = _write_checked(path, text, check, read_mtime_ns=read_mtime_ns, now=now)
    log.info("config.saved", file=path.name, entries=len(staff))
    return backup


def _staff_yaml(owner_names: Sequence[str], staff: Sequence[Staff]) -> str:
    lines = [f"owner_names: {_list(n.strip() for n in owner_names if n.strip())}", ""]
    if not staff:
        return "\n".join([*lines, "staff: []", ""])
    lines.append("staff:")
    for member in staff:
        lines.append(f"  - staff_id: {_str(member.staff_id)}")
        lines.append(f"    name: {_str(member.name.strip())}")
        if member.aliases:
            lines.append(f"    aliases: {_list(member.aliases)}")
        if member.hourly_wage is not None:
            lines.append(f"    hourly_wage: {member.hourly_wage:.2f}")
        if member.payee_names:
            lines.append(f"    payee_names: {_list(member.payee_names)}")
        if member.has_left:
            lines.append("    has_left: true")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- cash families


def read_cash_families_file(path: Path) -> CashFamiliesFile:
    """Read ``payment_method.yaml`` (missing = no families). Raises ``ConfigError`` if
    it's invalid."""
    mtime = _mtime(path)
    return CashFamiliesFile(families=load_cash_families_with_notes(path), mtime_ns=mtime)


def save_cash_families_file(
    path: Path,
    families: Sequence[tuple[str, str]],
    *,
    read_mtime_ns: int | None,
    defaults_dir: Path | None = None,
    now: datetime | None = None,
) -> Path | None:
    """Save the cash/cheque families (section 6): ``(family_id, note)`` each. Returns
    the backup made. Raises ``ConfigError`` (nothing written) if a family ID is blank
    or repeated, ``StaleFileError`` if the file changed since it was read."""
    ids = [family_id.strip() for family_id, _ in families]
    if any(not i for i in ids):
        raise ConfigError("Every family needs a family ID.")
    if len(set(ids)) != len(ids):
        raise ConfigError("A family is listed twice.")
    text = _header(path.name, defaults_dir) + _cash_yaml(families)
    backup = _write_checked(
        path, text, load_cash_families_with_notes, read_mtime_ns=read_mtime_ns, now=now
    )
    log.info("config.saved", file=path.name, entries=len(families))
    return backup


def _cash_yaml(families: Sequence[tuple[str, str]]) -> str:
    if not families:
        return "cash_or_cheque: []\n"
    lines = ["cash_or_cheque:"]
    for family_id, note in families:
        lines.append(f"  - family_id: {_str(family_id.strip())}")
        if note.strip():
            lines.append(f"    note: {_str(note.strip())}")
    return "\n".join([*lines, ""])


# --------------------------------------------------------------------------- shared


def _key(text: str) -> str:
    return " ".join(text.lower().split())


def _str(value: str) -> str:
    """A YAML string: JSON's quoting is valid YAML and escapes everything needed."""
    return json.dumps(value, ensure_ascii=False)


def _list(values: Iterable[str]) -> str:
    return "[" + ", ".join(_str(v) for v in values) + "]"


def _mtime(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def _header(name: str, defaults_dir: Path | None) -> str:
    """The example file's leading comment block, minus the lines only an example
    needs ("FICTIONAL EXAMPLE", "Copy to ..."), then a blank line."""
    if defaults_dir is None:
        from invoice_tracking.desktop.resources import defaults_dir as bundled

        defaults_dir = bundled()
    example = defaults_dir / name.replace(".yaml", ".example.yaml")
    try:
        source = example.read_text(encoding="utf-8").splitlines()
    except OSError:
        return _FALLBACK_HEADERS.get(name, "") + "\n"
    header: list[str] = []
    for line in source:
        if not line.startswith("#"):
            break
        if "FICTIONAL EXAMPLE" in line:
            line = line.replace(" FICTIONAL EXAMPLE.", "").replace("FICTIONAL EXAMPLE.", "")
        if line.startswith("# Copy to "):
            continue
        header.append(line.rstrip())
    return "\n".join(header).rstrip() + "\n\n"


def _write_checked(
    path: Path,
    text: str,
    check: Callable[[Path], object],
    *,
    read_mtime_ns: int | None,
    now: datetime | None,
) -> Path | None:
    """Steps 3 to 6 of section 6: check, refuse if stale, back up, write atomically."""
    tmp = path.with_name(f".{path.name}.tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        check(tmp)
        if _mtime(path) != read_mtime_ns:
            raise StaleFileError(
                f"{path.name} was changed outside the dashboard. Reload to see the changes."
            )
        backup = None
        if path.exists():
            stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
            backup = path.parent / RULES_BACKUP_DIR / f"{path.name}.{stamp}"
            n = 1
            while backup.exists():  # two saves in one second: keep both copies
                n += 1
                backup = path.parent / RULES_BACKUP_DIR / f"{path.name}.{stamp}-{n}"
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, backup)
            os.chmod(backup, 0o600)
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return backup
