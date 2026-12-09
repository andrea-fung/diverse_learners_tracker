#!/usr/bin/env bash
# Build "dist/Diverse Learners Tracking.app" (docs/DESKTOP_APP.md section 8).
# Run with `make app`. Steps:
#   1. a fresh build environment (.venv-build), separate from .venv, so no dev tools are
#      bundled; package versions match .venv's (the ones the tests ran against);
#   2. install the package with the dashboard and desktop extras;
#   3. PyInstaller with packaging/diverse_learners_tracking.spec;
#   4. ad-hoc code signing (this Mac only; see section 8 for other Macs);
#   5. the built app's --self-test, in an empty temporary data home (never the real one).
set -euo pipefail

cd "$(dirname "$0")/.."

APP_NAME="Diverse Learners Tracking"
APP="dist/$APP_NAME.app"
BUILD_VENV=".venv-build"
DEV_VENV=".venv"
PYTHON="${PYTHON:-python3.11}"

step() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nbuild failed: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || fail "the app builds on macOS only"
[[ "$(uname -m)" == "arm64" ]] || fail "the app builds for Apple Silicon (arm64) only"
command -v "$PYTHON" >/dev/null || fail "$PYTHON not found (set PYTHON=/path/to/python3.11)"
# PyInstaller calls Apple's lipo and install_name_tool, which come with the Command Line
# Tools. Without them every library fails late in the build, so check first.
xcrun --find install_name_tool >/dev/null 2>&1 \
  || fail "Apple's Command Line Tools are missing: run \`xcode-select --install\`, then try again"

step "1/5 Fresh build environment ($BUILD_VENV)"
rm -rf "$BUILD_VENV"
"$PYTHON" -m venv "$BUILD_VENV"
"$BUILD_VENV/bin/python" -m pip install --quiet --upgrade pip

step "2/5 Installing the app's packages"
mkdir -p build
CONSTRAINTS=()
if [[ -x "$DEV_VENV/bin/python" ]]; then
  # Same versions as the development environment, so the app runs what the tests ran.
  "$DEV_VENV/bin/python" -m pip freeze --exclude-editable > build/constraints.txt
  CONSTRAINTS=(--constraint build/constraints.txt)
  echo "using the package versions from $DEV_VENV"
fi
"$BUILD_VENV/bin/python" -m pip install --quiet "${CONSTRAINTS[@]}" ".[dashboard,desktop]" \
  || fail "installing the packages"

step "3/5 Building $APP"
rm -rf "$APP" "dist/$APP_NAME"
"$BUILD_VENV/bin/pyinstaller" --noconfirm --clean --log-level WARN \
  --distpath dist --workpath build/pyinstaller \
  packaging/diverse_learners_tracking.spec \
  || fail "PyInstaller"
[[ -d "$APP" ]] || fail "PyInstaller finished but $APP is missing"

step "4/5 Signing (ad hoc, this Mac only)"
codesign --force --deep --sign - "$APP" || fail "codesign"
codesign --verify --deep --strict "$APP" || fail "the signature didn't verify"

step "5/5 Self-test in an empty temporary data home"
TEST_HOME="$(mktemp -d)"
trap 'rm -rf "$TEST_HOME"' EXIT
APP_EXE="$PWD/$APP/Contents/MacOS/$APP_NAME"
# Run from the empty folder too, so nothing in the project folder is picked up.
(cd "$TEST_HOME" && INVOICE_TRACKING_HOME="$TEST_HOME/home" "$APP_EXE" --self-test) \
  || fail "the built app's self-test (see the message above)"

printf '\nBuilt: %s (%s)\n' "$PWD/$APP" "$(du -sh "$APP" | cut -f1)"
echo "Open it with: open \"$APP\", or drag it into Applications."
