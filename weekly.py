"""Weekly job: refresh the universe, then refresh each non-blocked ticker's fundamentals file.

Run from the repo root: python weekly.py [--cache cache] [--universe config/universe.csv]
[--tickers AAA,BBB]. A blocked ticker is never fetched, never cached, and any file already cached
for it is deleted. Exit 1 only when every ticker failed. The stalest cached records are
refreshed first, so a run cut off by the time limit resumes where it stopped. A history list
whose fetch failed keeps the cached list, and a yearly statement whose request got no answer is taken
from the cached record when it is still the same one: same other statement, year and currency
(fair_value._with_known).
"""

import argparse
import os
import re
import sys
import time
from collections.abc import Mapping
from datetime import date
from pathlib import Path

from core.blocked import blocked_tickers
from core.data.basis import mixed
from core.data.cache import keep_last_good, purge_cached_files, write_json
from core.data.fundamentals import (HISTORY_KEYS, carry_history, fetch_fundamentals,
                                    fundamentals_path, load_fundamentals)
from core.data.universe import load_universe, refresh_universe
from core.symbols import canonical


def _has_data(rec: dict) -> bool:
    """True when some extra value other than the history lists is not None (an empty history
    list is an answer, not data)."""
    return any(v is not None for k, v in (rec.get("extra") or {}).items()
               if k not in HISTORY_KEYS)


FAMILIES = (("dcf", "base"), ("roic", "roic"), ("piotroski", "piotroski"), ("leverage", "leverage"))


def _valid(ticker: str, kind: str, cache_dir: Path):
    """Accept a fresh record unless it would replace good cached data with a failed fetch.
    Stocks: a family that has an error in the new record while the cached record holds a value
    for it keeps the old file whole (never mix two fetch dates), and so does a record fetched while
    the source was half way through a stock split (basis.mixed). ETFs: reject only a record that
    has errors and no data at all."""
    def check(rec) -> bool:
        if not isinstance(rec, dict) or rec.get("ticker") != ticker:
            return False
        if kind == "etf":
            return not rec.get("errors") or _has_data(rec)
        old = load_fundamentals(ticker, cache_dir)
        if old is None:
            return True
        if mixed(rec, old):
            return False
        errors = rec.get("errors") or {}
        return not any(fam in errors and old.get(field) is not None for fam, field in FAMILIES)
    return check


def _known(ticker: str, cache_dir: Path) -> dict:
    """What a fetch is given of the cached record: its `statements`, if it has any."""
    rec = load_fundamentals(ticker, cache_dir)
    return {"known": rec["statements"]} if rec and isinstance(rec.get("statements"), dict) else {}


def _stalest_first(rows: list[dict], cache_dir: Path) -> list[dict]:
    """The rows ordered by the `fetched` date of their cached record, oldest first; a ticker with
    no record, or one whose `fetched` is not a real YYYY-MM-DD date (missing, not a string, or
    malformed), goes before every dated one. A run that is cut off by the time limit therefore
    resumes where it stopped instead of starting at the top again. Ties keep their order."""
    def fetched(row: dict) -> str:
        rec = load_fundamentals(row["ticker"], cache_dir)
        stamp = rec.get("fetched") if rec else None
        if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
            return ""
        try:
            date.fromisoformat(stamp)
        except ValueError:
            return ""
        return stamp

    return sorted(rows, key=fetched)


def main(argv=None, fetch=fetch_fundamentals, refresh=refresh_universe, sleep=time.sleep,
         env: Mapping[str, str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="weekly")
    p.add_argument("--cache", default="cache")
    p.add_argument("--universe", default="config/universe.csv")
    p.add_argument("--tickers", default="")
    args = p.parse_args(argv)
    env = os.environ if env is None else env
    cache_dir, universe_path = Path(args.cache), Path(args.universe)

    blocked = blocked_tickers(env)
    try:
        refresh(universe_path, blocked=blocked)
    except Exception:
        pass  # a failed refresh keeps the file already there
    try:
        rows = load_universe(universe_path, blocked)
    except OSError:
        print("weekly: universe file unreadable")
        return 2
    purge_cached_files(cache_dir, blocked)

    if args.tickers.strip():
        wanted = []
        for tok in args.tickers.split(","):
            try:
                c = canonical(tok)
            except ValueError:
                continue
            if c not in blocked and c not in wanted:
                wanted.append(c)
        kinds = {r["ticker"]: r["kind"] for r in rows}
        rows = [{"ticker": c, "kind": kinds.get(c, "stock")} for c in wanted]

    rows = _stalest_first(rows, cache_dir)
    fresh = failed = kept = 0
    for i, row in enumerate(rows):
        t, kind = row["ticker"], row["kind"]
        if i:
            sleep(0.3)
        rec, ok = keep_last_good(lambda: carry_history(fetch(t, kind, **_known(t, cache_dir)),
                                                       load_fundamentals(t, cache_dir)),
                                 lambda: load_fundamentals(t, cache_dir),
                                 lambda v: write_json(fundamentals_path(t, cache_dir), v),
                                 _valid(t, kind, cache_dir))
        kept += ok and bool((rec or {}).get("statement_kept"))
        fresh += ok
        failed += not ok
    print(f"weekly: {len(rows)} tickers, {fresh} refreshed, {failed} kept or missing")
    if fresh:
        stocks = [r["ticker"] for r in rows if r["kind"] != "etf"]
        missing = 0
        for t in stocks:
            rec = load_fundamentals(t, cache_dir)
            extra = rec.get("extra") if rec else None
            missing += not (isinstance(extra, dict) and isinstance(extra.get("earnings_dates"), list))
        print(f"weekly: earnings history missing for {missing} of {len(stocks)} stocks")
    if kept:
        print(f"weekly: a statement request got no answer for {kept} stocks, the cached statement was used")
    return 1 if rows and fresh == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
