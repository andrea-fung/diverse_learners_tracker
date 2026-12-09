"""Check the developer's real (gitignored) config when it exists.

The rest of the suite uses the fictional ``config/*.example.yaml`` files. This test
loads the real ``staff.yaml`` and ``invoice_schedules.yaml`` from the data home's
``config/`` (where the tracker reads them) so a typo there shows up in ``make test``.
It is skipped on machines without them (fresh clones, CI), and on failure it reports
no file contents, because those files hold real names.
"""

from __future__ import annotations

import pytest

from invoice_tracking.settings import ConfigError, Settings, default_home_dir, load_config

#: The real data home, not the per-test one the suite's fixture points the settings at.
REAL_CONFIG_DIR = default_home_dir() / "config"
PERSONAL_FILES = ("staff.yaml", "invoice_schedules.yaml")


@pytest.mark.skipif(
    not all((REAL_CONFIG_DIR / name).exists() for name in PERSONAL_FILES),
    reason="no local personal config (copy the .example files to create it)",
)
def test_local_personal_config_is_valid() -> None:
    settings = Settings(_env_file=None, config_dir=REAL_CONFIG_DIR)
    try:
        config = load_config(settings)
        roster = config.staff_roster()
        config.invoice_schedules()
    except (ConfigError, ValueError):
        # Hide the detail: validation errors can echo real names.
        pytest.fail(
            "the data home's staff.yaml or invoice_schedules.yaml is invalid; "
            "run `invoice-tracking config-check` for details",
            pytrace=False,
        )
    assert roster, "the data home's staff.yaml lists no staff"
