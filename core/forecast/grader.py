"""Grades logged forecasts once their outcome date has closed; the grades file is append-only.

Every grade can be recomputed from the two public files alone: realized is rounded to six
decimals first, and hits and interval scores are derived from that rounded value and the bounds
exactly as the log shows them.
"""

import math
from bisect import bisect_right
from datetime import date
from pathlib import Path

import pandas as pd

from core.forecast.log import _read_files, append_csv_rows, month_file, read_log

GRADE_COLUMNS = ["date", "ticker", "horizon", "outcome_date", "realized", "hit68", "hit95",
                 "base_hit68", "base_hit95", "is95", "base_is95"]


def outcome_date(d: date, h: int, sessions: list[date]) -> date | None:
    """The h-th session strictly after d, or None when fewer than h sessions follow."""
    i = bisect_right(sessions, d) + h - 1
    return sessions[i] if i < len(sessions) else None


def interval_score(lo: float, hi: float, y: float, alpha: float = 0.05) -> float:
    """Winkler interval score: width plus (2/alpha) times the miss distance. Lower is better."""
    return (hi - lo) + (2 / alpha) * max(lo - y, 0) + (2 / alpha) * max(y - hi, 0)


def _close_on(closes: pd.Series, d: date) -> float | None:
    sel = closes[closes.index.normalize() == pd.Timestamp(d)]
    if sel.empty:
        return None
    v = float(sel.iloc[-1])
    return v if math.isfinite(v) and v > 0 else None


def grade_row(row: dict, closes: pd.Series, sessions: list[date]) -> dict | None:
    """Grade one log row, or None to wait: outcome date not in sessions yet, or a close missing."""
    d = date.fromisoformat(str(row["date"]))
    h = int(row["horizon"])
    out = outcome_date(d, h, sessions)
    if out is None:
        return None
    c0, c1 = _close_on(closes, d), _close_on(closes, out)
    if c0 is None or c1 is None:
        return None
    realized = round(c1 / c0 - 1, 6) + 0.0  # + 0.0 turns -0.0 into 0.0
    b = {k: float(row[k]) for k in ("lo68", "hi68", "lo95", "hi95",
                                    "base_lo68", "base_hi68", "base_lo95", "base_hi95")}
    return {
        "date": d.isoformat(), "ticker": str(row["ticker"]), "horizon": h,
        "outcome_date": out.isoformat(), "realized": "%.6f" % realized,
        "hit68": int(b["lo68"] <= realized <= b["hi68"]),
        "hit95": int(b["lo95"] <= realized <= b["hi95"]),
        "base_hit68": int(b["base_lo68"] <= realized <= b["base_hi68"]),
        "base_hit95": int(b["base_lo95"] <= realized <= b["base_hi95"]),
        "is95": "%.6f" % interval_score(b["lo95"], b["hi95"], realized),
        "base_is95": "%.6f" % interval_score(b["base_lo95"], b["base_hi95"], realized),
    }


def pending_rows(log: pd.DataFrame, grades: pd.DataFrame, sessions: list[date]) -> list[dict]:
    """The log rows that have no grade although their outcome date is already a known session.

    A row waiting for a session that has not happened is not pending; one whose outcome date is
    known but whose ticker has no closes (it left the index and its data went with it) is."""
    graded = {(r.date, r.ticker, str(r.horizon)) for r in grades.itertuples(index=False)}
    out = []
    for row in log.to_dict("records"):
        if (row["date"], row["ticker"], str(row["horizon"])) in graded:
            continue
        if outcome_date(date.fromisoformat(str(row["date"])), int(row["horizon"]),
                        sessions) is not None:
            out.append(row)
    return out


def grade_matured(root: Path, closes_by_ticker: dict[str, pd.Series],
                  sessions: list[date]) -> int:
    """Grade every logged row that has no grade yet and can be graded now; return the count.

    Rows whose ticker has no series, or whose data is not there yet, wait for a later call.
    """
    graded = set()
    for r in read_grades(root).itertuples(index=False):
        graded.add((r.date, r.ticker, str(r.horizon)))
    by_month: dict[str, list[dict]] = {}
    for row in read_log(root).to_dict("records"):
        key = (row["date"], row["ticker"], str(row["horizon"]))
        closes = closes_by_ticker.get(row["ticker"])
        if key in graded or closes is None:
            continue
        g = grade_row(row, closes, sessions)
        if g is not None:
            graded.add(key)
            by_month.setdefault(row["date"][:7], []).append(g)
    for month, rows in by_month.items():
        append_csv_rows(month_file(root, "grades", month), GRADE_COLUMNS, rows)
    return sum(len(v) for v in by_month.values())


def read_grades(root: Path, damaged: dict[str, int] | None = None) -> pd.DataFrame:
    """Every grade, in file order (files in name order). A line with the wrong number of fields
    is skipped wherever it is, and counted per file in `damaged` when that is given; a wrong
    header, or a right-sized line with a bad value, raises."""
    return _read_files(Path(root) / "forecasts" / "grades", GRADE_COLUMNS, damaged)
