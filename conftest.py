"""Make the plugin importable as ``astrbot_plugin_opencode_provider`` in tests.

AstrBot loads plugins by directory path, so the repository itself is the package
only when its parent directory is on ``sys.path``.  This works both for a clone
named ``astrbot_plugin_opencode_provider`` and for the CI checkout layout.
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
if str(_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(_ROOT.parent))
