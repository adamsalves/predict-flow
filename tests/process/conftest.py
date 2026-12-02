"""Bootstrap for the process-lint tests: make the repo scripts importable.

The lints live in `scripts/` (stdlib-only, run by pre-commit and CI); this
conftest puts that directory on `sys.path` for the tests below only.
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
