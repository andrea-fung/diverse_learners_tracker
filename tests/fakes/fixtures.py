"""Helpers for loading the fictional fixtures in ``tests/fixtures``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, TypeAdapter

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
REPO_ROOT = FIXTURES_DIR.parent.parent

M = TypeVar("M", bound=BaseModel)


def load_json(relative_path: str) -> Any:
    """Parse a JSON fixture file."""
    return json.loads((FIXTURES_DIR / relative_path).read_text(encoding="utf-8"))


def load_models(relative_path: str, model: type[M]) -> list[M]:
    """Parse a JSON array fixture into validated models."""
    return TypeAdapter(list[model]).validate_python(load_json(relative_path))  # type: ignore[valid-type]
