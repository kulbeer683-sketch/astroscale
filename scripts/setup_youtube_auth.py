#!/usr/bin/env python3
"""YouTube OAuth setup — thin wrapper around connect_channel.

Run it exactly like the connect script:

    python scripts/setup_youtube_auth.py
    python scripts/setup_youtube_auth.py --check

All OAuth logic lives in scripts/connect_channel.py; this module only
imports it and calls its main() so the flow is defined in one place.
It works standalone from any working directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make the sibling module importable no matter where this is run from.
_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
for _path in (str(_HERE), str(_REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import connect_channel  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    """Delegate to connect_channel.main() and return its exit code."""
    return connect_channel.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
