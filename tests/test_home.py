"""The data home (docs/DESKTOP_APP.md section 4): where every program finds its files."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from invoice_tracking.cli import app
from invoice_tracking.settings import (
    DEFAULT_CONFIG_FILES,
    REPO_ROOT,
    Settings,
    get_settings,
    home_dir,
    logs_dir,
    seed_home,
    unmigrated_files,
)

runner = CliRunner()


def test_default_home_is_under_application_support(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INVOICE_TRACKING_HOME")
    expected = Path.home() / "Library/Application Support/Diverse-learners/Invoice Tracker"
    assert home_dir() == expected
    assert logs_dir() == Path.home() / "Library/Logs/Diverse-learners/Invoice Tracker"


def test_home_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_HOME", str(tmp_path / "elsewhere"))
    assert home_dir() == tmp_path / "elsewhere"


def test_relative_paths_resolve_against_the_home() -> None:
    settings = Settings(_env_file=None)
    home = home_dir()
    assert settings.db_path == home / "data" / "invoice_tracking.db"
    assert settings.config_dir == home / "config"
    assert settings.gmail_client_secrets == home / "secrets" / "gmail_client_secret.json"
    assert settings.gmail_token == home / "secrets" / "gmail_token.json"


def test_absolute_paths_are_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INVOICE_TRACKING_DB_PATH", str(tmp_path / "exact.db"))
    settings = Settings(_env_file=None, config_dir=tmp_path / "cfg")
    assert settings.db_path == tmp_path / "exact.db"
    assert settings.config_dir == tmp_path / "cfg"


def test_zapier_bridge_resolves_against_the_repo() -> None:
    assert Settings(_env_file=None).zapier_bridge_dir == REPO_ROOT / "bridges" / "zapier_tables"


def test_env_file_is_read_from_the_home_only(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("INVOICE_TRACKING_MANAGER_EMAIL=cwd@example.test\n")
    assert get_settings().manager_email is None  # the start folder's .env is ignored
    home_dir().mkdir(parents=True)
    (home_dir() / ".env").write_text("INVOICE_TRACKING_MANAGER_EMAIL=home@example.test\n")
    get_settings.cache_clear()
    assert get_settings().manager_email == "home@example.test"


def _defaults(tmp_path: Path) -> Path:
    folder = tmp_path / "defaults"
    folder.mkdir()
    for source, _ in DEFAULT_CONFIG_FILES:
        (folder / source).write_text(f"# default {source}\n")
    return folder


def test_seed_home_creates_folders_and_default_config(tmp_path: Path) -> None:
    home = tmp_path / "new-home"
    created = seed_home(home, _defaults(tmp_path))
    for folder in ("data", "config", "secrets", "run"):
        assert (home / folder).is_dir()
    assert sorted(p.name for p in created) == sorted(name for _, name in DEFAULT_CONFIG_FILES)
    assert (home / "config/staff.yaml").read_text() == "# default staff.example.yaml\n"


def test_seed_home_never_overwrites(tmp_path: Path) -> None:
    home = tmp_path / "new-home"
    (home / "config").mkdir(parents=True)
    (home / "config/rules.yaml").write_text("mine\n")
    created = seed_home(home, _defaults(tmp_path))
    assert (home / "config/rules.yaml").read_text() == "mine\n"
    assert home / "config/rules.yaml" not in created
    assert seed_home(home, tmp_path / "defaults") == []  # all present now


def test_seed_home_works_with_the_repo_config() -> None:
    for source, _ in DEFAULT_CONFIG_FILES:
        assert (REPO_ROOT / "config" / source).is_file()


def _old_layout(folder: Path) -> None:
    (folder / "data").mkdir(parents=True, exist_ok=True)
    (folder / "data/invoice_tracking.db").write_bytes(b"")
    (folder / ".env").write_text("")


def test_unmigrated_files_found_when_the_home_has_no_database(tmp_path: Path) -> None:
    _old_layout(tmp_path)
    found = unmigrated_files(tmp_path, Settings(_env_file=None))
    assert found == [tmp_path / "data/invoice_tracking.db", tmp_path / ".env"]


def test_nothing_unmigrated_once_the_home_has_a_database(tmp_path: Path) -> None:
    _old_layout(tmp_path)
    settings = Settings(_env_file=None)
    settings.db_path.parent.mkdir(parents=True)
    settings.db_path.write_bytes(b"")
    assert unmigrated_files(tmp_path, settings) == []


def test_nothing_unmigrated_without_old_files(tmp_path: Path) -> None:
    assert unmigrated_files(tmp_path, Settings(_env_file=None)) == []


def test_cli_stops_instead_of_starting_a_second_database(tmp_path: Path) -> None:
    _old_layout(tmp_path)  # the test's start folder is tmp_path
    result = runner.invoke(app, ["init-db"])
    assert result.exit_code == 2
    assert "home migrate" in result.output
    assert not get_settings().db_path.exists()  # nothing created in the home
