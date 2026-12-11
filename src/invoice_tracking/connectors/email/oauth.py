"""Gmail OAuth: one-time browser login and loading the saved token (docs/adr/0010).

**One login, one token** (decided Dec 2026): ``invoice-tracking auth gmail`` grants
``gmail.readonly`` and ``gmail.send.self`` together. The reader and the sender load the
same token, each checking only for the scope it needs. ``gmail.send.self`` can only
send to the signed-in account itself, so the token can never email anyone else. This
module is shared plumbing: the caller passes the scopes.

Token files hold a refresh token: they are written readable by the owner only
(``0600``), live under the gitignored ``secrets/`` folder, and are never printed or
logged.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

#: The command that (re)creates the token.
LOGIN_COMMAND = "invoice-tracking auth gmail"
#: The token key holding the Gmail address it belongs to, where the login recorded it
#: (the notepad's token, docs/OPERATIONS_TAB.md section 5.3). Google's loader ignores it.
ACCOUNT_KEY = "account"


class GmailAuthError(RuntimeError):
    """A login or token problem, with a message the user can act on."""


class _Credentials(Protocol):
    """The parts of ``google.oauth2.credentials.Credentials`` used here."""

    @property
    def granted_scopes(self) -> Sequence[str] | None: ...

    def to_json(self) -> str: ...


#: Runs the browser consent flow and returns credentials. Injected so tests never open
#: a browser or call Google.
ConsentFlow = Callable[[Path, Sequence[str]], _Credentials]


def _browser_consent(client_secrets_path: Path, scopes: Sequence[str]) -> _Credentials:
    from google_auth_oauthlib.flow import InstalledAppFlow

    # Google may list granted scopes in another form ("email" for userinfo.email);
    # what was granted is checked by ``authorize`` itself.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets_path), list(scopes))
    # port=0: any free local port, so the login never clashes with another program.
    credentials: _Credentials = flow.run_local_server(
        port=0,
        open_browser=True,
        authorization_prompt_message="Opening your browser to sign in to Google...",
        success_message="Signed in. You can close this tab and return to the terminal.",
    )
    return credentials


def authorize(
    *,
    client_secrets_path: Path,
    token_path: Path,
    scopes: Sequence[str],
    consent: ConsentFlow = _browser_consent,
) -> _Credentials:
    """Run the consent flow for ``scopes`` and save the token to ``token_path``.
    Returns the credentials (``email_from_id_token`` reads the account from them when
    ``scopes`` include ``openid`` and ``userinfo.email``).

    Raises ``GmailAuthError`` if the client file is missing or not a Desktop-app
    client, or if Google granted fewer scopes than requested (the box was unticked on
    the consent screen). Overwrites an existing token: re-running is how to switch
    accounts or recover from a revoked token.
    """
    _check_client_file(client_secrets_path)
    credentials = consent(client_secrets_path, scopes)
    # None = Google didn't report scopes (all requested were granted); [] = none granted.
    reported = credentials.granted_scopes
    granted = set(scopes if reported is None else reported)
    missing = sorted(set(scopes) - granted)
    if missing:
        raise GmailAuthError(
            "Google did not grant "
            + ", ".join(missing)
            + ". Run the login again and leave the permission box ticked."
        )
    _write_private(token_path, credentials.to_json())
    return credentials


def email_from_id_token(id_token: str | None) -> str | None:
    """The ``email`` claim of an OpenID ID token, lower-cased; None if absent. The
    token came straight from Google over TLS during the login, so its signature isn't
    re-checked here."""
    if not id_token or id_token.count(".") != 2:
        return None
    payload = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError):
        return None
    email = claims.get("email") if isinstance(claims, dict) else None
    return email.strip().lower() if isinstance(email, str) and email.strip() else None


def save_token_account(token_path: Path, account: str) -> None:
    """Record in the token file which Gmail address it belongs to."""
    data = json.loads(token_path.read_text(encoding="utf-8"))
    data[ACCOUNT_KEY] = account
    _write_private(token_path, json.dumps(data))


def token_account(token_path: Path) -> str | None:
    """The Gmail address recorded in a token file (``save_token_account``); None if the
    file is missing, unreadable or records none."""
    try:
        data = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    account = data.get(ACCOUNT_KEY) if isinstance(data, dict) else None
    return account if isinstance(account, str) and account else None


def _check_client_file(path: Path) -> None:
    if not path.is_file():
        raise GmailAuthError(
            f"OAuth client file not found: {path}. Download the Desktop-app client JSON "
            "from Google Cloud (APIs & Services -> Credentials) and save it there."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GmailAuthError(f"OAuth client file {path} is not valid JSON.") from exc
    if "installed" not in data:
        kind = next(iter(data), "unknown") if isinstance(data, dict) else "unknown"
        raise GmailAuthError(
            f"OAuth client file {path} is a '{kind}' client; create one of type "
            "'Desktop app' instead."
        )


def _write_private(path: Path, content: str) -> None:
    """Write ``content`` atomically, readable and writable by the owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.chmod(tmp, 0o600)  # in case the file already existed with wider permissions
    tmp.replace(path)


def load_credentials(
    token_path: Path, scopes: Sequence[str], *, login_command: str = LOGIN_COMMAND
) -> object:
    """Load a saved token for ``scopes``, refreshing (and re-saving) it if expired.

    Returns ``google.oauth2.credentials.Credentials``. Raises ``GmailAuthError`` telling
    the user which login command to run if the token is missing, for other scopes,
    or revoked.
    """
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    command = login_command
    if not token_path.is_file():
        raise GmailAuthError(f"No Gmail token at {token_path}. Run: {command}")
    # Load with the scopes stored in the token (not ``scopes``), so the check below
    # tests what was actually granted.
    credentials = Credentials.from_authorized_user_file(str(token_path))  # type: ignore[no-untyped-call]
    if not credentials.has_scopes(list(scopes)):
        raise GmailAuthError(
            f"Token at {token_path} lacks the permission needed here. Run: {command}"
        )
    if not credentials.valid:
        if not credentials.refresh_token:
            raise GmailAuthError(f"Token at {token_path} cannot be refreshed. Run: {command}")
        try:
            credentials.refresh(Request())
        except RefreshError as exc:
            raise GmailAuthError(f"Gmail login expired or was revoked. Run: {command}") from exc
        refreshed = json.loads(credentials.to_json())
        if account := token_account(token_path):
            refreshed[ACCOUNT_KEY] = account  # keep which account the token is for
        _write_private(token_path, json.dumps(refreshed))
    return credentials
