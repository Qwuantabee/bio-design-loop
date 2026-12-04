"""Pytest configuration making both `src/` and the repo root importable.

`src/` must be on the path so the package imports without installation. The repo
root must ALSO be on the path because the tests import `scripts.generate_benchmark_data`
as a package. pytest's default `prepend` import mode inserts the first directory above
a test file that lacks an `__init__.py`, which here is `tests/` itself — so the repo
root is never added automatically and `import scripts` fails in a clean checkout even
though it works locally when the repo root happens to be the working directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"

for path in (SRC_DIR, REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
