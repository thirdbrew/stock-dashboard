"""Ticker events for the chart, with the move around each past one.

Only dates are known for earnings, ex-dividend days and splits. For earnings we do not know
whether the report came before the open or after the close, so the move around a past event is
given for two sessions: the first session dated on or after the event, and the session after it.
The typical earnings move multiplies those two together, so it holds either way.

Every number returned is a fraction rounded to 6 decimals (0.1 means 10 percent), a plain float
with no negative zero, ready for json.dumps(..., allow_nan=False). Nothing here raises on junk:
bad dates, wrong types and missing keys are skipped.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from datetime import date
from statistics import median

import pandas as pd

from core.events.calendar import _parse_iso, _split_label

MIN_REPORTS = 4

EARNINGS = "EARNINGS"
EX_DIVIDEND = "EX_DIVIDEND"
SPLIT = "SPLIT"


def _num(x) -> float | None:
    """A finite real number as float, else None (bool is not a number here)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _round(x: float) -> float:
    return round(x, 6) + 0.0


def _clean(closes) -> tuple[list[date], list[float]]:
    """Sorted (dates, values) of the finite positive closes; the last value wins on a repeated date."""
    by_day: dict[date, float] = {}
    try:
        for idx, v in closes.items():
            v = _num(v)
            if v is None or v <= 0:
                continue
            try:
                by_day[pd.Timestamp(idx).date()] = v
            except (ValueError, TypeError, OverflowError):
                continue
    except Exception:
        return [], []
    days = sorted(by_day)
    return days, [by_day[d] for d in days]


def _moves(days: list[date], vals: list[float], d: date) -> tuple[float | None, float | None]:
    i = bisect_left(days, d)                      # first close dated on or after d
    if i >= len(days):
        return None, None
    day = _round(vals[i] / vals[i - 1] - 1) if i > 0 else None
    nxt = _round(vals[i + 1] / vals[i] - 1) if i + 1 < len(vals) else None
    return day, nxt


def event_moves(closes, d: date) -> tuple[float | None, float | None]:
    """(day_move, next_move) around date d.

    s0 is the first close dated on or after d. day_move = close[s0] / close[s0 - 1] - 1 (None when
    s0 is the first close or there is none); next_move = close[s0 + 1] / close[s0] - 1 (None when
    there is no later close). Closes that are NaN or not positive are ignored.
    """
    try:
        days, vals = _clean(closes)
        return _moves(days, vals, d)
    except Exception:
        return None, None


def _items(extra: dict, key: str) -> list:
    v = extra.get(key)
    return v if isinstance(v, list) else []


def _dates_from(extra: dict, list_key: str, single_key: str) -> list[date]:
    """The dates of a history list plus the single calendar date.

    The price library converts the single date with the machine's time zone, so it can sit one day
    beside the same event's date in the history list, which is stamped in New York time. When the
    history is a list holding a valid date within one day of the single date, the single date is
    left out and the list's date stands, so the event is marked once. A difference of more than a
    day is treated as a different estimate and both dates are kept, as are a single date next to a
    missing or non-list history."""
    out: list[date] = []
    for text in _items(extra, list_key):
        d = _parse_iso(text)
        if d is not None:
            out.append(d)
    single = _parse_iso(extra.get(single_key))
    if single is not None and not any(abs((d - single).days) <= 1 for d in out):
        out.append(single)
    return out


def chart_events(fund, closes, as_of: date) -> list[dict]:
    """Earnings, ex-dividend and split events for one ticker, sorted by (date, kind).

    One entry per (date, kind). A date on or before as_of is past: dropped when it falls before
    the first close, else it carries the moves from event_moves. A later date is coming and has
    no moves. Funds of kind "etf" have no earnings entries.
    """
    try:
        extra = fund.get("extra") if isinstance(fund, dict) else None
        if not isinstance(extra, dict):
            return []
        days, vals = _clean(closes)
        first = days[0] if days else None

        found: list[tuple[date, str, str, str]] = []     # (date, kind, past label, coming label)
        if fund.get("kind") != "etf":
            for d in _dates_from(extra, "earnings_dates", "next_earnings"):
                found.append((d, EARNINGS, "Earnings", "Earnings (expected)"))
        for d in _dates_from(extra, "ex_dividends", "ex_dividend"):
            found.append((d, EX_DIVIDEND, "Ex-dividend", "Ex-dividend"))
        for entry in _items(extra, "splits"):
            if not isinstance(entry, dict):
                continue
            d = _parse_iso(entry.get("date"))
            label = _split_label(entry.get("ratio"))
            if d is not None and label is not None:
                found.append((d, SPLIT, label, label))

        out: dict[tuple[date, str], dict] = {}
        for d, kind, past_label, coming_label in found:
            if (d, kind) in out:
                continue
            if d <= as_of:
                if first is None or d < first:
                    continue
                day_move, next_move = _moves(days, vals, d)
                label = past_label
            else:
                day_move, next_move, label = None, None, coming_label
            out[(d, kind)] = {"date": d.isoformat(), "kind": kind, "label": label,
                              "day_move": day_move, "next_move": next_move}
        return [out[k] for k in sorted(out)]
    except Exception:
        return []


def typical_earnings_move(events, min_reports: int = MIN_REPORTS) -> dict | None:
    """Median absolute two-session move over past earnings events, or None under min_reports.

    Uses EARNINGS events whose day_move and next_move are both numbers; the two-session move is
    (1 + day_move) * (1 + next_move) - 1.
    """
    try:
        moves = []
        for e in events:
            if not isinstance(e, dict) or e.get("kind") != EARNINGS:
                continue
            a, b = _num(e.get("day_move")), _num(e.get("next_move"))
            if a is None or b is None:
                continue
            moves.append(abs((1 + a) * (1 + b) - 1))
        if len(moves) < min_reports or not moves:
            return None
        return {"median": _round(median(moves)), "count": len(moves)}
    except Exception:
        return None
