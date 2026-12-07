from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
import structlog

from invoice_tracking.logging_config import REDACTED, configure_logging, get_logger, redact_pii
from invoice_tracking.settings import Settings


@pytest.fixture(autouse=True)
def _reset_structlog() -> Iterator[None]:
    yield
    structlog.reset_defaults()


def test_redacts_top_level_and_nested_pii() -> None:
    event = {
        "event": "x",
        "student_id": "TB-S-0001",
        "student_name": "Alex Example",
        "payload": {"Email": "a@example.test", "items": [{"amount_cents": 100, "id": 1}]},
    }
    out = redact_pii(None, "info", event)
    assert out["student_id"] == "TB-S-0001"
    assert out["student_name"] == REDACTED
    assert out["payload"]["Email"] == REDACTED
    assert out["payload"]["items"][0] == {"amount_cents": REDACTED, "id": 1}


def test_configured_logger_emits_json_without_pii(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(_env_file=None, log_json=True))
    get_logger("test").info("sync.done", student_id="TB-S-0001", display_name="Alex Example")
    line = capsys.readouterr().err.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "sync.done"
    assert record["student_id"] == "TB-S-0001"
    assert "Alex" not in line
