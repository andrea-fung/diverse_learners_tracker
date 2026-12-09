"""``invoice-tracking home update-rules``: new default rules reach an existing home
(docs/DESKTOP_APP.md sections 4 and 12)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from typer.testing import CliRunner

from invoice_tracking.cli import app
from invoice_tracking.home import RULE_FILES, update_rules
from invoice_tracking.settings import default_config_dir, get_settings, home_dir, seed_home

runner = CliRunner()


def _defaults(folder: Path) -> Path:
    folder.mkdir(parents=True)
    for name in RULE_FILES:
        (folder / name).write_text(f"# new default {name}\n")
    return folder


def test_changed_rules_are_replaced_and_backed_up(tmp_path: Path) -> None:
    defaults = _defaults(tmp_path / "defaults")
    config = tmp_path / "config"
    config.mkdir()
    (config / "rules.yaml").write_text("# my edited copy\n")
    (config / "matching_rules.yaml").write_text("# new default matching_rules.yaml\n")

    result = update_rules(config, defaults, now=datetime(2026, 12, 8, 15, 30, 0))

    assert result.updated == [config / "rules.yaml"]
    assert result.unchanged == [config / "matching_rules.yaml"]
    assert (config / "rules.yaml").read_text() == "# new default rules.yaml\n"
    backup = config / "backup" / "rules.yaml.20261208-153000"
    assert result.backups == [backup]
    assert backup.read_text() == "# my edited copy\n"  # the hand edit is never lost


def test_check_writes_nothing(tmp_path: Path) -> None:
    defaults = _defaults(tmp_path / "defaults")
    config = tmp_path / "config"
    config.mkdir()
    (config / "rules.yaml").write_text("# old\n")

    result = update_rules(config, defaults, check=True)

    assert result.updated == [config / "rules.yaml"]
    assert result.added == [config / "matching_rules.yaml"]
    assert result.backups == []
    assert (config / "rules.yaml").read_text() == "# old\n"
    assert not (config / "matching_rules.yaml").exists()
    assert not (config / "backup").exists()


def test_missing_rules_are_added(tmp_path: Path) -> None:
    defaults = _defaults(tmp_path / "defaults")
    config = tmp_path / "config"
    result = update_rules(config, defaults)
    assert result.added == [config / name for name in RULE_FILES]
    assert result.backups == []


def test_personal_files_are_never_touched(tmp_path: Path) -> None:
    defaults = _defaults(tmp_path / "defaults")
    (defaults / "staff.example.yaml").write_text("# fictional\n")
    config = tmp_path / "config"
    config.mkdir()
    (config / "staff.yaml").write_text("# real staff\n")
    update_rules(config, defaults)
    assert (config / "staff.yaml").read_text() == "# real staff\n"


def test_cli_updates_the_home_from_the_project_defaults() -> None:
    config = get_settings().config_dir
    seed_home(home_dir(), default_config_dir())
    (config / "rules.yaml").write_text("# out of date\n")

    check = runner.invoke(app, ["home", "update-rules", "--check"])
    assert check.exit_code == 0
    assert "would update" in check.output
    assert (config / "rules.yaml").read_text() == "# out of date\n"

    result = runner.invoke(app, ["home", "update-rules"])
    assert result.exit_code == 0
    assert "previous copy" in result.output
    expected = (default_config_dir() / "rules.yaml").read_bytes()
    assert (config / "rules.yaml").read_bytes() == expected

    again = runner.invoke(app, ["home", "update-rules"])
    assert "already up to date" in again.output
