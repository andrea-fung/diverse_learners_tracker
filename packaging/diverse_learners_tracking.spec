# PyInstaller spec for the desktop app (docs/DESKTOP_APP.md section 7).
# Build with `make app` (scripts/build_macos_app.sh), not by running PyInstaller by hand:
# the script uses a clean environment, signs the result and runs its self-test.
#
# Names: the .app file is "Diverse Learners Tracking"; the menu bar and Dock show the
# short name "DL Tracker". The data home and logs folders are separate and unchanged.

from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent  # noqa: F821 (defined by PyInstaller)
APP_NAME = "Diverse Learners Tracking"
SHORT_NAME = "DL Tracker"
BUNDLE_ID = "com.diverselearners.tracking"
ICON = ROOT / "packaging" / "icon.icns"
#: Default config copied into a new data home by seed_home (fictional examples only).
DEFAULT_CONFIG = [
    "rules.yaml",
    "matching_rules.yaml",
    "invoice_schedules.example.yaml",
    "staff.example.yaml",
    "payment_method.example.yaml",
    "notes.example.yaml",
]
#: Parts of the package the window never uses: the CLI, and Gmail reading and reminders
#: and Calendar (run from the CLI). Left out of the app and its analysis. The notepad's
#: sender (gmail_notes_sender) and oauth stay: the Operations tab sends notes from the
#: window, through google-auth (docs/OPERATIONS_TAB.md section 5).
SKIPPED_MODULES = (
    "invoice_tracking.cli",
    "invoice_tracking.connectors.email.gmail_reader",
    "invoice_tracking.connectors.email.gmail_sender",
    "invoice_tracking.connectors.calendar",
)


def _wanted(name: str) -> bool:
    return not name.startswith(SKIPPED_MODULES)


st_datas, st_binaries, st_hidden = collect_all("streamlit")

datas = [
    *st_datas,
    # Streamlit runs the page from a real file path.
    (str(ROOT / "src/invoice_tracking/dashboard/app.py"), "invoice_tracking/dashboard"),
    # schema.sql, read through importlib.resources.
    *collect_data_files("invoice_tracking"),
    *[(str(ROOT / "config" / name), "config_defaults") for name in DEFAULT_CONFIG],
]

hiddenimports = [
    *st_hidden,
    # app.py is a data file, so its imports aren't seen by the analysis: list them.
    *collect_submodules("invoice_tracking", filter=_wanted),
    "streamlit.testing.v1",  # the --self-test render check
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "entry.py")],
    binaries=st_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        *SKIPPED_MODULES,
        "googleapiclient",
        "google_auth_oauthlib",
        "EventKit",
        "pytest",
        "mypy",
        "ruff",
        "tkinter",
        "IPython",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,
    upx=False,
    target_arch="arm64",
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    upx=False,
    name=APP_NAME,
)

app = BUNDLE(  # noqa: F821
    coll,
    name=f"{APP_NAME}.app",
    icon=str(ICON) if ICON.exists() else None,
    bundle_identifier=BUNDLE_ID,
    version=version("invoice-tracking"),
    info_plist={
        "CFBundleName": SHORT_NAME,
        "CFBundleDisplayName": SHORT_NAME,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "13.0",
        "LSApplicationCategoryType": "public.app-category.business",
    },
)
