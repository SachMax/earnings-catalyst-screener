"""Live pre-earnings screen using the MOST RECENT COMPLETED report.

EPS/revenue surprises: FMP stable earnings endpoint (actual vs estimated).
GAAP profitability: conservatively matched quarterly income statement.
Guidance: existing compute_guidance_bert, only if local earnings-history
report date agrees with the FMP report date.

This is NOT a historical point-in-time training-data backfill, and it does
NOT assert that the UPCOMING earnings event has already beaten estimates.
Missing evidence => SQL NULL; never substitute YoY revenue growth for a beat.
"""
import math
import os
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "app"
# Allow importing app/config.py and app/features_library.py when run directly.
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
DB_PATH = ROOT / "data" / "universe.db"
FMP_BASE = "https://financialmodelingprep.com/stable"
WINDOW_DAYS = 7
MAX_REPORT_AGE_DAYS = 190
API_DELAY = 0.2
NEW_COLUMNS = {
    "eps_beat": "INTEGER",
    "revenue_beat": "INTEGER",
    "gaap_clean": "INTEGER",
    "guidance_finbert_prob": "REAL",
    "trifecta_report_date": "TEXT",
    "trifecta_status": "TEXT",
}


def finite(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def fmp_key():
    """Read FMP_KEY from environment first, then app/config.py."""
    env_key = (os.getenv("FMP_KEY") or "").strip()
    if env_key:
        return env_key
    try:
        from config import FMP_KEY as config_key  # Never print the secret.
    except (ImportError, AttributeError):
        return None
    return str(config_key).strip() if config_key else None


def request_rows(session, key, endpoint, ticker, **extra):
    # Never print request URLs or raw response text (they may contain a key).
    try:
        response = session.get(
            f"{FMP_BASE}/{endpoint}",
            params={"symbol": ticker, "apikey": key, **extra},
            timeout=25,
        )
        status = response.status_code
        if status != 200:
            raise RuntimeError(f"FMP {endpoint}: HTTP {status}")
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(f"FMP {endpoint}: {type(exc).__name__}") from None
    except ValueError:
        raise RuntimeError(f"FMP {endpoint}: malformed JSON") from None
    if not isinstance(payload, list) or any(not isinstance(r, dict) for r in payload):
        raise RuntimeError(f"FMP {endpoint}: unsupported/unauthorized payload")
    return payload


def latest_completed_report(rows, ticker, cutoff):
    candidates = []
    for row in rows:
        if str(row.get("symbol", "")).upper() != ticker.upper():
            continue
        event = parse_day(row.get("date"))
        if event is not None and cutoff - timedelta(days=MAX_REPORT_AGE_DAYS) <= event < cutoff:
            candidates.append((event, row))
    if not candidates:
        return None
    latest = max(d for d, _ in candidates)
    latest_rows = [r for d, r in candidates if d == latest]
    return latest_rows[0] if len(latest_rows) == 1 else None


def beat(actual, expected):
    actual, expected = finite(actual), finite(expected)
    if actual is None or expected is None:
        return None
    return int(actual > expected)


def match_gaap(statements, ticker, report_date, actual_revenue, cutoff):
    revenue = finite(actual_revenue)
    if revenue is None or revenue <= 0:
        return None
    matches = []
    for row in statements:
        if str(row.get("symbol", "")).upper() != ticker.upper():
            continue
        if row.get("period") not in ("Q1", "Q2", "Q3", "Q4"):
            continue
        if row.get("reportedCurrency") != "USD":
            continue  # Never compare incompatible reporting currencies.
        quarter_end = parse_day(row.get("date"))
        filing = parse_day(row.get("filingDate"))
        accepted = parse_day(row.get("acceptedDate"))
        statement_revenue = finite(row.get("revenue"))
        if any(v is None for v in (quarter_end, filing, accepted, statement_revenue)):
            continue
        if not (report_date - timedelta(days=120) <= quarter_end <= report_date):
            continue
        if not (report_date <= filing < cutoff and report_date <= accepted < cutoff):
            continue
        if not math.isclose(revenue, statement_revenue, rel_tol=0.005, abs_tol=1):
            continue
        matches.append(row)
    if len(matches) != 1:
        return None
    income = finite(matches[0].get("netIncome"))
    return None if income is None else int(income > 0)


def guidance_for_report(ticker, report_date, cutoff):
    # The existing library chooses its own most recent earnings-history date.
    # Check that date first so a score for an older/different report isn't used.
    from features_library import compute_guidance_bert, load_earnings_dates

    dates = load_earnings_dates(ticker)
    if dates is None or dates.empty:
        return None, "local_earnings_history_missing"
    prior = pd.to_datetime(dates, errors="coerce", utc=True).dropna()
    prior = prior[prior < pd.Timestamp(cutoff, tz="UTC")]
    if len(prior) == 0:
        return None, "local_earnings_history_missing"
    library_report_date = prior.max().date()
    if abs((library_report_date - report_date).days) > 2:
        return None, "guidance_report_date_mismatch"
    score = finite(compute_guidance_bert(ticker, cutoff))
    return (score, "ok") if score is not None and 0 <= score <= 1 else (None, "guidance_unavailable")


def compute_live_fields(session, key, ticker, today):
    rows = request_rows(session, key, "earnings", ticker)
    report = latest_completed_report(rows, ticker, today)
    result = {
        "report_date": None, "eps_beat": None, "revenue_beat": None,
        "gaap_clean": None, "guidance_finbert_prob": None,
        "status": "no_recent_report",
    }
    if report is None:
        return result
    report_date = parse_day(report["date"])
    result["report_date"] = report_date
    result["eps_beat"] = beat(report.get("epsActual"), report.get("epsEstimated"))
    result["revenue_beat"] = beat(report.get("revenueActual"), report.get("revenueEstimated"))

    issues = []
    if result["eps_beat"] is None or result["revenue_beat"] is None:
        issues.append("surprise_missing")
    statements = request_rows(session, key, "income-statement", ticker,
                              period="quarter", limit=12)
    result["gaap_clean"] = match_gaap(
        statements, ticker, report_date, report.get("revenueActual"), today
    )
    if result["gaap_clean"] is None:
        issues.append("gaap_unmatched")
    try:
        guidance, guidance_status = guidance_for_report(ticker, report_date, today)
        result["guidance_finbert_prob"] = guidance
        if guidance_status != "ok":
            issues.append(guidance_status)
    except Exception as exc:
        # Missing EDGAR or model coverage is unknown, not a negative prediction.
        issues.append(f"guidance_error_{type(exc).__name__}")
    result["status"] = "ok" if not issues else "|".join(issues)
    return result


def main():
    # Check configuration BEFORE modifying or clearing any database records.
    key = fmp_key()
    if not key:
        raise SystemExit(
            "FMP_KEY unavailable. No database changes made. "
            "Set FMP_KEY or define it in app/config.py."
        )

    today = date.today()
    cutoff = today + timedelta(days=WINDOW_DAYS)
    with sqlite3.connect(DB_PATH, timeout=30) as conn:
        conn.execute("PRAGMA busy_timeout = 5000")
        existing = {r[1] for r in conn.execute("PRAGMA table_info(features)")}
        for name, kind in NEW_COLUMNS.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE features ADD COLUMN {name} {kind}")
        conn.execute("""INSERT OR IGNORE INTO features (ticker, earnings_date)
                        SELECT ticker, earnings_date FROM earnings_calendar
                        WHERE earnings_date > ? AND earnings_date <= ?""",
                     (today.isoformat(), cutoff.isoformat()))
        events = conn.execute("""SELECT DISTINCT ticker, earnings_date
                                 FROM earnings_calendar
                                 WHERE earnings_date > ? AND earnings_date <= ?
                                 ORDER BY earnings_date, ticker""",
                              (today.isoformat(), cutoff.isoformat())).fetchall()
        # Invalidate previously stored values before any new API request.
        conn.executemany("""UPDATE features SET eps_beat=NULL, revenue_beat=NULL,
                          gaap_clean=NULL, guidance_finbert_prob=NULL,
                          trifecta_report_date=NULL, trifecta_status='pending'
                          WHERE ticker=? AND earnings_date=?""", events)
        conn.commit()

        missing = 0
        errors = 0
        cache = {}
        with requests.Session() as session:
            for ticker, event in events:
                if ticker not in cache:
                    try:
                        cache[ticker] = compute_live_fields(session, key, ticker, today)
                    except RuntimeError as exc:
                        errors += 1
                        cache[ticker] = dict(report_date=None, eps_beat=None,
                            revenue_beat=None, gaap_clean=None,
                            guidance_finbert_prob=None, status=str(exc))
                    time.sleep(API_DELAY)
                data = cache[ticker]
                report_date = data["report_date"]
                values = (
                    data["eps_beat"], data["revenue_beat"], data["gaap_clean"],
                    data["guidance_finbert_prob"],
                    report_date.isoformat() if report_date else None,
                    data["status"], ticker, event,
                )
                conn.execute("""UPDATE features SET eps_beat=?, revenue_beat=?,
                        gaap_clean=?, guidance_finbert_prob=?,
                        trifecta_report_date=?, trifecta_status=?
                        WHERE ticker=? AND earnings_date=?""", values)
                conn.commit()
                missing += int(any(data[k] is None for k in (
                    "eps_beat", "revenue_beat", "gaap_clean", "guidance_finbert_prob"
                )))
                print(f"{ticker}: report={report_date}, EPS={data['eps_beat']}, "
                      f"revenue={data['revenue_beat']}, GAAP={data['gaap_clean']}, "
                      f"guidance={data['guidance_finbert_prob']}, status={data['status']}",
                      flush=True)
        print(f"Trifecta complete: {len(events)} upcoming events; "
              f"{missing} missing at least one gate input; {errors} API failures")
        if errors:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
