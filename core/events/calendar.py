"""Dates for the "Dates" panel.

Two sources: rows typed from official schedules (config/calendar.csv) and dates computed by
rule (monthly option expiry, quarterly index rebalance, short-interest publication days).
Per-ticker dates come from the cached fundamentals record's `extra` block.

Everything returned by market_events and ticker_events is JSON-ready, and nothing raises on
missing or malformed data. Only load_calendar raises, because a bad calendar file must be loud.
"""

from __future__ import annotations

import csv
import math
import re
from datetime import date, timedelta
from pathlib import Path

from core.metrics.squeeze_radar import public_date, settlement_dates_for_month

KINDS = {"FOMC", "CPI", "NFP", "HOLIDAY"}
HEADER = ["date", "kind", "label", "source"]

OPEX_LABEL = "Monthly option expiry"
REBALANCE_LABEL = "S&P 500 quarterly rebalance, effective after the close"
REBALANCE_MONTHS = (3, 6, 9, 12)
HORIZON_DAYS = 60
SPLIT_LOOKBACK_DAYS = 365
PAST_DAYS = 1827
SESSIONS_AHEAD = 21
PAST_KINDS = ("FOMC",)

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _parse_iso(text) -> date | None:
    """Strict YYYY-MM-DD, or None."""
    if not isinstance(text, str) or not _ISO.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def load_calendar(path) -> list[dict]:
    """Read the typed calendar. Raises ValueError naming the physical line of the first problem."""
    text = Path(path).read_bytes().decode("utf-8-sig")      # a byte-order mark is not line 1's data
    rows: list[dict] = []
    seen: set[tuple[date, str]] = set()
    header_seen = False
    for n, line in enumerate(text.split("\n"), start=1):
        line = line.rstrip("\r")
        if not line.strip() or line.startswith("#"):
            continue
        fields = next(csv.reader([line]))
        if not header_seen:
            if fields != HEADER:
                raise ValueError(f"line {n}: expected header {','.join(HEADER)}")
            header_seen = True
            continue
        if len(fields) != 4:
            raise ValueError(f"line {n}: expected 4 fields, found {len(fields)}")
        d_text, kind, label, source = (f.strip() for f in fields)
        d = _parse_iso(d_text)
        if d is None:
            raise ValueError(f"line {n}: bad date {d_text!r}")
        if kind not in KINDS:
            raise ValueError(f"line {n}: unknown kind {kind!r}")
        if not label:
            raise ValueError(f"line {n}: empty label")
        if not source.startswith("https://"):
            raise ValueError(f"line {n}: source must start with https://")
        if (d, kind) in seen:
            raise ValueError(f"line {n}: duplicate {kind} on {d.isoformat()}")
        seen.add((d, kind))
        rows.append({"date": d, "kind": kind, "label": label, "source": source})
    if not header_seen:
        raise ValueError("line 1: missing header " + ",".join(HEADER))
    rows.sort(key=lambda r: (r["date"], r["kind"]))
    return rows


def holidays(rows) -> set[date]:
    return {r["date"] for r in rows if r["kind"] == "HOLIDAY"}


def monthly_opex(year: int, month: int, hol) -> date:
    """Third Friday; while that day is a holiday, step back one weekday."""
    first = date(year, month, 1)
    d = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    while d in hol:
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    return d


def index_rebalance(year: int, month: int, hol) -> date | None:
    """Quarterly rebalance date (the opex date of Mar, Jun, Sep, Dec), else None."""
    if month not in REBALANCE_MONTHS:
        return None
    return monthly_opex(year, month, hol)


def _event(d: date, kind: str, label: str, source: str = "") -> dict:
    return {"date": d.isoformat(), "kind": kind, "label": label, "source": source}


def short_interest_dates(year: int, month: int, hol=frozenset()) -> list[dict]:
    """One event per settlement date of the month, dated at its publication day."""
    out = []
    for s in settlement_dates_for_month(year, month, hol):
        out.append(_event(public_date(s, hol), "SHORT_INTEREST",
                          f"Short interest published (settlement {s.isoformat()})"))
    return out


def _months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _finish(events: list[dict]) -> list[dict]:
    uniq = {(e["date"], e["kind"], e["label"]): e for e in events}
    return sorted(uniq.values(), key=lambda e: (e["date"], e["kind"], e["label"]))


def market_events(today: date, rows, days: int = HORIZON_DAYS) -> list[dict]:
    """Typed rows (holidays excluded) plus rule-based dates within [today, today + days]."""
    end = today + timedelta(days=days)
    hol = holidays(rows)
    events: list[dict] = []
    for r in rows:
        if r["kind"] != "HOLIDAY" and today <= r["date"] <= end:
            events.append(_event(r["date"], r["kind"], r["label"], r["source"]))
    for y, m in _months(today, end):
        d = monthly_opex(y, m, hol)
        if today <= d <= end:
            events.append(_event(d, "OPEX", OPEX_LABEL))
        d = index_rebalance(y, m, hol)
        if d is not None and today <= d <= end:
            events.append(_event(d, "REBALANCE", REBALANCE_LABEL))
    # A settlement belongs to its own month but publishes up to ~7 business days later,
    # so start one month early.
    first_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    for y, m in _months(first_month, end):
        for e in short_interest_dates(y, m, hol):
            if today.isoformat() <= e["date"] <= end.isoformat():
                events.append(e)
    return _finish(events)


def sessions_after(start: date, hol: set[date], n: int = SESSIONS_AHEAD) -> list[date]:
    """The first n weekdays strictly after start that are not in hol (the typed holidays)."""
    out: list[date] = []
    d = start
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in hol:
            out.append(d)
    return out


def past_events(today: date, rows, days: int = PAST_DAYS) -> list[dict]:
    """Typed rows of the kinds in PAST_KINDS dated from today - days up to the day before today,
    sorted by date."""
    start = today - timedelta(days=days)
    got = [_event(r["date"], r["kind"], r["label"], r["source"]) for r in rows
           if r["kind"] in PAST_KINDS and start <= r["date"] < today]
    return sorted(got, key=lambda e: (e["date"], e["kind"], e["label"]))


def _split_label(ratio) -> str | None:
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        return None
    if not math.isfinite(ratio) or ratio <= 0:
        return None
    if ratio >= 1 and float(ratio).is_integer():
        return f"Split {int(ratio)}-for-1"
    return f"Split, ratio {ratio:.4f}"


def ticker_events(fund, today: date) -> list[dict]:
    """Earnings, ex-dividend and recent split dates from a fundamentals record's `extra`."""
    extra = fund.get("extra") if isinstance(fund, dict) else None
    if not isinstance(extra, dict):
        return []
    events: list[dict] = []
    d = _parse_iso(extra.get("next_earnings"))
    if d is not None and d >= today:
        events.append(_event(d, "EARNINGS", "Earnings (expected)"))
    d = _parse_iso(extra.get("ex_dividend"))
    if d is not None and d >= today:
        events.append(_event(d, "EX_DIVIDEND", "Ex-dividend"))
    split = extra.get("last_split")
    if isinstance(split, dict):
        d = _parse_iso(split.get("date"))
        label = _split_label(split.get("ratio"))
        if d is not None and label is not None \
                and today - timedelta(days=SPLIT_LOOKBACK_DAYS) <= d <= today:
            events.append(_event(d, "SPLIT", label))
    return _finish(events)


def horizon_warning(rows, today: date) -> str | None:
    """A one-line message for the public page when a kind of typed date runs out within 60 days,
    else None. Each kind counts on its own, because the agencies publish their dates at different
    times. It says which dates are listed; what to do about it is in docs/HANDOFF.md."""
    last: dict[str, date] = {}
    for r in rows:
        if r["kind"] != "HOLIDAY":
            last[r["kind"]] = max(r["date"], last.get(r["kind"], r["date"]))
    if not last:
        return "No calendar dates are listed yet."
    end = min(last.values())
    if end >= today + timedelta(days=HORIZON_DAYS):
        return None
    if end < max(last.values()):
        return (f"Calendar dates are listed in full through {end.isoformat()}; "
                "some later dates are not shown yet.")
    return f"Calendar dates are listed through {end.isoformat()}; later dates are not shown yet."
