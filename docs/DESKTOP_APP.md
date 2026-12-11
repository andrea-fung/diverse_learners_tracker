# Desktop app

## Goal

Turn the Invoice & Staff Payment Tracker dashboard into an installable macOS app.

The app opens from a normal `.app` icon in its own window. The user doesn't need Terminal, a
Python environment, or a manually started server.

The existing Streamlit dashboard and its behaviour stay as they are. Don't rewrite it in
another framework or duplicate its business logic.

**Decisions (Dec 2026)**

- **Scope: the dashboard only.** Sync (Zapier, Gmail) stays with the CLI and the launchd job.
  Calendar may move into the app later; the design leaves room for it (section 9).
- **One data home: `~/Library/Application Support/Diverse-learners/Invoice Tracker/`.** It holds the
  database, config, `.env` and secrets. The app, the CLI and the launchd job all use it, so
  there is exactly one database. Existing files move there through an explicit one-time
  command, never silently.

  Why not the project folder: the repo is in `~/Desktop`, which macOS protects. An app
  opened from Finder must ask for Desktop access. Because a locally built app is only
  ad-hoc signed, macOS can forget that permission after each rebuild and ask again. If the
  user says no, the app can't open the database. Application Support needs no permission
  and is where Mac apps normally keep their data.
- **Future goal: change configuration from the interface**, not the codebase. Everything
  below is built so that a Settings tab can be added later without moving files again
  (section 9).
- **Two Macs (Dec 2026): a production Mac and a development Mac.** Another Mac becomes the
  **real tracker** for the same business: it syncs, keeps the review decisions that count
  and is the only Mac that sends reminders. This Mac becomes the **development Mac**, where
  new features are built and tried. Code moves through GitHub; each Mac keeps its own data
  home. The other Mac updates with one command, `make update`. Shared live editing between
  the Macs was considered and set aside (section 12.1).

**Status (Dec 2026): built.** The app is **DL Tracker**: the file is `Diverse Learners
Tracking.app`, and the menu bar and Dock show the short name. Section 0 is how to use it;
sections 1–11 are the design and why it's built this way; section 12 is the plan for a
second Mac (decided Dec 2026: the other Mac runs the real tracker, this one is for
development).

## 0. Build, launch, update and troubleshoot

### One-time setup

- Apple's Command Line Tools: `xcode-select --install`, then check that
  `xcode-select -p` prints `/Library/Developer/CommandLineTools`. The build and `make`
  need them.
- The development environment: `make install`. It includes the `desktop` extra
  (pywebview and PyInstaller).
- Your data in the data home: `invoice-tracking home show` should list the database as
  present. If it still lives in the project folder, run `invoice-tracking home migrate`
  first (section 4).

### Build

```bash
make app
```

It takes a few minutes and ends with `self-test ok` and the path of
`dist/Diverse Learners Tracking.app` (about 250 MB). Section 8 lists the steps. The build
never touches your data: the self-test runs in an empty temporary data home.

### Install and launch

1. In Finder, open the project's `dist` folder (`open dist` from the project folder).
   It holds two items named "Diverse Learners Tracking": take the one with the app icon
   (Kind: Application), not the folder, which is left over from the build.
2. Drag it into **Applications**.
3. To keep it in the Dock: drag it from Applications into the Dock, or open it,
   right-click its Dock icon and choose **Options → Keep in Dock**.
4. Open it from the Dock, Launchpad or Applications. A loading screen appears at once, then
   the dashboard.

Closing the window or quitting (Cmd-Q) stops the dashboard server. Opening the app again
while it's open brings back the same window.

**From the source, without building** (to try a change): `invoice-tracking desktop` or
`make desktop` from the project folder. It runs the current code from `.venv`, with the
same window and the same data home.

### Keeping the data up to date (sync)

Opening the app doesn't sync. The dashboard only shows what's already in the database.
New TutorBird invoices, Gmail, payments and calendar lessons come in through
`invoice-tracking run` (sync → reconcile → remind), in one of two ways:

- **By hand**: run `invoice-tracking run` in Terminal, then refresh the app (or switch
  tabs) to see the new data. This is the usual way on the development Mac.
- **Automatically, every day**: `make install-schedule` from the project folder, once.
  It installs a launchd job that runs `invoice-tracking run` every day, whether the
  app is open or not. If the Mac is asleep when a run is due, the job runs when it wakes.
  `make uninstall-schedule` removes it. Install it **on the real tracker's Mac only**:
  it's the one Mac that sends reminders. Section 12.3 step 8 covers installing,
  checking and testing it, and the Calendar permission the job needs.

Saving in the Operations tab, or answering a review card, reconciles at once but doesn't
sync.

### Update

**On the development Mac** (where the code changes):

1. Change the code, and try it with `make desktop`.
2. `make app`.
3. Quit the app, drag the new one from `dist` into Applications and choose **Replace**.
   The Dock icon keeps working.
4. If the change touched `config/rules.yaml` or `config/matching_rules.yaml`:
   `invoice-tracking home update-rules`.
5. When it's ready for the real tracker: `make check`, then commit and push (section 12.4).

**On the real tracker's Mac**: quit DL Tracker, then `make update` from the project
folder. It pulls the latest code, reinstalls, rebuilds and self-tests the app, replaces it
in Applications, updates the default rules and checks the config (section 12.4).

What carries over: everything in the data home (database, `.env`, Gmail sign-in, config).
If an update changes the database layout, the app upgrades the database the first time it
opens it (`storage/db.py`), keeping every row. What doesn't on its own: changed default
rules. `invoice-tracking home update-rules` (run by `make update`) copies them in, with a
backup (section 4).

### Where the logs are

All in `~/Library/Logs/Diverse-learners/Invoice Tracker/`. None of them hold names,
addresses, amounts or email subjects.

| File | What it records |
|---|---|
| `desktop.log` | The app starting and stopping, and why the dashboard failed to start. |
| `server.log` | The dashboard server's own output. Moved to `server.log.1` when it passes 5 MB. |
| `run.out.log`, `run.err.log` | The launchd job (`invoice-tracking run` every day). |

### Troubleshooting

| What you see | What to do |
|---|---|
| The window says the dashboard couldn't start, or stopped. | Click **Retry**. If it fails again, the last lines of `server.log` say why. |
| The dashboard shows placeholder data and "No data yet". | `invoice-tracking home show`: is the database in the data home? If not, `invoice-tracking home migrate`. |
| A small window says DL Tracker is already open. | Another copy is open, often `make desktop` in Terminal next to the installed app. Close one. The lock is released automatically when a copy ends, even after a crash. |
| macOS won't open the app the first time after a rebuild. | Right-click the app and choose **Open**, or allow it in System Settings → Privacy & Security. The app is signed for this Mac only. |
| A change to `rules.yaml` or `matching_rules.yaml` in the project has no effect. | The tracker reads the copies in the data home. `invoice-tracking home update-rules` copies the new defaults in (section 4). |
| `make update` stops with "DL Tracker is open". | Quit the app (Cmd-Q) and run it again. |
| `make update` stops with "local changes". | Files in the project folder were edited on the real tracker's Mac. Changes belong on the development Mac: `git restore <file>` (after copying anything you need), then run it again. |
| `make update` stops at `git pull`. | Nothing was changed. Check the internet connection and GitHub access (`git fetch`). |
| `make update` stops at `make app`. | The app in Applications was not changed, so the tracker still works on the previous version. Fix the build on the development Mac, push, and run `make update` again. |
| `make app` stops with "Command Line Tools are missing". | `xcode-select --install`, then `make app` again. |
| `make app` stops with "self-test failed". | The message names the reason. Run the check again by hand: `INVOICE_TRACKING_HOME="$(mktemp -d)" "dist/Diverse Learners Tracking.app/Contents/MacOS/Diverse Learners Tracking" --self-test`. A missing module usually means adding it to `hiddenimports` in the spec. |
| You suspect a server was left running. | `pgrep -fl "Diverse Learners Tracking"` (and `pgrep -fl invoice_tracking.desktop` for `make desktop`). It should find nothing when the app is closed. |

## 1. How the app works (read before changing anything)

This section described the starting point; it's kept current where things changed.

- The dashboard is Streamlit, not Flask or FastAPI:
  - `src/invoice_tracking/dashboard/app.py` renders the page;
  - `src/invoice_tracking/dashboard/view_model.py` builds its data from the repository.
- `invoice-tracking dashboard` (in `cli.py`) runs `python -m streamlit run app.py` on
  `127.0.0.1:8501` with the shared flags (section 5). It was `localhost` before the app.
- The dashboard reads the SQLite database, saves review decisions, re-runs reconcile after
  each decision, checks for new sync data every 60 seconds, and shows fictional placeholder
  data with a warning when there is no database. All of this must keep working.
- **All configuration goes through `src/invoice_tracking/settings.py`.** No other module
  reads environment variables or config files.
  - `Settings` reads `INVOICE_TRACKING_*` variables and the data home's `.env`.
  - The YAML loaders read `rules.yaml`, `matching_rules.yaml`, `invoice_schedules.yaml` and
    `staff.yaml` from the data home's `config/`.
- **Paths used to be relative to the working directory** (`.env`,
  `data/invoice_tracking.db`, `config/`, `secrets/…`). That was the main thing to fix; they
  now resolve against the data home (section 4).

## 2. Problems with the obvious approach

Each of these breaks the app or makes it worse to use. The sections below fix them.

| # | Problem | Fix |
|---|---|---|
| 1 | Opened from Finder, the working directory is `/`. Relative paths find no database, so the app quietly shows placeholder data. | One data home, resolved to absolute paths (section 4). |
| 2 | `sys.executable -m streamlit` doesn't work in a PyInstaller build: `sys.executable` is the frozen app. | The app re-launches itself with `--serve` and runs Streamlit in-process through `streamlit.web.bootstrap` (section 5). |
| 3 | Streamlit runs a script **file**, but PyInstaller puts modules in an archive. | Ship `dashboard/app.py` and `storage/schema.sql` as data files (section 7). |
| 4 | Stopping the server when the window closes misses a crash or force-quit, which leaves an orphaned server. | The server watches its parent and exits when the parent is gone (section 5). |
| 5 | Waiting for the server before showing a window leaves 3–8 seconds of nothing after a double-click. | Open the window at once with a loading screen (section 6). |
| 6 | A fixed port 8501 collides with a dev `invoice-tracking dashboard`. | Ask the OS for a free loopback port (section 5). |
| 7 | Streamlit's developer features (Deploy button, file watcher, run-on-save) are on by default. | One shared flag list turns them off (section 5). |
| 8 | With no config files, `load_rules` raises on first launch. | Seed default config into the home, never overwriting (section 4). |
| 9 | Bundling everything installed makes the app large and slow to start. | Exclude Gmail, Calendar, test and dev packages: the dashboard doesn't use them (section 7). |
| 10 | No place for logs, no automated check of the built app, and the launchd job wouldn't follow a moved database. | Logs in `~/Library/Logs/Diverse-learners/Invoice Tracker/`, a `--self-test` flag, and an updated launchd template (sections 4, 7, 8). |

## 3. Security

- Bind the server to `127.0.0.1` only, never `0.0.0.0`; nothing is exposed to the network.
  The CLI `dashboard` does the same.
- No credentials or secrets in the bundle. Secrets stay in the data home.
- Database and config stay outside the bundle: a `.app` is an installation, not a
  writable data folder.
- Logs never contain invoice amounts, names, email addresses or subjects. This is the
  project's existing logging rule.
- No developer tools in the window (`debug=False`); Streamlit's toolbar set to `minimal`.
- The server never outlives the app (section 5).

## 4. Data home and first launch

All of this goes in `settings.py`, the single settings module.

### Why relative paths fail in an app

The settings name files with relative paths (`data/invoice_tracking.db`, `config/rules.yaml`,
`.env`, `secrets/gmail_token.json`). A relative path means "this file, inside the folder the
program was started from" (the **working directory**).

- From Terminal in the project folder, the working directory is the project folder, so
  `data/invoice_tracking.db` is the real database. The launchd job works the same way
  because its `WorkingDirectory` is the repo.
- An app opened from Finder starts with the working directory `/`. The same path becomes
  `/data/invoice_tracking.db`, which doesn't exist.
- The dashboard then falls back to placeholder data with a "No data yet" banner. That
  fallback is meant for a fresh install, so the data **looks** missing although it's
  safely in the project folder. `/config/rules.yaml` is missing too, so reconcile after a
  review decision fails.

### How the code knows to use the fixed folder

1. **One function names the folder.** `Path.home()` asks the system for the user's folder,
   so the result doesn't depend on where the program started.

   ```python
   def home_dir() -> Path:
       override = os.environ.get("INVOICE_TRACKING_HOME")
       if override:
           return Path(override).expanduser()
       return Path.home() / "Library" / "Application Support" / "Diverse-learners" / "Invoice Tracker"
   ```

2. **`Settings` attaches relative paths to it.** The defaults stay short
   (`data/invoice_tracking.db`, `config`). When the settings are read, any path not starting
   with `/` gets the home put in front:

   ```python
   def _in_home(path: Path) -> Path:
       return path if path.is_absolute() else home_dir() / path
   ```

   So `data/invoice_tracking.db` becomes
   `~/Library/Application Support/Diverse-learners/Invoice Tracker/data/invoice_tracking.db`.

3. **Nothing else changes.** The dashboard, reconcile and sync get their paths only from
   `get_settings()`, never by building their own. Once `settings.py` returns full paths,
   every part of the program uses the fixed folder.

4. **Overrides, most specific first:**
   - an exact full path for one file (e.g. `INVOICE_TRACKING_DB_PATH=/somewhere/test.db`)
     is used as written (the tests rely on this for temporary databases);
   - `INVOICE_TRACKING_HOME` moves the whole folder (e.g. an empty one to try a first
     launch);
   - otherwise, Application Support.

5. **Checking it.** `invoice-tracking home show` prints the folder and every resolved path
   (never secret values), to confirm the app, the CLI and the launchd job share one
   database.

### What `settings.py` provides

- **`home_dir()`**: `INVOICE_TRACKING_HOME` if set, else
  `~/Library/Application Support/Diverse-learners/Invoice Tracker`.
- **`Settings`**:
  - reads `.env` only from `<home>/.env` (one file, so two copies can't drift apart);
  - resolves relative `db_path`, `config_dir`, `gmail_client_secrets` and `gmail_token`
    **against the home**;
  - lets absolute values and explicit environment variables win, so tests keep working
    unchanged.

  `zapier_bridge_dir` is code, not data, so it resolves against the repo.
- **`logs_dir()`**: `~/Library/Logs/Diverse-learners/Invoice Tracker`.
- **`seed_home(home)`**: creates the folders (`data/`, `config/`, `secrets/`, `run/`). It
  copies the bundled default `rules.yaml` and `matching_rules.yaml`, and the
  `*.example.yaml` files as `invoice_schedules.yaml`, `staff.yaml`, `payment_method.yaml`
  and `notes.yaml`, **only if each file is missing**. It never overwrites. Both the app and
  the CLI call it.
- **`staff.yaml` and `payment_method.yaml` can be edited in the dashboard's Operations tab**
  (built 11 Dec 2026, [OPERATIONS_TAB.md](OPERATIONS_TAB.md), ADR 0019). Each save checks
  the file, backs up the old one to `<home>/config/backup/` and rewrites it with the
  example's header. Hand edits still work; a save is refused if the file changed since the
  tab read it.
- **Changed default rules don't reach an existing home.** Because `seed_home` never
  overwrites, the home keeps the `rules.yaml` and `matching_rules.yaml` it was first given.
  If a code update (or a rebuilt `.app`) changes those files in the project's `config/`,
  the tracker keeps reading the old copies in `<home>/config/`. This applies to the CLI and
  the launchd job too, not only the app. To pick up the new defaults, either:
  - copy the project's file over the one in `<home>/config/` (merge by hand first if you
    edited your copy), or
  - delete the copy in `<home>/config/`, and the next launch or command seeds the new
    default, or
  - **`invoice-tracking home update-rules`** (added Dec 2026; `make update` runs it). It
    replaces each rule file that differs from the project's default, after copying the old
    one to `<home>/config/backup/<name>.<date-time>`. `--check` only lists what would
    change. It never touches `staff.yaml`, `invoice_schedules.yaml`,
    `payment_method.yaml`, `notes.yaml`, `.env` or the database. Any hand edit to the home's rule files is replaced, so make lasting rule
    changes in the project's `config/` instead, on the development Mac.

  A later Settings screen (section 9) could offer this as a "reset to default" action.
- **First launch with no database**: the dashboard already shows placeholder data with a
  warning to run `invoice-tracking run`. Keep that.
- **Moving the current files (one time, explicit)**:
  - `invoice-tracking home show` prints the resolved paths (never secret values).
  - `invoice-tracking home migrate [--from .]`:
    - copies the database using SQLite's backup API (safe even while it's open), then
      checks it with `PRAGMA integrity_check`;
    - copies `config/`, `secrets/` and `.env`;
    - **refuses if the home already has a database**, so it never makes a second one;
    - leaves the originals in place and prints what to do next.
- **launchd job**: the template and `make install-schedule` write logs to
  `~/Library/Logs/Diverse-learners/Invoice Tracker/`. `WorkingDirectory` stays the repo because the Node
  Zapier bridge lives there. The data home comes from the default, so no extra setting is
  needed.

## 5. Launcher and server process

Put the launcher in a new package, `src/invoice_tracking/desktop/`.

- **`resources.py`**: where the app's own files are. `app_script()` (the dashboard page)
  and `defaults_dir()` (the default config) point into `sys._MEIPASS` when frozen and into
  the source tree in development. Never rely on the working directory.
- **`process.py`**: starts, health-checks and stops the server child, with no GUI code, so
  it's tested with fake children.
- **`pages.py`**: the loading, error and "already open" pages.
- **`server.py`** is the child process, started as `--serve --port N`:
  - runs `streamlit.web.bootstrap.run(app.py, …)` with the shared flags below;
  - a daemon thread checks `os.getppid()` every second and calls `os._exit(0)` if the
    parent has gone. This covers a crash or force-quit of the window process.
- **`launcher.py`** is the parent. It runs on the main thread, which Cocoa requires.
  1. Takes an `fcntl.flock` on `<home>/run/desktop.lock`.
     - If the lock is already held, it shows a small "DL Tracker is already open"
       window and exits.
     - Finder already reuses a running `.app`; the lock covers a dev launch alongside it.
  2. Calls `seed_home()`.
  3. Picks a free port by binding `127.0.0.1:0` and reading the port back.
  4. Starts the child, sending its output to the log file:
     - frozen: `sys.executable --serve --port N`;
     - development: `python -m invoice_tracking.desktop --serve --port N`.
  5. Opens the window at once on a loading page (section 6).
  6. A worker thread:
     - polls `http://127.0.0.1:N/_stcore/health` every 100 ms, for up to 30 s, while
       checking the child is alive;
     - when the server is healthy, calls `window.load_url(...)`;
     - if the port turns out to be taken, starts again on a new port (up to 3 times);
     - if the child exits or the 30 s run out, shows the error page (section 6).
  7. If the child dies while the dashboard is open, the window shows the same error page.
     Its **Retry** button restarts the server.
  8. **Shutdown**: send SIGTERM, wait 5 s, then SIGKILL, and log "stopped". It runs once,
     from whichever comes first:
     - the window's `closing` event. It fires for the close button **and for Quit
       (Cmd-Q)**. Quit matters: macOS ends the process right after it, so a `finally`
       block or an `atexit` handler never runs on Quit;
     - the window's `closed` event, and a `finally` after `webview.start`, as backups.

     If the app is killed outright (force-quit, crash), none of these run. The server's
     parent watch then stops it within a second.
- **Entry points**:
  - an `invoice-tracking-desktop` script for the bundle;
  - `invoice-tracking desktop` for development.
- **Shared Streamlit flags**: one `STREAMLIT_FLAGS` constant, used by both the CLI
  `dashboard` and `server.py`:
  - `server.address=127.0.0.1`
  - `server.headless=true` (no browser opens)
  - `server.fileWatcherType=none`
  - `server.runOnSave=false`
  - `global.developmentMode=false`
  - `client.toolbarMode=minimal`
  - `browser.gatherUsageStats=false`
  - `theme.primaryColor=#6D5DF6`
- The dashboard code (`app.py`, `view_model.py`) doesn't change.

## 6. Window and user experience

- **Window**:
  - title "Invoice & Staff Payment Tracker";
  - 1400 × 900, resizable, minimum 1000 × 650;
  - `debug=False`.
- **Loading page**: inline HTML in the dashboard's palette (violet `#6D5DF6`), with the
  title and a spinner. It appears the moment the app opens.
- **Error page**:
  - says plainly that the dashboard couldn't start;
  - shows the log file path;
  - has a **Retry** button, wired through pywebview's `js_api`.
- Closing the window quits the app (normal single-window Mac behaviour).
- The default web browser never opens.
- **Invoices tab: a matrix** (Dec 2026). The dashboard change shows in the app and in
  the browser (`invoice-tracking dashboard`); the installed app shows it after
  `make app` and replacing the copy in Applications (`make update` on the real
  tracker).
  - One row per student (by name; two students with the same name also show their
    family), one column per invoice month, oldest first. The month is the one billed:
    due 1 Nov is the October invoice.
  - **PAID**, green: sent, and the family's e-transfers cover that month (built 9 Dec
    2026, [PAYMENTS.md](PAYMENTS.md) section 6.3).
  - **INVOICED**, yellow: sent, on time or late, not paid in full yet.
  - **TODO**, light red: not sent, due (grace period) or overdue. If a student has
    several due dates billing the same month and any isn't sent, the cell is TODO.
  - Blank: no invoice due for that student that month.
  - **The latest 6 months, from September 2026** (decided Dec 2026;
    `dashboard.matrix_months` and `dashboard.first_month` in `rules.yaml`). Columns
    fill up to 6, then the oldest drops off as each new month arrives. Reconcile keeps
    enough data for that (`reconciliation.lookback_days: 184` always holds 6 monthly due
    dates), but never tracks a due date before `reconciliation.start_on` (1 Sep 2026).
    `first_month` hides invoice months before September 2026 everywhere on the
    dashboard (matrix, table and tiles), so the August invoice (due 1 Sep) isn't shown.
    So: Sep–Nov now, Sep–Dec from 1 Jan, Sep–Jan from 1 Feb, Sep–Feb from 1 Mar, then
    Oct–Mar from 1 Apr. A month that drops off is gone from the tiles and reminders
    too, even if its cells were TODO.
  - **"?" after a cell's word: months unconfirmed** (10 Dec 2026). The cell was
    counted from months the tracker worked out (from the send date, or from the subject
    or other filenames) and its months question is still in the Review queue. Hovering
    explains; the legend shows the entry only while there is one.
  - **"(cash/cheque)" after a student's name** (10 Dec 2026): the family pays by cash
    or cheque (`payment_method.yaml`), so its yellow cells wait for a **Paid** click in
    the Review queue, not an e-transfer.
  - Paid is decided per family and month: every sibling's sent cell turns green
    together. Cash and cheque payments are marked
    **Paid** by hand from the Review queue ([PAYMENTS.md](PAYMENTS.md) section 8).
  - Built in `dashboard/view_model.py` (`InvoiceMatrix`, `invoice_matrix`) and drawn
    as an HTML table in `dashboard/app.py` (`MATRIX_COLOURS`). It replaced the list of
    overdue and due rows; the tiles still count them.
- **Staff pay tab: a matrix** (10 Dec 2026, [PAYMENTS.md](PAYMENTS.md) section 9;
  [ADR 0017](adr/0017-staff-pay-as-a-running-balance.md)).
  - One row per staff member, one column per week (Monday to Sunday), the latest 12
    weeks up to the current one (`dashboard.staff_weeks` in `rules.yaml`). A staff
    member with no lessons in those weeks has no row.
  - Each cell shows what that week's lessons are worth (hours × wage; 50-minute lessons
    charged as 60). **Green** once every lesson that week is paid (payments pay the
    oldest lessons first); uncoloured while some is still unpaid; blank with no
    lessons. With no wage in `staff.yaml`, the cell shows just the hours ("wage not
    set" on hover). Hovering shows the hours and what's unpaid.
  - The **Staff pay owed** tile adds up everyone's unpaid lessons. There are no pay
    periods, due dates or staff reminders.
  - Built in `dashboard/view_model.py` (`StaffMatrix`, `staff_matrix`) and drawn in
    `dashboard/app.py` (`_staff_matrix_html`), with the same colours as the Invoices
    matrix.

## 7. Packaging (PyInstaller)

- **`packaging/diverse_learners_tracking.spec`**: an `onedir` build wrapped in `BUNDLE`, which makes a
  normal `.app`. Include:
  - `collect_all("streamlit")` for data, binaries and hidden imports;
  - `copy_metadata` for Streamlit and any dependency that checks its own version at runtime;
  - `collect_submodules("invoice_tracking")`, because `app.py` is a data file and its
    imports aren't traced;
  - as data files: `dashboard/app.py`, `storage/schema.sql` and the default config files
    used by `seed_home` (into `config_defaults/`);
  - excluded: the CLI and the Gmail and Calendar connectors (the window never uses them),
    `googleapiclient`, `google_auth_oauthlib`, `EventKit`, `pytest`, `mypy`, `ruff`;
  - `target_arch="arm64"`;
  - the icon `packaging/icon.icns` if present (a placeholder is fine until a real one
    exists).
- **Info.plist**:
  - `CFBundleName` and `CFBundleDisplayName` "DL Tracker": the short name people see in the
    menu bar and Dock (Apple suggests 15 characters or fewer). The full name, "Diverse
    Learners Tracking", stays the `.app` file name in Finder;
  - `CFBundleIdentifier` `com.diverselearners.tracking`;
  - the app's name is separate from the data home and logs folders, which keep
    `Diverse-learners/Invoice Tracker` so existing data doesn't have to move;
  - `NSHighResolutionCapable`;
  - `LSMinimumSystemVersion` 13.0;
  - no Terminal window (`console=False`).
- **`pyproject.toml`**: a `desktop` extra with pinned `pywebview`, `pyinstaller` and
  `pyinstaller-hooks-contrib`. PyInstaller only builds the app; it isn't bundled into it.
- **Architecture**: arm64 only. This Mac is Apple Silicon. A universal2 build would need
  universal wheels for every compiled dependency (pyarrow, numpy, …): not worth it unless an
  Intel Mac needs the app.

## 8. Build

`make app` runs `scripts/build_macos_app.sh`, which uses `set -euo pipefail` and reports
errors clearly. It needs Apple's Command Line Tools (`xcode-select --install`, once):
PyInstaller uses their `lipo` and `install_name_tool`, and `make` itself comes with them.
Without them the script stops at the start and says so. In order, it:

1. creates a fresh `.venv-build`, separate from the dev environment, so the bundle has no
   dev tools;
2. installs `.[dashboard,desktop]`, held to the package versions in `.venv` (the ones the
   tests ran against);
3. runs PyInstaller with the spec file;
4. ad-hoc signs the result: `codesign --force --deep -s -`, then verifies the signature;
5. runs the built app's `--self-test` in an empty temporary data home and folder:
   1. renders the dashboard page once, with no window. The health check alone doesn't run
      the page, so a module or file missing from the bundle would otherwise only show
      when the window opens;
   2. starts the server headless, checks `/_stcore/health`, stops it;
6. outputs `dist/Diverse Learners Tracking.app` and its size.

**Distribution to other Macs**: section 12. Until the app is signed with a Developer ID
and notarized, another Mac's Gatekeeper blocks it.

## 9. Ready for settings in the interface (design now, build later)

These rules apply now so that a Settings tab can be added later without moving files.

- **One module reads and writes config.** All reads, and every future write, go through
  `settings.py`. Add later a `ConfigStore` with `save_rules`, `save_invoice_schedules` and
  `save_staff`. Each one:
  - validates with the existing models (`LatenessRules`, …) before writing, so the
    interface can't save an invalid file;
  - writes atomically (temp file, then `os.replace`), so the launchd job never reads half a
    file;
  - keeps a `.bak` of the previous version;
  - calls `get_settings.cache_clear()`.

  `load_config` is already uncached, so reconcile uses new rules at once.
- **The files stay the source of truth.** The app, the CLI and the launchd job read the
  same files in the data home, so a change made in the interface applies everywhere.
- **`.env` holds secrets only.** When the Settings tab is built, preferences a user might
  change (`manager_email`, `dry_run`, `calendar_names`) move to `config/app.yaml`. Secrets
  could later move to the macOS Keychain.
- **The Settings tab** is a dashboard tab whose forms are built from the same models and
  save through `ConfigStore`.
- **Calendar later**: macOS grants calendar access to the app itself. Moving the calendar
  connector into the app then needs `NSCalendarsFullAccessUsageDescription` in Info.plist,
  and EventKit no longer excluded from the build.

## 10. Tests

**Automated** (pytest, no window):

- **Home resolution**:
  - `INVOICE_TRACKING_HOME` override;
  - relative paths resolve against the home;
  - absolute paths and environment variables win.
- **`seed_home`**:
  - creates missing files;
  - never overwrites existing ones.
- **`home migrate`**:
  - copies the database intact (integrity check passes);
  - refuses when the home already has a database;
  - leaves the originals in place.
- **Launcher lifecycle**, with a fake child process:
  - waits for health;
  - shows the error page on timeout;
  - retries with a new port;
  - shows the error page and restarts when the child dies;
  - sends SIGKILL after the 5 s grace period;
  - Quit, the close button and the end of `webview.start` together stop the server and
    log "stopped" exactly once.
- The child exits when its parent dies.
- The free-port picker returns a loopback port.
- The self-test fails when the page doesn't render, and the spec bundles every default
  config file `seed_home` needs.

**Manual**, on the built `.app`:

1. It opens from Finder: the window appears at once, then the dashboard. No Terminal and
   no browser open.
2. All four tabs work: Review queue, Invoices, Staff pay, Operations.
3. A review decision saves and reconcile updates the Invoices tab.
4. After `invoice-tracking sync` in Terminal, the open dashboard refreshes within 60 s.
5. It uses the database in the data home (`invoice-tracking home show`), and the data is
   still there after quitting and reopening.
6. After closing the window or quitting, `pgrep -fl "Diverse Learners Tracking"` finds
   nothing, and `desktop.log` ends with "stopped". After a force-quit, the server is gone
   within a second (no "stopped" line: nothing runs on a force-quit).
7. With an empty `INVOICE_TRACKING_HOME`, first launch seeds config and shows placeholder
   data.
8. Opening the app again while it's open brings back the same window, with no second server.
9. It works on a Mac account without the dev Python environment.

## 11. Deliverables

- [x] `settings.py` changes: data home, `seed_home`, logs folder.
- [x] CLI commands `home show` and `home migrate`; the shared `STREAMLIT_FLAGS`.
- [x] `src/invoice_tracking/desktop/`: `launcher.py`, `server.py`, `process.py`,
      `pages.py`, `resources.py`, and the entry points.
- [x] `packaging/diverse_learners_tracking.spec`, `packaging/entry.py`, and
      `packaging/README.md` (how to add an icon; none yet, so the default one shows).
- [x] `scripts/build_macos_app.sh` and `make app`.
- [x] The `desktop` extra in `pyproject.toml`.
- [x] Updated launchd template and Makefile.
- [x] Docs: this file (section 0: build, launch, update, troubleshoot), README (data home,
      `home migrate`, the app), `.env.example`, and a checklist to-do for the Settings tab.
- [x] Tests from section 10.
- [ ] The manual checks in section 10 on the built app: the build, self-test, launch,
      the DL Tracker name and Quit were checked in Dec 2026; the window itself and a
      review decision saving are for the user to confirm.

While the app was first built (Dec 2026), the dashboard and business logic were left
unchanged (`app.py`, `view_model.py`), so the app only wrapped the existing dashboard.
Dashboard features added since (the matrices, payments, new review cards) show in the
app after `make app`, or `make update` on the real tracker (section 12.4).

## 12. A second Mac: the real tracker on another computer

**Decided (Dec 2026):** another Mac becomes the **real tracker** for the same business.
This Mac stays as the **development Mac**, where new features are built. When a feature is
ready, it goes to GitHub, and the other Mac picks it up with `make update`. Not set up yet:
12.3 is the setup, 12.4 the update routine, 12.5 what's left to do.

### 12.1 The options considered, and why this one

Each Mac has its own data home and its own SQLite database. Nothing is shared between
computers. Also, **the app only shows the data**: sync and remind run from the CLI and the
launchd job, which need this project folder, Python and Node on that Mac.

| Case | What it means | Outcome |
|---|---|---|
| **A. A separate tracker** | Another Mac runs its own copy of the full setup: CLI, Node bridge, launchd job and app, with its own data home. | **Chosen**, for the same business, with that Mac as the real tracker (12.2). |
| **B. One shared tracker, edited from both Macs** | Both people see the same data and can both save changes, such as review decisions. | **Set aside** (below). |
| **C. A hand-over** | The tracker moves to a new Mac with its data, and the old one stops. | Not needed: the other Mac starts with a new database built from the sources, and this Mac keeps its data as a test copy (12.3). |

**Why case B was set aside.** For both Macs to edit the same data, the data has to be in one
place they can both reach. The requirement was that the other Mac can make changes **even
when this Mac is off**, and that the solution is **free**:

- *A read-only copy for the other Mac, on a schedule:* their changes can't be saved.
- *The dashboard served from this Mac to the other one* (for example over a private
  network such as Tailscale): stops working when this Mac is off.
- *The dashboard as a website on an always-on server* (anyone signs in from a browser):
  free hosts don't keep files across restarts, so it would also need a hosted database,
  plus Google sign-in, plus moving Calendar from the Mac's Calendar app to Google Calendar
  or a feed. Truly free servers (Oracle Cloud Always Free, Google Cloud's e2-micro) need a
  credit card and looking after a Linux server.
- *The app on both Macs, with a free hosted Postgres database* (Neon or Supabase): the
  closest fit. It needs a Postgres storage adapter behind `ports/repository.py`, a lock so
  two Macs never sync at once, and the data stored with that provider. Nothing syncs when
  both Macs are off. Free-tier limits change often: check them before building.

If shared editing is needed later, the last option is the one to revisit, recorded in an
ADR first.

**Rules that follow from the chosen setup:**

- **Only the real tracker sends reminders.** Each database remembers only its own sent
  reminders. If both Macs ran `remind --live` (or the launchd job) for the same mailbox,
  the manager would get every reminder twice. On the development Mac: no launchd job
  (`make uninstall-schedule` if it was installed), and `remind` stays a dry run.
- **Review decisions that count are made on the real tracker.** The development Mac's
  database is a test copy. Decisions made there never reach the other Mac, and the data
  isn't moved across, so earlier decisions are made again there (12.3, step 7).
- **Code changes are made only on the development Mac.** The real tracker never edits
  the project folder. `make update` stops if it finds local changes, so an update never
  overwrites or merges anything.
- **Lasting rule changes go in the project's `config/`**, not in a data home. `make
  update` replaces the home's `rules.yaml` and `matching_rules.yaml` with the project's
  (keeping a backup).
- **Don't share the database through iCloud Drive, Dropbox or a network folder.** SQLite
  with WAL can be corrupted when a sync service copies the files while it's open.

### 12.2 How the two Macs fit together

```
Development Mac (this one)        GitHub                  Real tracker (other Mac)
code: edited, tested     ── git push ──▶  repo  ── make update ──▶  code: pulled, never edited
data home: a test copy                                     data home: the real data
no reminders (dry run)                                     launchd job: sync + reminders
```

- **Code** moves only through GitHub.
- **Data** (database, `.env`, Gmail sign-in, staff and schedules) stays in each Mac's data
  home. Neither `git` nor `make update` touches it, except the two rule files.
- **Database changes travel with the code.** A feature that changes the database layout
  bumps `SCHEMA_VERSION` and adds a step in `storage/db.py`. The real tracker's database is
  upgraded on its first use after the update, keeping every row.

**Building the app on the other Mac** (rather than sending it): `make update` builds it
there, so there's no Apple account to pay for and nothing for Gatekeeper to block. The
other Mac must be Apple Silicon (M1 or later) on macOS 13 or later, because the build is
arm64 only.

Other ways to get the app there, if building on that Mac stops being practical:

| Option | How | Trade-off |
|---|---|---|
| **Send the app built here** | Zip `dist/Diverse Learners Tracking.app` and send it (AirDrop keeps it simplest). On their Mac: open it, then allow it in System Settings → Privacy & Security → **Open Anyway**. | Gatekeeper blocks it until they allow it, and again after every update, because it's signed only for this Mac. The CLI and launchd job still need the project folder there. |
| **Sign and notarize it** | Join the Apple Developer Program, then extend `scripts/build_macos_app.sh`, see below. | Opens on any Mac with no warnings. Needs a paid Apple account and more build steps. |

What notarizing adds to the build:

1. A **Developer ID Application** certificate in the Keychain. The build signs with it
   instead of `-` (ad hoc).
2. The **hardened runtime**: `codesign --options runtime`, with an entitlements file. The
   embedded Python needs `com.apple.security.cs.allow-unsigned-executable-memory` and
   `com.apple.security.cs.disable-library-validation`. Add
   `NSCalendarsFullAccessUsageDescription` if Calendar has moved into the app (section 9).
3. **Notarization**: `xcrun notarytool submit … --wait` with an app-specific password or
   an API key kept in the Keychain, never in the repo.
4. **Stapling**: `xcrun stapler staple`, so it opens without a network check.
5. A **`.dmg`** (or `.zip`) to send, built from the stapled app.
6. The self-test runs on the signed app, as now. Then a check: `spctl --assess --type
   execute` must say "accepted".

### 12.3 Setting up the real tracker (once)

On the **other Mac**, unless a step says otherwise:

1. **Tools**: Apple's Command Line Tools (`xcode-select --install`), Python 3.11 and Node 20+
   (`brew install python@3.11 node`).
2. **The code**: clone the GitHub repo
   (`git clone https://github.com/andrea-fung/diverse_learners_tracker.git`). If the repo is
   private, that Mac needs a GitHub login with access to it. Then, in the project folder:
   `make install`, `make bridge-install`, `make app`, and drag the app from `dist` into
   Applications. From then on, `make update` does all of this.
3. **Its own settings**, in its data home
   (`~/Library/Application Support/Diverse-learners/Invoice Tracker/`, created the first time
   the app opens or any `invoice-tracking` command runs; `home show` prints where):
   - `.env`: start from `.env.example` and fill it in: the Zapier client ID and secret,
     the table IDs, the manager's email and the calendar names. The values are the same as
     this Mac's; type or paste them on that Mac, never send them by email or chat.
   - `secrets/gmail_client_secret.json`: the same Google OAuth client file as this Mac's.
     Bring it across by AirDrop or a USB drive.
   - `config/staff.yaml`, `config/invoice_schedules.yaml` and
     `config/payment_method.yaml`: the real lists, replacing the fictional ones. Copying
     this Mac's three files across is the simplest. `staff.yaml` holds the wages and the
     owner's name (`owner_names`); `payment_method.yaml` lists the families who pay by
     cash or cheque. Without it, no "Cash/cheque payment" cards appear on that Mac, and
     those families' months stay yellow. `invoice-tracking config-check` then says how
     many cash/cheque families are listed. After setup, both files can be changed in the
     dashboard's Operations tab.
   - `config/notes.yaml`: `developer_email`, the developer's own Gmail address, for the
     Operations tab's notepad ([OPERATIONS_TAB.md](OPERATIONS_TAB.md) section 5).
4. **Gmail**: `invoice-tracking auth gmail`, signed in as the business mailbox (the same
   one this Mac uses). Then `invoice-tracking auth test-email`. If the Google consent
   screen is in Testing mode, the mailbox must be a test user (it already is), and Google
   ends the sign-in after 7 days, so publish the consent screen (In production) for a
   sign-in that lasts.

   **Notes for the developer** (optional): with `developer_email` set in `notes.yaml`,
   the developer runs `invoice-tracking auth gmail-notes` on that Mac and signs in with
   **their own** Google account (it can only send to that address, and can't read mail;
   ADR 0020). Then `invoice-tracking auth test-notes`. If the consent screen is in Testing
   mode, add the developer's address as a test user first. `config-check` says whether
   notes are set up.
5. **Calendar** (the TutorBird lessons, [PAYMENTS.md](PAYMENTS.md) section 5.3): add the
   Google account in System Settings → Internet Accounts with Calendars on, tick the
   lessons calendar in the Calendar app, and put its name in `.env`
   (`INVOICE_TRACKING_CALENDAR_NAMES`; empty means the sync skips the calendar). Then run
   `invoice-tracking lessons --days 30` **in Terminal.app** and allow **Full Calendar
   Access** when macOS asks (the only kind that can read events; the tracker never
   changes the calendar). It shows each staff member's lessons and hours.
6. **First run, with a new database**: `invoice-tracking home show`,
   `invoice-tracking config-check`, then one dry run (`invoice-tracking run`). The data is
   not moved from this Mac (decided Dec 2026), so this run builds the database from the
   sources: every record in the Zapier Tables, and Gmail from 186 days back (`lookback_days`
   plus `early_days`). Then open the
   app. The manual checks in section 10 apply.
7. **Decide the review items again** on the other Mac. Review decisions made on this Mac,
   and the addresses it remembers, stay in this Mac's database. Until they're decided
   there, the other Mac's dashboard can show invoices as not sent that this Mac counts as
   sent.
8. **Schedule** (the launchd job), on the other Mac only. It's the one Mac that sends
   reminders. The launchd job isn't installed on the development Mac (checked Dec 2026),
   so there's nothing to remove here.
   1. **Install it**: `make install-schedule` from the project folder. It runs
      `invoice-tracking run` (sync → reconcile → remind) every day, from the project's
      `.venv`, so `make update` changes what it runs without reinstalling it. The first
      run is a day after installing (`RunAtLoad` is off). If the Mac is asleep at that
      moment, the job runs when it wakes.
   2. **Check it's loaded**: `launchctl print gui/$(id -u)/com.invoicetracking.run | head`
      shows the job. "Could not find service" means it isn't installed.
   3. **Try it now, without waiting a day**:
      `launchctl kickstart gui/$(id -u)/com.invoicetracking.run`, then read
      `~/Library/Logs/Diverse-learners/Invoice Tracker/run.out.log` and `run.err.log`.
      This is the real test of **Calendar access**. The job runs without Terminal, so the
      permission granted to Terminal in step 5 doesn't cover it. If `run.err.log` shows
      calendar access was refused, allow the project's Python in System Settings →
      Privacy & Security → Calendars (Full Calendar Access), then kickstart again.
      Until then the sync report shows a calendar error each run; everything else (Gmail,
      TutorBird, reminders) still runs, and a calendar failure doesn't make the next run
      re-read old email.
   4. **Turn on real reminders** only once the dry runs look right: add
      `INVOICE_TRACKING_DRY_RUN=false` to that Mac's `.env`. Until then every run, by hand
      or scheduled, only says what it would send. Reminder emails go out once a month,
      on the 8th (or the first run after it; ADR 0021), so the first real one is on the
      next 8th. `invoice-tracking remind` sends any overdue reminders at once. Check the first one in the logs, and with the manager.
   5. **To stop it**: `make uninstall-schedule`. Do this before the tracker moves to a
      different Mac, so only one Mac ever sends reminders.

   Not yet tested end to end (Dec 2026): the job has never been installed, and no test
   covers the template or `make install-schedule`. Steps 3 and 4 are that check.
9. **This Mac becomes the development Mac**: keep its data home as a test copy, with no
   launchd job, and leave `INVOICE_TRACKING_DRY_RUN` on (the default), so `remind` never
   sends. Syncing here is fine: it only reads TutorBird and Gmail.

### 12.4 Releasing a feature to the real tracker

**On the development Mac:**

1. Build and try the feature (`make desktop`, a dry run).
2. `make check`: tests, lint and type checks must pass.
3. Commit and push to GitHub. Optionally tag a version (`git tag v1.1 && git push --tags`),
   so the other Mac shows exactly which version it's on.

**On the real tracker's Mac:**

1. Quit DL Tracker. Optionally copy the `Invoice Tracker` data home somewhere safe first.
2. In Terminal, from the project folder: **`make update`**.

`make update` (`scripts/update_tracker.sh`) runs these steps and stops at the first problem,
saying what to do:

| Step | What it does | If it stops here |
|---|---|---|
| 1. Checks | DL Tracker must be closed, and the project folder must have no local edits. | Nothing changed. Quit the app, or undo the edits (`git restore <file>`). |
| 2. Latest code | `git pull --ff-only`, then lists the changes since the last update. | Nothing changed. |
| 3. Packages | `make install`, and `make bridge-install` when the bridge's packages changed. | The installed app still works on the previous version. |
| 4. Build | `make app`: a fresh build, signed and self-tested. | The app in Applications was not changed. |
| 5. Install | The new app replaces the one in Applications. The Dock icon keeps working. | Run `make update` again. |
| 6. Rules and config | `invoice-tracking home update-rules` (with backups in `config/backup/`), then `config-check`. Then opens the app. | Fix what `config-check` names, then run it again. |

The launchd job uses the project's `.venv`, so it runs the new code from its next run.
Nothing in the data home is touched except the two rule files.

### 12.5 Deliverables

- [x] The decision on whose data, and why shared editing was set aside (12.1).
- [x] `make update` (`scripts/update_tracker.sh`) for the real tracker's Mac.
- [x] `invoice-tracking home update-rules`, with backups and `--check`.
- [ ] The other Mac set up following 12.3 (its own new database), review items decided
      there, and checked with section 10's manual list.
- [ ] One release done end to end (12.4), to confirm `make update` on the other Mac.
- [ ] A short setup guide for the person using the other Mac, following 12.3 and 12.4,
      with no secrets in it.
- [ ] Later, only if needed: shared editing from both Macs (12.1, hosted database), as an
      ADR first; Developer ID signing and notarization (12.2).
