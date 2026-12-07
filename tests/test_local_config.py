"""Check the developer's real (gitignored) config when it exists.

The rest of the suite uses the fictional ``config/*.example.yaml`` files. This test
loads the real ``config/staff.yaml`` and ``config/invoice_schedules.yaml`` so a typo
there shows up in ``make test``. It is skipped on machines without them (fresh
clones, CI), and on failure it reports no file contents, because those files hold
real names.
"""

from __future__ import annotations

import pytest

from invoice_tracking.settings import ConfigError, Settings, load_config
from tests.fakes.fixtures import REPO_ROOT

REAL_CONFIG_DIR = REPO_ROOT / "config"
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
            "config/staff.yaml or config/invoice_schedules.yaml is invalid; "
            "run `invoice-tracking config-check` for details",
            pytrace=False,
        )
    assert roster, "config/staff.yaml lists no staff"
