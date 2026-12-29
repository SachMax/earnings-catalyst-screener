"""Shared OHLCV refresh logic and the full-universe maintenance command.

Importing this module does not read the CSV, open the database or download prices.
Run this file directly to update all symbols listed in data/us_stocks.csv.
"""
import argparse
import math
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TICKERS_PATH = ROOT / "data" / "us_stocks.csv"
DB_PATH = ROOT / "data" / "universe.db"

LOOKBACK_DAYS = 120
TOLERANCE = 1e-8
REQUEST_DELAY = 0.3

CREATE_PRICES = """
CREATE TABLE IF NOT EXISTS price_history (
    ticker TEXT,
    date TEXT,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume INTEGER,
    PRIMARY KEY (ticker, date)
)
"""

UPSERT_PRICES = """
INSERT INTO price_history
(ticker, date, open, high, low, close, volume)
VALUES (?, ?, ?, ?, ?, ?, ?)

ON CONFLICT(ticker, date)
DO UPDATE SET
    open = excluded.open,
    high = excluded.high,
    low = excluded.low,
    close = excluded.close,
    volume = excluded.volume

WHERE
    price_history.open IS NOT excluded.open
    OR price_history.high IS NOT excluded.high
    OR price_history.low IS NOT excluded.low
    OR price_history.close IS NOT excluded.close
    OR price_history.volume IS NOT excluded.volume
"""


def download(stock, last_date, full_refresh):
    """Load all history for new symbols and overlap 120 days on ordinary updates."""
    if last_date is None or full_refresh:
        return stock.history(period="max", auto_adjust=False, actions=True)

    start = date.fromisoformat(last_date) - timedelta(days=LOOKBACK_DAYS)
    history = stock.history(start=start.isoformat(), auto_adjust=False, actions=True)

    # A split may affect prices outside the overlapping download window.
    if "Stock Splits" in history and history["Stock Splits"].fillna(0).ne(0).any():
        print("Split detected. Refreshing full history.")
        return stock.history(period="max", auto_adjust=False, actions=True)
    return history


def validated_rows(ticker, history):
    """Return valid rows in price_history column order."""
    rows = []
    for index, row in history.iterrows():
        try:
            opening = float(row["Open"])
            high = float(row["High"])
            low = float(row["Low"])
            close = float(row["Close"])
            volume = float(row["Volume"])
            prices = (opening, high, low, close)
            if not all(math.isfinite(price) and price > 0 for price in prices):
                continue
            if not volume.is_integer() or not 0 <= volume < 2**63:
                continue

            tolerance = TOLERANCE * max(prices)
            if high + tolerance < max(prices) or low - tolerance > min(prices):
                continue

            # Only tiny differences within the tolerance reach this point.
            rows.append((ticker, index.strftime("%Y-%m-%d"), opening,
                         max(prices), min(prices), close, int(volume)))
        except (ValueError, TypeError, OverflowError):
            continue
    return rows


def refresh_prices(tickers, *, full_refresh=False, rebuild=False):
    """Commit per ticker so a retry can safely repeat a partial run."""
    if not tickers:
        raise ValueError("No tickers supplied.")

    import yfinance as yf

    failed = []
    written = 0
    rejected = 0

    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        # Only the full-universe command exposes the destructive rebuild option.
        if rebuild:
            conn.execute("DROP TABLE IF EXISTS price_history")
        conn.execute(CREATE_PRICES)
        conn.commit()

        for i, ticker in enumerate(tickers, 1):
            if i == 1 or i % 100 == 0:
                print(f"Progress: {i}/{len(tickers)}")
            try:
                last_date = conn.execute(
                    "SELECT MAX(date) FROM price_history WHERE ticker = ?", (ticker,)
                ).fetchone()[0]
                history = download(yf.Ticker(ticker), last_date, full_refresh)
                if history.empty:
                    raise ValueError("No price history returned")

                rows = validated_rows(ticker, history)
                rejected += len(history) - len(rows)
                if not rows:
                    raise ValueError("No valid price rows")

                before = conn.total_changes
                conn.executemany(UPSERT_PRICES, rows)
                conn.commit()  # Save this ticker before starting the next one.
                changed = conn.total_changes - before
                written += changed
                if changed or len(rows) != len(history):
                    print(f"{ticker}: {changed} written, {len(history) - len(rows)} rejected")
            except Exception as exc:
                conn.rollback()  # Undo any unfinished inserts for this ticker.
                failed.append(ticker)
                print(f"{ticker}: ERROR - {exc}")
            finally:
                time.sleep(REQUEST_DELAY)
    finally:
        conn.close()

    print(f"Rows inserted/updated: {written:,}")
    print(f"Invalid observations skipped: {rejected:,}")
    print(f"Failed tickers: {len(failed)}")
    if failed:
        print("Failed ticker list:", failed)
    return failed


def main():
    import pandas as pd

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--full-refresh", action="store_true",
                        help="Download maximum history for every symbol without deleting data")
    parser.add_argument("--rebuild", action="store_true",
                        help="Delete price_history and rebuild it from the full symbol list")
    parser.add_argument("--dry-run", action="store_true", help="Preview the symbol list only")
    args = parser.parse_args()
    if args.rebuild and args.dry_run:
        parser.error("--dry-run cannot be combined with --rebuild")

    df = pd.read_csv(TICKERS_PATH, keep_default_na=False)
    symbols = df["Symbol"].dropna().astype(str).str.strip()
    tickers = []
    for ticker in symbols.drop_duplicates():
        if ticker != "":
            tickers.append(ticker)
    print(f"Total tickers: {len(tickers)}")
    if args.dry_run:
        print(", ".join(tickers))
        return
    if not tickers:
        raise SystemExit("No valid symbols in the CSV.")

    failed = refresh_prices(tickers, full_refresh=args.full_refresh, rebuild=args.rebuild)
    if len(failed) == len(tickers):
        raise SystemExit("All ticker downloads failed.")

    # Open in read-only mode so a missing file cannot create an empty database.
    conn = sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True)
    try:
        count = conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0]
        latest = conn.execute("SELECT MAX(date) FROM price_history").fetchone()[0]
    finally:
        conn.close()

    print(f"Total database rows: {count:,}")
    print(f"Latest stored date: {latest}")


# Importing refresh_prices from the daily script skips the full-universe job.
if __name__ == "__main__":
    main()
