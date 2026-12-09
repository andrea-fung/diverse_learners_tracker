"""PyInstaller's entry script for the desktop app (docs/DESKTOP_APP.md section 7).

A plain script, not a module in the package, because PyInstaller runs its entry point as
``__main__``. Everything else lives in ``invoice_tracking.desktop``.
"""

import sys

from invoice_tracking.desktop.__main__ import main

sys.exit(main())
