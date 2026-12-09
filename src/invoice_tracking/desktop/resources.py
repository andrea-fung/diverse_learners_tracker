"""Where the app's own files are, in development and in the packaged app.

PyInstaller unpacks bundled data files under ``sys._MEIPASS`` and sets
``sys.frozen``. Nothing here depends on the working directory, which is ``/`` when the
app is opened from Finder. Application files (read-only) are kept apart from the user's
data, which lives in the data home (``settings.home_dir()``).
"""

from __future__ import annotations

import sys
from pathlib import Path

from invoice_tracking.settings import default_config_dir

#: ``src/invoice_tracking`` in development.
_PACKAGE_DIR = Path(__file__).resolve().parents[1]
#: Folder in the bundle holding the default config files (see packaging/).
BUNDLED_DEFAULTS = "config_defaults"


def is_frozen() -> bool:
    """True inside the packaged app."""
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """The packaged app's unpacked files; unused in development."""
    return Path(getattr(sys, "_MEIPASS", _PACKAGE_DIR.parent))


def app_script() -> Path:
    """The Streamlit page to serve (a real file: Streamlit runs a script path)."""
    if is_frozen():
        return bundle_dir() / "invoice_tracking" / "dashboard" / "app.py"
    return _PACKAGE_DIR / "dashboard" / "app.py"


def defaults_dir() -> Path:
    """The default config files ``seed_home`` copies into a new home."""
    return bundle_dir() / BUNDLED_DEFAULTS if is_frozen() else default_config_dir()
