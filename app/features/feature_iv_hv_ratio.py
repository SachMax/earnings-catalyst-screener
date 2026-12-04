"""Compare the ATM straddle move to a matching-horizon historical move.

The existing column `iv_hv_ratio` is retained for downstream compatibility.
This is a MOVE/HV proxy, NOT a Black-Scholes implied-volatility ratio.
Requires `implied_move_expiry` written by feature_implied_move.py.
"""
import math
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "universe.db"
HV_SESSIONS = 20


def valid_number(value):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def historical_daily_volatility(conn, ticker, today):
    frame = pd.read_sql_query(
        """SELECT date, close FROM price_history WHERE ticker=? AND date < ?
           ORDER BY date DESC LIMIT ?""",
        conn, params=(ticker, today.isoformat(), HV_SESSIONS + 1),
    )
    # Use the latest complete prior sessions, excluding today to avoid intraday data.
    if len(frame) < HV_SESSIONS + 1:
        return None
    close = pd.to_numeric(frame.iloc[::-1]["close"], errors="coerce")
    if close.isna().any() or (close <= 0).any():
        return None
    returns = close.pct_change().dropna()
    if len(returns) != HV_SESSIONS:
        return None
    hv = valid_number(returns.std(ddof=1))
    return hv if hv is not None and hv > 0 else None


def remaining_weekdays(today, expiry):
    # Approximation: does not subtract stock-market holidays.
    start = today + timedelta(days=1)
    return int(np.busday_count(start.isoformat(),
                               (expiry + timedelta(days=1)).isoformat()))


def calculate_ratio(move_pct, expiry_value, hv, today):
    move = valid_number(move_pct)
    if move is None or move <= 0 or not expiry_value or hv is None or hv <= 0:
        return None
    try:
        expiry = date.fromisoformat(str(expiry_value)[:10])
    except ValueError:
        return None
    sessions = remaining_weekdays(today, expiry)
    if sessions < 1:
        return None
    expected_hist_move = hv * math.sqrt(sessions)
    return (move / 100.0) / expected_hist_move if expected_hist_move > 0 else None


def main():
    today = date.today()
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(features)")}
        if "iv_hv_ratio" not in cols:
            conn.execute("ALTER TABLE features ADD COLUMN iv_hv_ratio REAL")
        if "implied_move_expiry" not in cols:
            raise SystemExit("Missing implied_move_expiry: run updated feature_implied_move.py first")
        events = conn.execute("""SELECT f.ticker, f.earnings_date,
                                        f.implied_move, f.implied_move_expiry
                                 FROM features AS f JOIN earnings_calendar AS e
                                   ON f.ticker=e.ticker AND f.earnings_date=e.earnings_date
                                 WHERE f.earnings_date > ?
                                 ORDER BY f.earnings_date, f.ticker""",
                              (today.isoformat(),)).fetchall()
        missing = 0
        for ticker, event, move, expiry in events:
            hv = historical_daily_volatility(conn, ticker, today)
            ratio = calculate_ratio(move, expiry, hv, today)
            ratio = valid_number(ratio)
            if ratio is None:
                missing += 1
            conn.execute("""UPDATE features SET iv_hv_ratio=?
                            WHERE ticker=? AND earnings_date=?""",
                         (round(ratio, 4) if ratio is not None else None,
                          ticker, event))
            print(f"{ticker}: move={move}, expiry={expiry}, daily_hv={hv}, "
                  f"move/HV={round(ratio, 4) if ratio is not None else None}")
        conn.commit()
        print(f"IV/HV proxy complete: {len(events)} events; {missing} unavailable")


if __name__ == "__main__":
    main()
