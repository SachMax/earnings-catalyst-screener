"""Store a conservative ATM-straddle implied move for upcoming earnings.

Requires yfinance, pandas and the existing features/earnings_calendar tables.
`implied_move` is a PERCENT, not a decimal. Invalid option quotes => NULL.
The additional `implied_move_expiry` is used by feature_iv_hv_ratio.py.
"""
import math
import sqlite3
import time
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "universe.db"
REQUEST_DELAY = 0.3


def finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def atm_option(frame, spot):
    if frame is None or frame.empty or "strike" not in frame:
        return None
    strikes = pd.to_numeric(frame["strike"], errors="coerce")
    distances = (strikes - spot).abs().dropna()
    return None if distances.empty else frame.loc[distances.idxmin()]


def midpoint(contract):
    if contract is None:
        return None
    bid = finite(contract.get("bid"))
    ask = finite(contract.get("ask"))
    # A zero bid is permitted, but a zero ask or crossed/negative quote is not.
    if bid is None or ask is None or bid < 0 or ask <= 0 or ask < bid:
        return None
    premium = (bid + ask) / 2
    return premium if premium > 0 else None


def current_price(stock):
    try:
        info = stock.info or {}
        for field in ("currentPrice", "regularMarketPrice"):
            value = finite(info.get(field))
            if value is not None and value > 0:
                return value
    except Exception:
        pass
    try:
        hist = stock.history(period="5d", auto_adjust=False)
        if hist is not None and not hist.empty:
            closes = pd.to_numeric(hist["Close"], errors="coerce").dropna()
            if not closes.empty:
                value = finite(closes.iloc[-1])
                if value is not None and value > 0:
                    return value
    except Exception:
        pass
    return None


def calculate_implied_move(ticker, earnings_date):
    stock = yf.Ticker(ticker)
    expirations = []
    for value in stock.options or ():
        try:
            expiry = date.fromisoformat(str(value)[:10])
        except ValueError:
            continue
        if expiry >= earnings_date:
            expirations.append(expiry)
    if not expirations:
        return None, None, "no eligible options expiration"

    expiry = min(expirations)
    spot = current_price(stock)
    if spot is None:
        return None, None, "stock price unavailable"

    chain = stock.option_chain(expiry.isoformat())
    call = atm_option(chain.calls, spot)
    put = atm_option(chain.puts, spot)
    call_mid = midpoint(call)
    put_mid = midpoint(put)
    if call_mid is None or put_mid is None:
        return None, None, "missing/invalid ATM bid-ask quotes"

    move_pct = 100.0 * (call_mid + put_mid) / spot
    if not math.isfinite(move_pct) or move_pct <= 0:
        return None, None, "invalid implied move"
    return round(move_pct, 4), expiry.isoformat(), "ok"


def main():
    today = date.today().isoformat()
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("""INSERT OR IGNORE INTO features (ticker, earnings_date)
                        SELECT ticker, earnings_date FROM earnings_calendar
                        WHERE earnings_date > ?""", (today,))
        existing = {r[1] for r in conn.execute("PRAGMA table_info(features)")}
        for name, dtype in (("implied_move", "REAL"),
                            ("implied_move_expiry", "TEXT")):
            if name not in existing:
                conn.execute(f"ALTER TABLE features ADD COLUMN {name} {dtype}")
        events = conn.execute("""SELECT DISTINCT ticker, earnings_date
                                 FROM earnings_calendar WHERE earnings_date > ?
                                 ORDER BY earnings_date, ticker""", (today,)).fetchall()
        print(f"Implied move: {len(events)} events", flush=True)
        errors = 0
        missing = 0
        for i, (ticker, event) in enumerate(events, 1):
            move, expiry, status = None, None, "unknown"
            try:
                move, expiry, status = calculate_implied_move(
                    ticker, date.fromisoformat(event)
                )
            except Exception as exc:
                errors += 1
                status = f"provider error ({type(exc).__name__})"
            conn.execute("""UPDATE features
                            SET implied_move=?, implied_move_expiry=?
                            WHERE ticker=? AND earnings_date=?""",
                         (move, expiry, ticker, event))
            conn.commit()  # NULL clears stale values, too
            if move is None:
                missing += 1
            print(f"[{i}/{len(events)}] {ticker}: move={move}, "
                  f"expiry={expiry}, status={status}", flush=True)
            time.sleep(REQUEST_DELAY)
        print(f"Implied move complete: missing={missing}; provider errors={errors}")
        if errors:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
