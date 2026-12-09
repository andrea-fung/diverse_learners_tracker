#!/usr/bin/env bash
# Update this Mac's tracker to the latest code on GitHub (docs/DESKTOP_APP.md section 12).
# Run with `make update` from the project folder, on the Mac that runs the real tracker.
# Steps:
#   1. checks: DL Tracker is closed, and the project folder has no local changes;
#   2. git pull (fast-forward only: never merges or overwrites anything);
#   3. make install, and make bridge-install when the Zapier bridge's packages changed;
#   4. make app (fresh build, signed, self-tested);
#   5. the new app replaces the one in /Applications (the Dock icon keeps working);
#   6. the new default rules into the data home (`home update-rules`, with backups),
#      then `config-check`.
# The data home (database, .env, Gmail login, staff and schedules) is never touched,
# except the two rule files in step 6. The database upgrades itself on first use.
set -euo pipefail

cd "$(dirname "$0")/.."

APP_NAME="Diverse Learners Tracking"
BUILT="dist/$APP_NAME.app"
INSTALLED="/Applications/$APP_NAME.app"
CLI=".venv/bin/invoice-tracking"
BRIDGE="bridges/zapier_tables"

step() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nupdate stopped: %s\n' "$*" >&2; exit 1; }

step "1/6 Checks"
if pgrep -f "$APP_NAME.app/Contents/MacOS/" >/dev/null; then
  fail "DL Tracker is open. Quit it (Cmd-Q), then run \`make update\` again"
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  git status --short --untracked-files=no
  fail "the project folder has local changes (above). This Mac only runs the tracker: \
changes belong on the development Mac. Undo them with \`git restore <file>\`, then try again"
fi

step "2/6 Getting the latest code"
BEFORE="$(git rev-parse HEAD)"
git pull --ff-only || fail "git pull (nothing was changed)"
AFTER="$(git rev-parse HEAD)"
if [[ "$BEFORE" == "$AFTER" ]]; then
  echo "Already on the latest code ($(git describe --tags --always)). Rebuilding anyway."
else
  echo "Changes since the last update:"
  git log --oneline "$BEFORE..$AFTER"
fi

step "3/6 Installing the packages"
make install || fail "make install"
if [[ ! -d "$BRIDGE/node_modules" ]] \
  || ! git diff --quiet "$BEFORE" "$AFTER" -- "$BRIDGE/package.json" "$BRIDGE/package-lock.json"; then
  make bridge-install || fail "make bridge-install"
else
  echo "Zapier bridge unchanged."
fi

step "4/6 Building the app"
make app || fail "make app (the app in Applications was not changed)"

step "5/6 Replacing the app in Applications"
if [[ -d "$INSTALLED" ]]; then
  rm -rf "$INSTALLED"
fi
ditto "$BUILT" "$INSTALLED" || fail "copying the app into Applications"
echo "Installed $INSTALLED"

step "6/6 Default rules and config check"
"$CLI" home update-rules || fail "home update-rules"
"$CLI" config-check || fail "config-check: fix the file it names, then run \`make update\` again"

printf '\nUpdated to %s. Opening DL Tracker.\n' "$(git describe --tags --always)"
open "$INSTALLED"
