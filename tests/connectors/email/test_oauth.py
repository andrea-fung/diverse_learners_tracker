"""Gmail OAuth login and token storage. Never opens a browser or calls Google."""

from __future__ import annotations

import json
import stat
from collections.abc import Sequence
from pathlib import Path

import pytest

from invoice_tracking.connectors.email.gmail_reader import GMAIL_READ_SCOPES
from invoice_tracking.connectors.email.oauth import (
    GmailAuthError,
    authorize,
    load_credentials,
)

FAKE_TOKEN = '{"token": "fake-access", "refresh_token": "fake-refresh"}'  # noqa: S105 (fake)


class _FakeCredentials:
    def __init__(self, granted: Sequence[str] | None) -> None:
        self.granted_scopes = granted

    def to_json(self) -> str:
        return FAKE_TOKEN


def _client_file(tmp_path: Path, kind: str = "installed") -> Path:
    path = tmp_path / "client.json"
    path.write_text(json.dumps({kind: {"client_id": "fake-id", "client_secret": "fake"}}))
    return path


def _consent(granted: Sequence[str] | None):  # type: ignore[no-untyped-def]
    calls: list[Sequence[str]] = []

    def consent(client_secrets_path: Path, scopes: Sequence[str]) -> _FakeCredentials:
        calls.append(scopes)
        return _FakeCredentials(granted)

    return consent, calls


def test_authorize_saves_token_readable_by_owner_only(tmp_path: Path) -> None:
    consent, calls = _consent(GMAIL_READ_SCOPES)
    token = tmp_path / "secrets" / "gmail_token.json"
    authorize(
        client_secrets_path=_client_file(tmp_path),
        token_path=token,
        scopes=GMAIL_READ_SCOPES,
        consent=consent,
    )
    assert calls == [GMAIL_READ_SCOPES]  # asks for read-only, nothing else
    assert token.read_text() == FAKE_TOKEN
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert not token.with_name(token.name + ".tmp").exists()


def test_authorize_tightens_permissions_of_an_existing_token(tmp_path: Path) -> None:
    token = tmp_path / "token.json"
    token.write_text("old")
    token.chmod(0o644)
    consent, _ = _consent(GMAIL_READ_SCOPES)
    authorize(
        client_secrets_path=_client_file(tmp_path),
        token_path=token,
        scopes=GMAIL_READ_SCOPES,
        consent=consent,
    )
    assert stat.S_IMODE(token.stat().st_mode) == 0o600


def test_authorize_fails_when_scope_was_unticked(tmp_path: Path) -> None:
    consent, _ = _consent(granted=[])
    token = tmp_path / "token.json"
    with pytest.raises(GmailAuthError, match=r"gmail\.readonly"):
        authorize(
            client_secrets_path=_client_file(tmp_path),
            token_path=token,
            scopes=GMAIL_READ_SCOPES,
            consent=consent,
        )
    assert not token.exists()


def test_authorize_explains_a_missing_client_file(tmp_path: Path) -> None:
    consent, calls = _consent(GMAIL_READ_SCOPES)
    with pytest.raises(GmailAuthError, match="not found"):
        authorize(
            client_secrets_path=tmp_path / "missing.json",
            token_path=tmp_path / "token.json",
            scopes=GMAIL_READ_SCOPES,
            consent=consent,
        )
    assert calls == []  # never starts the browser flow


def test_authorize_rejects_a_web_client(tmp_path: Path) -> None:
    consent, _ = _consent(GMAIL_READ_SCOPES)
    with pytest.raises(GmailAuthError, match="Desktop app"):
        authorize(
            client_secrets_path=_client_file(tmp_path, kind="web"),
            token_path=tmp_path / "token.json",
            scopes=GMAIL_READ_SCOPES,
            consent=consent,
        )


def test_load_credentials_without_token_names_the_login_command(tmp_path: Path) -> None:
    with pytest.raises(GmailAuthError, match="invoice-tracking auth gmail"):
        load_credentials(tmp_path / "missing.json", GMAIL_READ_SCOPES)
