"""Check a planned A-share business date without contacting a provider."""

import argparse
import sys
from datetime import date

from common.trading_calendar import is_trading_day


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, metavar="YYYY-MM-DD")
    args = parser.parse_args()
    try:
        day = date.fromisoformat(args.date)
        if day.isoformat() != args.date:
            raise ValueError("Expected YYYY-MM-DD")
        return 0 if is_trading_day(day) else 1
    except Exception as exc:
        print(f"Trading calendar check failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
