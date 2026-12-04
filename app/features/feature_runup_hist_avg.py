"""Mean of the latest four *observed* historical pre-earnings run-ups.

Uses local earnings_history first and Yahoo earnings dates only as fallback.
Historical run-up is close(T-2 calendar days) / close(T-14) - 1,
using the last available trading-day close on or before each target.
"""
import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "universe.db"
MIN_SAMPLES = 2
MAX_EVENTS = 4


def historical_events(conn, ticker, today):
    dates = []
    try:
        dates = [r[0] for r in conn.execute(
            "SELECT earnings_date FROM earnings_history WHERE ticker=?",
            (ticker,)
        ).fetchall()]
    except sqlite3.OperationalError:
        pass  # Some installations have not populated earnings_history yet.
    parsed = pd.to_datetime(dates, errors="coerce", utc=True)
    clean = sorted({v.date() for v in parsed if pd.notna(v) and v.date() < today})
    if len(clean) >= MIN_SAMPLES:
        return clean

    try:
        frame = yf.Ticker(ticker).earnings_dates
        if frame is None or frame.empty:
            return clean
        other = pd.to_datetime(frame.index, errors="coerce", utc=True)
        clean = sorted(set(clean) | {v.date() for v in other
                                    if pd.notna(v) and v.date() < today})
    except Exception as exc:
        print(f"{ticker}: earnings-history fallback failed ({type(exc).__name__})")
    return clean


def load_closes(conn, ticker):
    frame = pd.read_sql_query(
        "SELECT date, close FROM price_history WHERE ticker=? ORDER BY date",
        conn, params=(ticker,), parse_dates=["date"]
    )
    if frame.empty:
        return pd.Series(dtype=float)
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame = frame.dropna(subset=["date", "close"])
    frame = frame[frame["close"] > 0]
    return frame.set_index("date")["close"].sort_index()


def close_on_or_before(closes, target):
    if closes.empty:
        return None
    pos = closes.index.searchsorted(pd.Timestamp(target), side="right") - 1
    if pos < 0:
        return None  # NEVER wrap around to the last row on an early date.
    price = float(closes.iloc[pos])
    return price if math.isfinite(price) and price > 0 else None


def sample_runups(closes, earnings_dates):
    results = []
    for event in sorted(earnings_dates, reverse=True)[:MAX_EVENTS]:
        start = close_on_or_before(closes, event - timedelta(days=14))
        end = close_on_or_before(closes, event - timedelta(days=2))
        if start is not None and end is not None:
            results.append((end / start - 1.0) * 100.0)
    return results


def main():
    today = date.today()
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        existing = {r[1] for r in conn.execute("PRAGMA table_info(features)")}
        if "hist_runup_avg" not in existing:
            conn.execute("ALTER TABLE features ADD COLUMN hist_runup_avg REAL")
        conn.execute("""INSERT OR IGNORE INTO features (ticker, earnings_date)
                        SELECT ticker, earnings_date FROM earnings_calendar
                        WHERE earnings_date > ?""", (today.isoformat(),))
        upcoming = conn.execute("""SELECT DISTINCT ticker, earnings_date
                                   FROM earnings_calendar WHERE earnings_date > ?
                                   ORDER BY earnings_date, ticker""",
                                (today.isoformat(),)).fetchall()
        cache = {}
        available = 0
        for ticker, event in upcoming:
            if ticker not in cache:
                closes = load_closes(conn, ticker)
                history = historical_events(conn, ticker, today)
                observations = sample_runups(closes, history)
                cache[ticker] = (sum(observations) / len(observations)
                                 if len(observations) >= MIN_SAMPLES else None)
            value = cache[ticker]
            if value is not None:
                available += 1
            conn.execute("""UPDATE features SET hist_runup_avg=?
                            WHERE ticker=? AND earnings_date=?""",
                         (round(value, 2) if value is not None else None,
                          ticker, event))
            print(f"{ticker}: historical mean run-up = "
                  f"{round(value, 2) if value is not None else None}%")
        conn.commit()
        print(f"Historical run-up complete: {available}/{len(upcoming)} available")


if __name__ == "__main__":
    main()
