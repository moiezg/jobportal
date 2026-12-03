"""CLI: `python -m app.refresh [--force]` fetches all sources once (handy for cron)."""
from __future__ import annotations

import sys

from .config import get_settings
from .db import init_db
from .pipeline import refresh_all


def main() -> int:
    settings = get_settings()
    init_db(settings)
    summary = refresh_all(settings, force="--force" in sys.argv)
    for name, info in summary.items():
        print(f"{info['label']:<16} {info['status']:<8} "
              f"{info.get('detail') or 'kept ' + str(info.get('kept')) + ', fits ' + str(info.get('fits')) + ', closed ' + str(info.get('closed', 0))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
