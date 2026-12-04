"""Compare historical average run-up with the current *complete* run-up.

This script also refreshes features.runup so an archived experimental
feature_runup.py is not required. If T-2 hasn't been reached, it stores NULL
rather than a misleading partial run-up or stale seasonality flag.
"""
import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "universe.db"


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
        return None
    value = float(closes.iloc[pos])
    return value if math.isfinite(value) and value > 0 else None


def complete_runup(closes, event, today):
    # No prediction-time look-ahead: T-2 must have passed.
    endpoint = event - timedelta(days=2)
    if endpoint >= today or closes.empty:
        return None
    # If the database isn't updated through a relevant recent session,
    # the run-up would otherwise silently use an old close.
    if closes.index[-1].date() < endpoint - timedelta(days=4):
        return None
    start = close_on_or_before(closes, event - timedelta(days=14))
    end = close_on_or_before(closes, endpoint)
    if start is None or end is None:
        return None
    return (end / start - 1.0) * 100.0


def main():
    today = date.today()
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        existing = {r[1] for r in conn.execute("PRAGMA table_info(features)")}
        for col, kind in (("seasonality_match", "INTEGER"), ("runup", "REAL")):
            if col not in existing:
                conn.execute(f"ALTER TABLE features ADD COLUMN {col} {kind}")
        conn.execute("""INSERT OR IGNORE INTO features (ticker, earnings_date)
                        SELECT ticker, earnings_date FROM earnings_calendar
                        WHERE earnings_date > ?""", (today.isoformat(),))
        events = conn.execute("""SELECT f.ticker, f.earnings_date, f.hist_runup_avg
                                 FROM features AS f JOIN earnings_calendar AS e
                                   ON f.ticker=e.ticker AND f.earnings_date=e.earnings_date
                                 WHERE f.earnings_date > ?
                                 ORDER BY f.earnings_date, f.ticker""",
                              (today.isoformat(),)).fetchall()
        cache = {}
        matched = 0
        available = 0
        for ticker, event_string, historic in events:
            if ticker not in cache:
                cache[ticker] = load_closes(conn, ticker)
            current = complete_runup(cache[ticker], date.fromisoformat(event_string), today)
            historic_value = None
            try:
                historic_value = float(historic)
                if not math.isfinite(historic_value):
                    historic_value = None
            except (TypeError, ValueError, OverflowError):
                pass
            match = None
            if current is not None and historic_value is not None:
                match = int((current > 0 and historic_value > 0)
                            or (current < 0 and historic_value < 0))
                available += 1
                matched += match
            conn.execute("""UPDATE features SET runup=?, seasonality_match=?
                            WHERE ticker=? AND earnings_date=?""",
                         (round(current, 2) if current is not None else None,
                          match, ticker, event_string))
            print(f"{ticker}: runup={round(current, 2) if current is not None else None}, "
                  f"hist_avg={historic_value}, match={match}")
        conn.commit()
        print(f"Seasonality complete: {available}/{len(events)} comparable, "
              f"{matched} matched")


if __name__ == "__main__":
    main()
