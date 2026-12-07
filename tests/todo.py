"""Marker for placeholder tests of stubs that a later task must implement.

``@todo`` expects ``NotImplementedError``. ``xfail_strict`` is on, so once the stub
is implemented the test XPASSes and *fails*, forcing whoever implements it to
replace the placeholder with a real test.
"""

from __future__ import annotations

import pytest

todo = pytest.mark.xfail(
    raises=NotImplementedError,
    strict=True,
    reason="stub: implement in a later task, then replace this placeholder test",
)
