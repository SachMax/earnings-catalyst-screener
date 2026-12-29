"""Daily price refresh for stocks on the next seven days of the earnings calendar."""
import argparse
import sqlite3
from datetime import date, timedelta

# Support both python -m app.data_pipeline.update_upcoming_prices and direct execution.
if __package__:
    from .update_price_history import DB_PATH, refresh_prices
else:
    from update_price_history import DB_PATH, refresh_prices


def upcoming_tickers(today):
    """Use the calendar window from tomorrow through day seven, inclusive."""
    cutoff = today + timedelta(days=7)
    # Open in read-only mode so a missing file cannot create an empty database.
    conn = sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True)
    try:
        rows = conn.execute("""
            SELECT DISTINCT ticker
            FROM earnings_calendar
            WHERE earnings_date > ? AND earnings_date <= ?
              AND ticker IS NOT NULL AND TRIM(ticker) <> ''
            ORDER BY ticker
        """, (today.isoformat(), cutoff.isoformat())).fetchall()
    finally:
        conn.close()

    tickers = []
    for row in rows:
        tickers.append(row[0])
    return tickers


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--dry-run", action="store_true", help="Preview the calendar only")
    args = parser.parse_args()

    tickers = upcoming_tickers(date.today())
    print(f"Upcoming tickers: {len(tickers)}")
    if args.dry_run:
        print(", ".join(tickers))
        return
    if not tickers:
        raise SystemExit("No upcoming tickers. Check the earnings calendar.")

    failed = refresh_prices(tickers)
    if failed:
        raise SystemExit("Daily prices incomplete. Review the failed ticker list.")


if __name__ == "__main__":
    main()
