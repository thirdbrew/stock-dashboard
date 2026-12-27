"""Adjusted daily closes with a keep-last-good CSV cache.

A refetched history replaces the cached one whole: adjusted closes change basis after a split or
dividend, so stitching new days onto old rows would mix two bases.

The splits the source lists with the closes travel in `attrs["splits"]` ({ISO date: new shares for one
old}) and, when there are any, in a third column of the CSV; a split on a day that has no close yet has
a row of its own without one. core/data/basis.py reads them.
"""

from pathlib import Path

import numpy as np
import pandas as pd

from core.data.basis import listed_splits
from core.data.cache import keep_last_good
from core.symbols import canonical


def download_closes(ticker: str) -> pd.Series:
    """Five years of split- and dividend-adjusted closes, tz-naive date index, one row per date
    (the last of a repeated date wins: a repeated final bar must not fail the sanity check and
    stop the whole night). Network."""
    import yfinance as yf

    frame = yf.Ticker(canonical(ticker)).history(period="5y", auto_adjust=True)
    s = frame["Close"].dropna()
    s.index = pd.DatetimeIndex(s.index).tz_localize(None).normalize()
    s = s[~s.index.duplicated(keep="last")]
    s.name = "close"
    s = s.astype(float)
    s.attrs["splits"] = listed_splits(frame)
    return s


def _sane(s: pd.Series) -> bool:
    """Every close finite and positive, dates strictly increasing."""
    v = s.to_numpy(dtype=float)
    return bool(np.isfinite(v).all() and (v > 0).all() and s.index.is_monotonic_increasing
                and s.index.is_unique)


def _read(path: Path) -> pd.Series | None:
    try:
        df = pd.read_csv(path, parse_dates=["date"])
        splits = {}
        if "split" in df:
            listed = df.dropna(subset="split")
            splits = {d.date().isoformat(): float(r) for d, r in zip(listed["date"], listed["split"])}
            df = df[df["close"].notna() | df["split"].isna()]
        s = pd.Series(df["close"].astype(float).to_numpy(), index=pd.DatetimeIndex(df["date"]),
                      name="close")
        s.attrs["splits"] = splits
    except Exception:  # missing, empty, wrong header, bad values: all mean "no cache"
        return None
    return s if len(s) and _sane(s) else None


def _write(path: Path, s: pd.Series) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    frame = pd.DataFrame({"date": s.index.strftime("%Y-%m-%d"), "close": s.to_numpy()})
    if s.attrs.get("splits"):
        listed = pd.DataFrame(sorted(s.attrs["splits"].items()), columns=["date", "split"])
        frame = frame.merge(listed, on="date", how="outer").sort_values("date")
    frame.to_csv(tmp, index=False, encoding="utf-8", lineterminator="\n")
    tmp.replace(path)


def load_closes(ticker: str, cache_dir: Path, fetch=download_closes) -> tuple[pd.Series | None, bool]:
    """(closes, fresh). cache_dir holds one <TICKER>.csv per ticker. A fetch that fails, is empty
    or ends before the cached history does leaves the cache alone and returns it with fresh False."""
    t = canonical(ticker)
    path = Path(cache_dir) / f"{t}.csv"
    cached = _read(path)

    def valid(s) -> bool:
        if s is None or len(s) == 0 or not _sane(s):
            return False
        return cached is None or s.index[-1] >= cached.index[-1]

    return keep_last_good(lambda: fetch(t), lambda: cached, lambda s: _write(path, s), valid)
