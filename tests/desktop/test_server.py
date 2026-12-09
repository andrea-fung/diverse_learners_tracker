"""The server child: shared flags, parent watch, and a real start (self-test)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

import invoice_tracking.desktop.__main__ as entry
from invoice_tracking.desktop.__main__ import render_check, self_test
from invoice_tracking.desktop.resources import app_script, defaults_dir, is_frozen
from invoice_tracking.desktop.server import server_flags, watch_parent
from invoice_tracking.settings import DEFAULT_CONFIG_FILES, REPO_ROOT

SPEC = REPO_ROOT / "packaging" / "diverse_learners_tracking.spec"


def test_server_is_loopback_only_and_opens_no_browser() -> None:
    flags = server_flags(8123)
    assert flags["server.address"] == "127.0.0.1"
    assert flags["server.port"] == 8123
    assert flags["server.headless"] is True
    assert flags["global.developmentMode"] is False


def test_child_exits_when_its_parent_is_gone() -> None:
    parents = iter([100, 100, 1])  # re-parented to launchd on the third check
    exited = threading.Event()
    thread = watch_parent(
        100, interval=0.01, getppid=lambda: next(parents), exit_now=lambda code: exited.set()
    )
    thread.join(timeout=5)
    assert exited.is_set()


def test_development_resources_exist() -> None:
    assert not is_frozen()
    assert app_script().is_file()
    for source, _ in DEFAULT_CONFIG_FILES:
        assert (defaults_dir() / source).is_file()


def test_self_test_renders_the_page_and_starts_the_real_server(tmp_path: Path) -> None:
    """The page renders headless, then the real Streamlit server starts in a child
    process, answers, and stops."""
    assert self_test(tmp_path / "self-test.log") == 0


def test_self_test_fails_when_the_page_does_not_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken_app.py"
    broken.write_text("import a_module_left_out_of_the_app\n")
    monkeypatch.setattr(entry, "app_script", lambda: broken)
    assert render_check() is not None
    assert self_test(tmp_path / "self-test.log") == 1
    assert "didn't render" in capsys.readouterr().err


def test_the_app_bundles_every_default_config_file() -> None:
    """seed_home copies these into a new home; the packaged app must include each one."""
    spec = SPEC.read_text(encoding="utf-8")
    for source, _ in DEFAULT_CONFIG_FILES:
        assert f'"{source}"' in spec
