from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from common import report


def load_env_file(path: str | Path) -> None:
    path = Path(path)
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def configure_project() -> Path:
    """Load settings from the working directory before parsing source options."""
    root = Path.cwd()
    load_env_file(root / ".env")
    return root


def configured_data_root(variable: str) -> str:
    return os.getenv(variable) or os.getenv("DATA") or "data"


def parse_dated_args(parser: argparse.ArgumentParser) -> argparse.Namespace:
    args = parser.parse_args()
    if args.date is None:
        zone = ZoneInfo(os.getenv("DATABASE_MAINTENANCE_TIMEZONE", "Asia/Shanghai"))
        args.date = datetime.now(zone).date().isoformat()
    report.business_date(args.date)
    return args
