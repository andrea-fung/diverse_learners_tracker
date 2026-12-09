.DEFAULT_GOAL := help
SHELL := /bin/bash

VENV        ?= .venv
PY          := $(VENV)/bin/python
BIN         := $(VENV)/bin
CLI         := $(BIN)/invoice-tracking
REPO        := $(CURDIR)
PLIST_NAME  := com.invoicetracking.run
PLIST_SRC   := scheduling/$(PLIST_NAME).plist.template
PLIST_DST   := $(HOME)/Library/LaunchAgents/$(PLIST_NAME).plist
LOGS_DIR    := $(HOME)/Library/Logs/Diverse-learners/Invoice Tracker

.PHONY: help venv install precommit-install lint format typecheck test cov check precommit \
        init-db config-check sync reconcile remind run dashboard desktop app update \
        bridge-install install-schedule uninstall-schedule clean

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- setup
$(PY):
	python3.11 -m venv $(VENV)
	$(PY) -m pip install --upgrade pip

venv: $(PY) ## Create the virtualenv

install: $(PY) ## Install the package with all extras + dev tools (editable)
	$(PY) -m pip install -e ".[dev,dashboard,desktop,gmail,calendar]"

precommit-install: ## Install git pre-commit hooks
	$(BIN)/pre-commit install

bridge-install: ## Install the Node bridge for Zapier Tables (needs Node 20+)
	cd bridges/zapier_tables && npm ci || npm install

# ---------------------------------------------------------------- quality
lint: ## ruff lint + format check
	$(BIN)/ruff check src tests
	$(BIN)/ruff format --check src tests

format: ## ruff autofix + format
	$(BIN)/ruff check --fix src tests
	$(BIN)/ruff format src tests

typecheck: ## mypy --strict
	$(BIN)/mypy

test: ## Run the test suite
	$(BIN)/pytest

cov: ## Tests with coverage report
	$(BIN)/pytest --cov --cov-report=term-missing

check: lint typecheck test ## Everything CI should run

precommit: ## Run all pre-commit hooks on all files
	$(BIN)/pre-commit run --all-files

# ---------------------------------------------------------------- stages
init-db: ## Create/upgrade the SQLite schema
	$(CLI) init-db

config-check: ## Validate .env and config/*.yaml
	$(CLI) config-check

sync: ## Pull TutorBird, Gmail and Calendar into the store
	$(CLI) sync

reconcile: ## Compute findings
	$(CLI) reconcile

remind: ## Reminders (dry run unless INVOICE_TRACKING_DRY_RUN=false)
	$(CLI) remind

run: ## sync -> reconcile -> remind
	$(CLI) run

dashboard: ## Open the dashboard at http://127.0.0.1:8501
	$(CLI) dashboard

desktop: ## Open the dashboard in its own window (from the source)
	$(CLI) desktop

app: ## Build dist/Diverse Learners Tracking.app (clean env, signed, self-tested)
	scripts/build_macos_app.sh

update: ## On the real tracker's Mac: pull, reinstall, rebuild and install the app, update rules
	scripts/update_tracker.sh

# ---------------------------------------------------------------- scheduling (macOS launchd)
install-schedule: ## Install the LaunchAgent that runs `run` every 5 days
	@mkdir -p "$(HOME)/Library/LaunchAgents" "$(LOGS_DIR)"
	sed -e 's#{{CLI}}#$(abspath $(CLI))#g' -e 's#{{REPO}}#$(REPO)#g' \
		-e 's#{{LOGS}}#$(LOGS_DIR)#g' $(PLIST_SRC) > $(PLIST_DST)
	launchctl bootstrap gui/$$(id -u) $(PLIST_DST)
	@echo "Installed $(PLIST_DST). Logs: $(LOGS_DIR)/"

uninstall-schedule: ## Remove the LaunchAgent
	-launchctl bootout gui/$$(id -u) $(PLIST_DST)
	rm -f $(PLIST_DST)

# ---------------------------------------------------------------- housekeeping
clean: ## Remove caches and build artefacts (keeps .venv and data/)
	rm -rf .venv-build .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov build dist *.egg-info
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
