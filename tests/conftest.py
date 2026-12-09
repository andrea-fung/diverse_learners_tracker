"""Shared fixtures: isolated settings, temp config dir, temp database, fakes."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from invoice_tracking.settings import Settings, get_settings
from invoice_tracking.storage.db import init_db, make_engine
from tests.fakes import FakeClock, InMemoryRepository
from tests.fakes.fixtures import REPO_ROOT


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Never read the developer's real .env or environment during tests."""
    for key in list(os.environ):
        if key.startswith("INVOICE_TRACKING_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # a stray .env in the repo root is not picked up
    monkeypatch.setenv("INVOICE_TRACKING_HOME", str(tmp_path / "home"))  # never the real home
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """A config dir holding the repo's real rule files and the example personal files."""
    target = tmp_path / "config"
    target.mkdir()
    source = REPO_ROOT / "config"
    shutil.copy(source / "rules.yaml", target / "rules.yaml")
    shutil.copy(source / "matching_rules.yaml", target / "matching_rules.yaml")
    shutil.copy(source / "invoice_schedules.example.yaml", target / "invoice_schedules.yaml")
    shutil.copy(source / "staff.example.yaml", target / "staff.yaml")
    return target


@pytest.fixture
def settings(tmp_path: Path, config_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        env="test",
        db_path=tmp_path / "test.db",
        config_dir=config_dir,
        log_json=True,
    )


@pytest.fixture
def engine(settings: Settings) -> Engine:
    eng = make_engine(settings.db_path)
    init_db(eng)
    return eng


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()
