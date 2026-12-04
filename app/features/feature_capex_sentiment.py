"""Technology-sector SCS/capex screening features.

Fixes yfinance multi-column XLK closes, timezone/array comparisons,
missing upgrades, missing fundamentals and stale SCS database values.
Original thresholds preserved: XLK < -3%, >=2 downgrades;
monetisation evidence: revenue growth >20% or capex/revenue <5%;
severe penalty: XLK < -5% and negative revenue growth.
"""
import math
import sqlite3
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "universe.db"
COLUMNS = {
    "scs_market_punishing_capex": "INTEGER",
    "scs_monetisation_evidence": "INTEGER",
    "scs_conviction_penalty": "TEXT",
    "scs_capex_trigger_active": "INTEGER",
}


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def rating_tier(value):
    label = str(value).strip().lower()
    if label in {"buy", "overweight", "outperform", "strong buy"}:
        return 2
    if label in {"hold", "neutral", "market perform", "sector perform"}:
        return 1
    if label in {"sell", "underperform", "underweight", "strong sell"}:
        return 0
    return None  # Unknown grades are NOT counted as downgrades.


def sector_etf_return():
    prices = yf.download("XLK", period="5d", auto_adjust=False,
                         progress=False, threads=False)
    if prices is None or prices.empty or "Close" not in prices:
        return None
    closes = prices["Close"]
    if isinstance(closes, pd.DataFrame):  # New yfinance MultiIndex columns
        closes = closes.iloc[:, 0]
    closes = pd.to_numeric(closes, errors="coerce").dropna()
    if len(closes) < 2:
        return None
    first, last = number(closes.iloc[0]), number(closes.iloc[-1])
    if first is None or last is None or first <= 0 or last <= 0:
        return None
    return 100 * (last / first - 1)


def last_two_weeks_downgrades(stock, today):
    try:
        table = stock.upgrades_downgrades
    except Exception as exc:
        print(f"analyst history unavailable ({type(exc).__name__})")
        return None
    if table is None:
        return None
    if table.empty:
        return 0

    # Convert via a Series, avoiding comparisons between object arrays
    # and pandas Timestamps (seen in the original SUNE error).
    dates = pd.to_datetime(pd.Series(list(table.index)),
                           errors="coerce", utc=True)
    if dates.isna().all():
        return None
    cutoff = pd.Timestamp(today, tz="UTC") - pd.Timedelta(days=14)
    mask = ((dates >= cutoff) & dates.notna()).to_numpy(dtype=bool)
    recent = table.iloc[np.flatnonzero(mask)]
    count = 0
    for _, row in recent.iterrows():
        old = rating_tier(row.get("FromGrade"))
        new = rating_tier(row.get("ToGrade"))
        if old is not None and new is not None and new < old:
            count += 1
    return count


def monetisation_data(stock):
    try:
        info = stock.info or {}
    except Exception as exc:
        print(f"fundamentals unavailable ({type(exc).__name__})")
        return None, None
    growth = number(info.get("revenueGrowth"))
    capex = number(info.get("capitalExpenditures"))
    revenue = number(info.get("totalRevenue"))
    if growth is not None and growth > 0.20:
        return 1, growth
    if capex is not None and revenue is not None and revenue > 0:
        # A negative capex often represents an outflow; compare magnitude.
        return int(abs(capex) / revenue < 0.05), growth
    return None, growth


def scs_values(etf_return, downgrade_count, monetisation, revenue_growth):
    if etf_return is None:
        return None, monetisation, None, None
    if etf_return >= -3.0:
        punished = 0
    elif downgrade_count is None:
        punished = None
    else:
        punished = int(downgrade_count >= 2)

    if punished is None or monetisation is None:
        penalty = None  # Unknown, not "None" (= confirmed no penalty).
    elif punished == 1 and monetisation == 0:
        if etf_return < -5.0 and revenue_growth is None:
            penalty = None  # Cannot determine severe-risk condition.
        elif etf_return < -5.0 and revenue_growth < 0:
            penalty = "Skip"
        else:
            penalty = "Reduce"
    else:
        penalty = "None"
    trigger = None if penalty is None else int(penalty in {"Reduce", "Skip"})
    return punished, monetisation, penalty, trigger


def main():
    today = date.today()
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        existing = {r[1] for r in conn.execute("PRAGMA table_info(features)")}
        for name, dtype in COLUMNS.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE features ADD COLUMN {name} {dtype}")
        conn.execute("""INSERT OR IGNORE INTO features (ticker, earnings_date)
                        SELECT ticker, earnings_date FROM earnings_calendar
                        WHERE earnings_date > ?""", (today.isoformat(),))
        rows = conn.execute("""SELECT f.ticker, f.earnings_date, f.sector,
                                        f.sector_relative_strength
                                 FROM features AS f JOIN earnings_calendar AS e
                                   ON f.ticker=e.ticker AND f.earnings_date=e.earnings_date
                                 WHERE f.earnings_date > ?
                                 ORDER BY f.earnings_date, f.ticker""",
                            (today.isoformat(),)).fetchall()
        tech_events = [r for r in rows if r[2] == "Technology"]
        etf_return = None
        if tech_events:
            try:
                etf_return = sector_etf_return()
            except Exception as exc:
                print(f"XLK request failed ({type(exc).__name__})")
            print(f"XLK 5-session window return = {etf_return}")
        # Restore missing/inapplicable values to SQL NULL rather than stale ones.
        conn.executemany("""UPDATE features SET
             scs_market_punishing_capex=NULL, scs_monetisation_evidence=NULL,
             scs_conviction_penalty=NULL, scs_capex_trigger_active=NULL
             WHERE ticker=? AND earnings_date=?""", [(t, d) for t, d, *_ in rows])
        conn.commit()
        cache = {}
        for ticker, event, sector, sector_strength in rows:
            if sector != "Technology":
                print(f"{ticker}: sector={sector}; SCS not applicable")
                continue
            if sector_strength is None or etf_return is None:
                print(f"{ticker}: sector strength or XLK return unavailable")
                continue
            if ticker not in cache:
                try:
                    stock = yf.Ticker(ticker)
                    downgrades = last_two_weeks_downgrades(stock, today)
                    monetisation, growth = monetisation_data(stock)
                    cache[ticker] = (downgrades, monetisation, growth)
                except Exception as exc:
                    print(f"{ticker}: SCS source error ({type(exc).__name__})")
                    cache[ticker] = (None, None, None)
                time.sleep(0.2)
            downgrade_count, monetisation, growth = cache[ticker]
            punished, monetisation, penalty, triggered = scs_values(
                etf_return, downgrade_count, monetisation, growth
            )
            conn.execute("""UPDATE features SET
                 scs_market_punishing_capex=?, scs_monetisation_evidence=?,
                 scs_conviction_penalty=?, scs_capex_trigger_active=?
                 WHERE ticker=? AND earnings_date=?""",
                 (punished, monetisation, penalty, triggered, ticker, event))
            print(f"{ticker}: downgrades={downgrade_count}, punished={punished}, "
                  f"monetisation={monetisation}, penalty={penalty}, "
                  f"trigger={triggered}")
        conn.commit()
        print(f"SCS complete: {len(rows)} events, {len(tech_events)} Technology")


if __name__ == "__main__":
    main()
