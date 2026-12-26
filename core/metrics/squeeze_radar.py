"""Short-interest radar.

Reads ONE of FINRA's free biweekly short-interest files and prints ranked
lists. It uses no price data and places no orders. Published research found
that stocks high on such a list did worse on average than similar stocks, so
the tool is a warning list, not a buy list.

Exit codes: 0 success, 3 no file could be downloaded, 64 bad input.
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

HOST = "cdn.finra.org"
URL_PATTERN = "https://cdn.finra.org/equity/otcmarket/biweekly/shrt{ymd}.csv"
USER_AGENT = "research-script/1.0"
MAX_ATTEMPTS = 6
PUBLISH_LAG_BUSINESS_DAYS = 7

EXCHANGE_MARKETS = {"NYSE", "NNM", "SC", "AMEX", "IEX"}
FUND_MARKETS = {"ARCA", "BZX"}
# Funds, notes, warrants, rights and units that list on the stock markets; left out unless --include-funds.
NOT_A_STOCK = re.compile(r"\b(etf|etn|funds?|ishares|vanguard|spdr|proshares|direxion|graniteshares|warrants?|rights?|units?)\b", re.I)
MIN_PREVIOUS_SHORT = 500_000   # Table B: the earlier short position a rise is measured from must be at least this

HEADER_LINES = [
    "Short-interest radar. A WARNING list, not a buy list.",
    "Published research found that stocks high on days to cover did worse on "
    "average than similar stocks (Hong, Li, Ni, Scheinkman and Yan, Days to "
    "Cover and Stock Returns, NBER working paper 21166). Nothing here "
    "predicts a squeeze.",
    "Days to cover = shares sold short / average daily volume. Percent of "
    "float is not in this file.",
]


# ---------------------------------------------------------------- dates

# hol: the market holidays, as a set of dates; without it only weekends are skipped

def _is_business_day(d: date, hol) -> bool:
    return d.weekday() < 5 and d not in hol


def _last_business_day_on_or_before(d: date, hol) -> date:
    while not _is_business_day(d, hol):
        d -= timedelta(days=1)
    return d


def settlement_dates_for_month(year: int, month: int, hol=frozenset()) -> list[date]:
    """The two settlement dates of a month.

    Mid-month: the 15th, or the business day before it when the 15th is not one.
    Month-end: the last business day of the month.
    """
    mid = _last_business_day_on_or_before(date(year, month, 15), hol)
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    return [mid, _last_business_day_on_or_before(last, hol)]


def add_business_days(d: date, n: int, hol=frozenset()) -> date:
    """Move forward n business days."""
    while n > 0:
        d += timedelta(days=1)
        if _is_business_day(d, hol):
            n -= 1
    return d


def public_date(settlement: date, hol=frozenset()) -> date:
    """First day the file is public: seventh business day after settlement."""
    return add_business_days(settlement, PUBLISH_LAG_BUSINESS_DAYS, hol)


def settlement_candidates(today: date, limit: int = MAX_ATTEMPTS,
                          hol=frozenset()) -> list[date]:
    """Settlement dates to try, newest first.

    Skips any candidate whose publication date is still in the future.
    """
    found: list[date] = []
    y, m = today.year, today.month
    for _ in range(12):  # twelve months back is far more than enough
        for d in sorted(settlement_dates_for_month(y, m, hol), reverse=True):
            if d <= today and public_date(d, hol) <= today:
                found.append(d)
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        if len(found) >= limit:
            break
    return found[:limit]


def parse_any_date(text: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- parsing

def _num(text: str | None) -> float | None:
    if text is None:
        return None
    t = text.strip().replace(",", "")
    if not t:
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def parse_short_interest(text: str) -> tuple[list[dict], int, int]:
    """Parse the pipe-separated file.

    Returns (rows, skipped, total_rows_read). Header and values may or may
    not be wrapped in double quotes. A row is skipped (and counted) if it has
    the wrong shape or a number that does not parse. Change percent is the
    one soft field: if it is missing the row is kept with change None.
    """
    text = text.lstrip("﻿")
    reader = csv.reader(io.StringIO(text), delimiter="|", quotechar='"')
    try:
        header = next(reader)
    except StopIteration:
        return [], 0, 0
    names = [h.strip().strip('"') for h in header]
    index = {n: i for i, n in enumerate(names)}
    needed = ["symbolCode", "marketClassCode", "currentShortPositionQuantity",
              "averageDailyVolumeQuantity", "daysToCoverQuantity"]
    if any(n not in index for n in needed):
        raise ValueError("missing expected columns: "
                         + ", ".join(n for n in needed if n not in index))

    def cell(rec: list[str], name: str) -> str | None:
        i = index.get(name)
        if i is None or i >= len(rec):
            return None
        return rec[i].strip()

    rows: list[dict] = []
    skipped = 0
    total = 0
    for rec in reader:
        if not rec or all(not c.strip() for c in rec):
            continue
        total += 1
        symbol = cell(rec, "symbolCode")
        market = cell(rec, "marketClassCode")
        cur = _num(cell(rec, "currentShortPositionQuantity"))
        adv = _num(cell(rec, "averageDailyVolumeQuantity"))
        dtc = _num(cell(rec, "daysToCoverQuantity"))
        if not symbol or not market or cur is None or adv is None or dtc is None:
            skipped += 1
            continue
        rows.append({
            "symbol": symbol.upper(),
            "name": cell(rec, "issueName") or "",
            "market": market.upper(),
            "short": cur,
            "adv": adv,
            "dtc": dtc,
            "change": _num(cell(rec, "changePercent")),
            "settlement": cell(rec, "settlementDate") or "",
        })
    return rows, skipped, total


def in_universe(row: dict, min_adv: float, min_short: float,
                include_funds: bool) -> bool:
    allowed = set(EXCHANGE_MARKETS)
    if include_funds:
        allowed |= FUND_MARKETS
    if not include_funds and NOT_A_STOCK.search(row.get("name") or ""):
        return False
    return (row["market"] in allowed
            and row["adv"] >= min_adv
            and row["short"] >= min_short)


def filter_universe(rows: list[dict], min_adv: float, min_short: float,
                    include_funds: bool = False) -> list[dict]:
    return [r for r in rows if in_universe(r, min_adv, min_short, include_funds)]


def rank_by_dtc(rows: list[dict], n: int) -> list[dict]:
    return sorted(rows, key=lambda r: (-r["dtc"], r["symbol"]))[:n]


def previous_short(row: dict) -> float | None:
    """The earlier short position implied by the current one and the percent change; None when it cannot be told."""
    ch = row["change"]
    if ch is None or ch <= -100.0:
        return None
    return row["short"] / (1.0 + ch / 100.0)


def rank_by_change(rows: list[dict], n: int, min_previous: float = MIN_PREVIOUS_SHORT) -> list[dict]:
    have = [r for r in rows if r["change"] is not None
            and (previous_short(r) or 0.0) >= min_previous]
    return sorted(have, key=lambda r: (-r["change"], r["symbol"]))[:n]


def percentile(value: float, universe_dtcs: list[float]) -> float:
    """Share (0 to 100) of universe values strictly below value."""
    if not universe_dtcs:
        return 0.0
    below = sum(1 for v in universe_dtcs if v < value)
    return 100.0 * below / len(universe_dtcs)


# ---------------------------------------------------------------- fetching

def check_url(url: str) -> None:
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or p.hostname != HOST:
        raise ValueError(f"refusing to fetch {url!r}: only https://{HOST} is allowed")


def real_fetch(url: str) -> bytes | None:
    """Fetch bytes; None for HTTP 403 (no file for that date)."""
    check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return None
        raise


def file_url(d: date) -> str:
    return URL_PATTERN.format(ymd=d.strftime("%Y%m%d"))


def cache_path(cache_dir: Path, d: date) -> Path:
    return cache_dir / f"shrt{d.strftime('%Y%m%d')}.csv"


def get_file_for_date(d: date, cache_dir: Path, fetch=real_fetch) -> Path | None:
    """Cached path for a settlement date, downloading if needed; None on 403."""
    target = cache_path(cache_dir, d)
    if target.is_file() and target.stat().st_size > 0:
        return target
    url = file_url(d)
    check_url(url)
    data = fetch(url)
    if data is None:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def find_latest_file(today: date, cache_dir: Path, fetch=real_fetch, sleep=time.sleep,
                     hol=frozenset()) -> tuple[Path | None, list[date]]:
    """Try candidates newest first. Returns (path or None, dates tried)."""
    tried: list[date] = []
    for d in settlement_candidates(today, MAX_ATTEMPTS, hol):
        cached = cache_path(cache_dir, d)
        will_download = not (cached.is_file() and cached.stat().st_size > 0)
        if will_download and tried:
            sleep(1)
        tried.append(d)
        path = get_file_for_date(d, cache_dir, fetch)
        if path is not None:
            return path, tried
    return None, tried


# ---------------------------------------------------------------- output

def _fmt_table(rows: list[dict]) -> list[str]:
    head = (f"{'Symbol':<8} {'Name':<28} {'Market':<6} {'Short pos':>14} "
            f"{'Avg daily vol':>14} {'Days cover':>10} {'Change %':>9}")
    out = [head, "-" * len(head)]
    for r in rows:
        chg = "n/a" if r["change"] is None else f"{r['change']:.2f}"
        out.append(f"{r['symbol']:<8} {r['name'][:28]:<28} {r['market']:<6} "
                   f"{r['short']:>14,.0f} {r['adv']:>14,.0f} "
                   f"{r['dtc']:>10.2f} {chg:>9}")
    if not rows:
        out.append("(none)")
    return out


def build_report(all_rows: list[dict], skipped: int, universe: list[dict],
                 top: int, settlement: date | None) -> str:
    lines = list(HEADER_LINES)
    if settlement is None:
        when = "Settlement date: unknown."
    else:
        when = (f"Settlement date {settlement.isoformat()}; first public "
                f"{public_date(settlement).isoformat()} (seventh business day "
                f"after settlement; weekends skipped, holidays ignored).")
    lines.append(f"{when} Rows read: {len(all_rows) + skipped}; rows in the "
                 f"universe: {len(universe)}; rows skipped: {skipped}.")
    lines.append("")
    lines.append(f"Table A: top {top} by days to cover")
    lines += _fmt_table(rank_by_dtc(universe, top))
    lines.append("")
    lines.append(f"Table B: top {top} by rise in short position (change percent)")
    lines += _fmt_table(rank_by_change(universe, top))
    return "\n".join(lines)


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="squeeze_radar.py",
        description="Short-interest radar from a FINRA biweekly file "
                    "(a warning list, not a buy list).")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--date", help="settlement date YYYYMMDD to download")
    g.add_argument("--file", help="read a local file instead of downloading")
    p.add_argument("--cache", help="cache folder for downloads")
    p.add_argument("--top", type=int, default=25)
    p.add_argument("--min-adv", type=float, default=1_000_000)
    p.add_argument("--min-short", type=float, default=1_000_000)
    p.add_argument("--include-funds", action="store_true")
    return p


def main(argv: list[str] | None = None, fetch=real_fetch, sleep=time.sleep,
         today: date | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 64
    if args.top < 1:
        print("--top must be at least 1", file=sys.stderr)
        return 64
    today = today or date.today()
    cache_dir = Path(args.cache) if args.cache else (
        Path(tempfile.gettempdir()) / "squeeze_radar_cache")

    settlement: date | None = None
    if args.file:
        path = Path(args.file)
        if not path.is_file():
            print(f"file not found: {path}", file=sys.stderr)
            return 64
        m = re.search(r"shrt(\d{8})", path.name)
        if m:
            settlement = parse_any_date(m.group(1))
    elif args.date:
        settlement = parse_any_date(args.date) if re.fullmatch(r"\d{8}", args.date) else None
        if settlement is None:
            print("--date must be YYYYMMDD", file=sys.stderr)
            return 64
        try:
            path = get_file_for_date(settlement, cache_dir, fetch)
        except (ValueError, OSError) as e:
            print(f"download failed for {args.date}: {e}", file=sys.stderr)
            return 3
        if path is None:
            print(f"no file could be downloaded; dates tried: {args.date}",
                  file=sys.stderr)
            return 3
    else:
        try:
            path, tried = find_latest_file(today, cache_dir, fetch, sleep)
        except (ValueError, OSError) as e:
            print(f"download failed: {e}", file=sys.stderr)
            return 3
        if path is None:
            print("no file could be downloaded; dates tried: "
                  + ", ".join(d.strftime("%Y%m%d") for d in tried),
                  file=sys.stderr)
            return 3
        settlement = tried[-1]

    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    try:
        rows, skipped, _total = parse_short_interest(text)
    except ValueError as e:
        print(f"cannot read file: {e}", file=sys.stderr)
        return 64
    if rows:
        from_file = parse_any_date(rows[0]["settlement"]) if rows[0]["settlement"] else None
        if from_file is not None:
            settlement = from_file

    universe = filter_universe(rows, args.min_adv, args.min_short,
                               args.include_funds)

    print(build_report(rows, skipped, universe, args.top, settlement))
    return 0


if __name__ == "__main__":
    sys.exit(main())
