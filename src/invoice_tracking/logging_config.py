"""Structured logging, configured in one place.

Call ``configure_logging(settings)`` once at process start (the CLI does this).
Everywhere else::

    from invoice_tracking.logging_config import get_logger
    log = get_logger(__name__)
    log.info("sync.finished", invoices_upserted=3)

Personal data policy (docs/adr/0008): log IDs and counts, never names, emails,
amounts or free text. As a safety net, ``redact_pii`` replaces the values of known
personal-data keys, at any nesting depth, with ``"[REDACTED]"``.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping, MutableMapping
from typing import Any

import structlog

from invoice_tracking.settings import Settings

REDACTED = "[REDACTED]"

#: Keys whose values are personal data. Matched case-insensitively.
PII_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "display_name",
        "student_name",
        "staff_name",
        "family_name",
        "aliases",
        "email",
        "family_email",
        "manager_email",
        "to",
        "from",
        "recipient",
        "subject",
        "body",
        "body_text",
        "attachment_names",
        "attachment_name",
        "notes",
        "title",
        "source_text",
        "fragment",
        "amount",
        "amount_cents",
    }
)


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            k: (REDACTED if isinstance(k, str) and k.lower() in PII_KEYS else _redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(_redact(v) for v in value)
    return value


def redact_pii(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: redact values of personal-data keys, recursively."""
    for key in list(event_dict):
        if key.lower() in PII_KEYS:
            event_dict[key] = REDACTED
        else:
            event_dict[key] = _redact(event_dict[key])
    return event_dict


def configure_logging(settings: Settings) -> None:
    """Configure structlog (and route stdlib logging through the same level) to stderr."""
    level = getattr(logging, settings.log_level)
    logging.basicConfig(level=level, stream=sys.stderr, format="%(message)s")

    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_json
        else structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_pii,
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.typing.FilteringBoundLogger:
    """Return a structured logger bound to ``module=name``."""
    logger: structlog.typing.FilteringBoundLogger = structlog.get_logger(name).bind(module=name)
    return logger
