"""A keyword file (one per line) to a CSV of interest over time.

    APIFY_TOKEN=... python examples/keywords_to_csv.py keywords.txt trends.csv --geo GB --timeframe "today 12-m"

Each keyword with data costs what the Actor's page says ($0.004 on 2026-12-05); the others are free. --max-cost caps
what one run of 100 keywords may charge.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so the example runs from a checkout

from trends_bulk import TIMEFRAMES, Trends, TrendsError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("keywords", type=Path, help="text file, one keyword per line")
    parser.add_argument("out", type=Path, help="CSV file to write")
    parser.add_argument("--geo", default="", help="empty for worldwide, a country (GB) or a region (US-CA)")
    parser.add_argument("--timeframe", default="today 12-m", choices=TIMEFRAMES)
    parser.add_argument("--max-cost", type=float, default=None, help="most one run may charge, in USD")
    args = parser.parse_args()

    keywords = [line.strip() for line in args.keywords.read_text(encoding="utf-8").splitlines() if line.strip()]
    try:
        result = Trends().fetch(keywords, geo=args.geo, timeframe=args.timeframe, related=False, max_cost_usd=args.max_cost)
    except (TrendsError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    frame = result.interest_over_time()
    frame.to_csv(args.out)
    status = result.status()
    print(f"{len(frame.columns) - 1 if len(frame.columns) else 0} keyword(s) written to {args.out}; "
          f"{result.billable_keywords} charged; not charged: "
          f"{', '.join(f'{k} ({s})' for k, s in zip(status['keyword'], status['status']) if s != 'ok') or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
