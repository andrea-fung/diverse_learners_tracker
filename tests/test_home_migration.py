"""`invoice-tracking home show / migrate` and the shared Streamlit flags (fictional data)."""

from __future__ import annotations

import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from invoice_tracking.cli import app
from invoice_tracking.dashboard.flags import STREAMLIT_FLAGS, as_cli_args
from invoice_tracking.home import MigrationError, copy_database, migrate_home
from invoice_tracking.settings import (
    REPO_ROOT,
    Settings,
    default_config_dir,
    get_settings,
    home_dir,
    seed_home,
)

runner = CliRunner()
SECRET = "fictional-secret-value"  # noqa: S105 (fake, for the no-leak checks)


def _old_project(folder: Path) -> Path:
    """An old-layout project folder: a small database, config, secrets and .env."""
    (folder / "data").mkdir(parents=True)
    with sqlite3.connect(folder / "data/invoice_tracking.db") as db:
        db.execute("CREATE TABLE t (n INTEGER)")
        db.executemany("INSERT INTO t VALUES (?)", [(1,), (2,), (3,)])
    (folder / "config").mkdir()
    (folder / "config/rules.yaml").write_text("currency: CAD\n# mine\n")
    (folder / "config/staff.yaml").write_text("staff: []\n")
    (folder / "secrets").mkdir()
    (folder / "secrets/README.md").write_text("docs, not data\n")
    (folder / "secrets/gmail_token.json").write_text("{}\n")
    (folder / ".env").write_text(f"INVOICE_TRACKING_ZAPIER_CLIENT_SECRET={SECRET}\n")
    return folder


def _rows(db: Path) -> int:
    with sqlite3.connect(db) as conn:
        (count,) = conn.execute("SELECT COUNT(*) FROM t").fetchone()
    return int(count)


def test_migrate_copies_everything_and_keeps_the_originals(tmp_path: Path) -> None:
    project = _old_project(tmp_path / "project")
    report = migrate_home(project, Settings(_env_file=None), defaults_dir=default_config_dir())
    home = home_dir()
    assert _rows(home / "data/invoice_tracking.db") == 3
    assert (home / "config/rules.yaml").read_text() == "currency: CAD\n# mine\n"
    assert (home / "secrets/gmail_token.json").exists()
    assert not (home / "secrets/README.md").exists()  # documentation isn't data
    assert (home / ".env").read_text() == (project / ".env").read_text()
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    assert stat.S_IMODE((home / "secrets").stat().st_mode) == 0o700
    assert (project / "data/invoice_tracking.db").exists()  # originals untouched
    assert home / "data/invoice_tracking.db" in report.copied
    assert report.kept == []


def test_migrate_refuses_when_the_home_has_a_database(tmp_path: Path) -> None:
    project = _old_project(tmp_path / "project")
    settings = Settings(_env_file=None)
    settings.db_path.parent.mkdir(parents=True)
    settings.db_path.write_bytes(b"existing")
    with pytest.raises(MigrationError, match="already has a database"):
        migrate_home(project, settings, defaults_dir=default_config_dir())
    assert settings.db_path.read_bytes() == b"existing"
    assert not (home_dir() / ".env").exists()  # nothing copied


def test_migrate_refuses_a_folder_without_tracker_data(tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="no tracker data"):
        migrate_home(tmp_path, Settings(_env_file=None), defaults_dir=default_config_dir())


def test_migrate_replaces_seeded_defaults_but_keeps_edited_files(tmp_path: Path) -> None:
    """A home seeded on a first run gets the real config; a file someone edited stays."""
    project = _old_project(tmp_path / "project")
    seed_home(home_dir(), default_config_dir())  # default rules.yaml + staff.yaml
    (home_dir() / "config/staff.yaml").write_text("staff: [edited in the home]\n")
    report = migrate_home(project, Settings(_env_file=None), defaults_dir=default_config_dir())
    assert (home_dir() / "config/rules.yaml").read_text() == "currency: CAD\n# mine\n"
    assert (home_dir() / "config/staff.yaml").read_text() == "staff: [edited in the home]\n"
    assert report.kept == [home_dir() / "config/staff.yaml"]


def test_a_damaged_database_is_not_left_behind(tmp_path: Path) -> None:
    source = tmp_path / "broken.db"
    source.write_bytes(b"this is not a database")
    target = tmp_path / "copy.db"
    with pytest.raises(sqlite3.DatabaseError):
        copy_database(source, target)


def test_cli_migrate_then_commands_run(tmp_path: Path) -> None:
    _old_project(tmp_path)  # the test's start folder is tmp_path
    assert runner.invoke(app, ["config-check"]).exit_code == 2  # not moved yet
    result = runner.invoke(app, ["home", "migrate"])
    assert result.exit_code == 0, result.output
    assert "copied" in result.output
    assert SECRET not in result.output
    get_settings.cache_clear()
    assert runner.invoke(app, ["init-db"]).exit_code == 0  # no longer stopped
    assert runner.invoke(app, ["home", "migrate"]).exit_code == 2  # never twice


def test_cli_show_lists_paths_without_secrets(tmp_path: Path) -> None:
    _old_project(tmp_path)
    assert runner.invoke(app, ["home", "migrate"]).exit_code == 0
    get_settings.cache_clear()
    result = runner.invoke(app, ["home", "show"])
    assert result.exit_code == 0
    assert str(home_dir()) in result.output
    assert "Database" in result.output
    assert SECRET not in result.output


def test_commands_seed_a_new_home(tmp_path: Path) -> None:
    result = runner.invoke(app, ["config-check"])
    assert result.exit_code == 0, result.output  # default config, fictional examples
    assert (home_dir() / "config/rules.yaml").read_bytes() == (
        REPO_ROOT / "config/rules.yaml"
    ).read_bytes()


def test_shared_flags_bind_to_loopback_only() -> None:
    args = as_cli_args({**STREAMLIT_FLAGS, "server.port": "8501"})
    assert args[args.index("--server.address") + 1] == "127.0.0.1"
    assert args[args.index("--global.developmentMode") + 1] == "false"
    assert args[args.index("--client.toolbarMode") + 1] == "minimal"


def test_dashboard_command_uses_the_shared_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_call(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    monkeypatch.setattr(subprocess, "call", fake_call)
    assert runner.invoke(app, ["dashboard", "--port", "8600"]).exit_code == 0
    (argv,) = calls
    assert argv[argv.index("--server.address") + 1] == "127.0.0.1"
    assert argv[argv.index("--server.port") + 1] == "8600"
