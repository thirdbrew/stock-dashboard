"""Weekly fundamentals record per ticker, with a keep-last-good JSON cache.

A stock record is the fair-value inputs from fair_value.gather (minus price and closes, which the
nightly price cache owns), `price_marks` (some closes and the splits of the past year, by which
core/data/basis.py sees a stock split between this record and a price history; they cost one
request) plus an `extra` block of small facts. An ETF record skips the DCF and holds only `extra`
and the marks. Each `extra` field is fetched on its own: one failure nulls that field and
leaves a short key in `errors`, nothing else.

Two share counts (stocks only) come from the ticker's own information page: `shares` is the class
listed under the ticker, `shares_all` is all classes of the company by the rule the fair value uses
(valuation_lib.shares_outstanding). fair_value.gather reads that page for the fair-value inputs and
hands both on, so they cost no request; only when gather could not read the page, or read another
listing's, is the page asked for once more.

Three history lists ride along in `extra`: `ex_dividends` (past ex-dividend dates), `splits`
(past splits, oldest first) and `earnings_dates` (past and coming report dates, New York calendar
days). Ex-dividend dates and splits are cut to five years; earnings dates are the most recent
reports the source returns for the request (up to the request limit) plus the coming ones.
`None` in one of them means that fetch failed; an empty list is a real answer.
`carry_history` fills a failed field from the cached copy so one bad week does not erase it.

`statements` (stocks only) holds the yearly free cash flow and revenue that the fair value was worked
out from, and their currency. The weekly job hands them to the next fetch, which uses them when one of
the two requests gets no answer (fair_value._with_known); `statement_kept` names that statement if the
fair value rests on it.
"""

import copy

import datetime as dt
from pathlib import Path

import pandas as pd
import yfinance as yf

from core.data.basis import price_marks
from core.data.cache import clean_json, read_json
from core.metrics import fair_value
from core.metrics.valuation_lib import share_count, shares_outstanding
from core.symbols import canonical

STOCK_KEYS = ("fund_ticker", "fx", "fin_ccy", "base", "bull", "bear", "meta", "roic",
              "piotroski", "leverage")
HISTORY_KEYS = ("ex_dividends", "splits", "earnings_dates")
HISTORY_DAYS = 1827  # five years of calendar days
# the source serves report dates in pages of 25, so 25 is still one request and covers the chart's
# five years
EARNINGS_LIMIT = 25
# the information page's words for a fund. A fund reports no earnings and no statements, so for one
# that is not in the universe, and is therefore fetched as a stock, having none is not a failure (when
# the source's answer has no rows at all, the library's statement table looks like a failed request)
FUND_TYPES = ("ETF", "MUTUALFUND")
EXTRA_KEYS = ("dividends_12m", "expense_ratio_pct", "total_assets", "shares", "shares_all", "next_earnings",
              "ex_dividend", "last_split") + HISTORY_KEYS


def _err(exc: Exception) -> str:
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:140]


def _iso(x) -> str | None:
    """ISO date string from a date, datetime, Timestamp or ISO string; None for anything else."""
    if x is None or x is pd.NaT:
        return None
    if isinstance(x, (dt.datetime, pd.Timestamp)):
        return x.date().isoformat()
    if isinstance(x, dt.date):
        return x.isoformat()
    if isinstance(x, str):
        try:
            return dt.date.fromisoformat(x[:10]).isoformat()
        except ValueError:
            return None
    return None


def _naive_index(s: pd.Series) -> pd.Series:
    """The library's dividend or split series without its time zone. When the price-history request
    failed the library raises nothing and gives an empty series that has no dates for an index (a
    ticker that never paid or split has an empty date index), so that one raises here."""
    if s.empty and not isinstance(s.index, pd.DatetimeIndex):
        raise ValueError("no answer to the price-history request")
    s = s.dropna()
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    return pd.Series(s.to_numpy(), index=idx.normalize())


def _extra(tk, kind: str, today: dt.date, errors: dict, fund: bool) -> dict:
    extra = dict.fromkeys(EXTRA_KEYS)

    try:
        divs = _naive_index(tk.dividends)
        cutoff = pd.Timestamp(today - dt.timedelta(days=365))
        extra["dividends_12m"] = float(divs[divs.index > cutoff].sum())
        floor = pd.Timestamp(today - dt.timedelta(days=HISTORY_DAYS))
        extra["ex_dividends"] = sorted({d.date().isoformat() for d in divs.index if d >= floor})
    except Exception as e:
        errors["dividends"] = _err(e)

    if kind == "etf":
        try:
            info = tk.info
            er, ta = info.get("netExpenseRatio"), info.get("totalAssets")
            extra["expense_ratio_pct"] = None if er is None else float(er)
            extra["total_assets"] = None if ta is None else float(ta)
        except Exception as e:
            errors["info"] = _err(e)

    cal = None
    try:
        cal = tk.calendar
        if not isinstance(cal, dict):
            cal = {}
    except Exception as e:
        errors["calendar"] = _err(e)
    if cal is not None:
        try:
            dates = [_iso(d) for d in (cal.get("Earnings Date") or [])]
            upcoming = sorted(d for d in dates if d and d >= today.isoformat())
            extra["next_earnings"] = upcoming[0] if upcoming else None
        except Exception as e:
            errors["earnings"] = _err(e)
        try:
            extra["ex_dividend"] = _iso(cal.get("Ex-Dividend Date"))
        except Exception as e:
            errors["ex_dividend"] = _err(e)

    try:
        splits = _naive_index(tk.splits)
        if len(splits):
            extra["last_split"] = {"date": splits.index[-1].date().isoformat(),
                                   "ratio": float(splits.iloc[-1])}
        floor = pd.Timestamp(today - dt.timedelta(days=HISTORY_DAYS))
        extra["splits"] = [{"date": d.date().isoformat(), "ratio": float(r)}
                           for d, r in splits.sort_index().items() if d >= floor]
    except Exception as e:
        errors["splits"] = _err(e)

    if fund:
        extra["earnings_dates"] = []
    else:
        try:
            frame = tk.get_earnings_dates(limit=EARNINGS_LIMIT)
            if frame is None or len(frame) == 0:
                raise ValueError("no earnings dates")
            idx = pd.DatetimeIndex(frame.index)
            idx = idx[~idx.isna()]
            if idx.tz is not None:
                idx = idx.tz_convert("America/New_York").tz_localize(None)
            if len(idx) == 0:
                raise ValueError("no earnings dates")
            extra["earnings_dates"] = sorted({d.date().isoformat() for d in idx.normalize()})
        except Exception as e:
            errors["earnings_dates"] = _err(e)
    return extra


def _shares(tk, inputs: dict, errors: dict) -> dict:
    """The stock's two share counts: those gather read, else those on tk's information page."""
    if inputs.get("info_read"):
        return {"shares": inputs.get("shares"), "shares_all": inputs.get("shares_all")}
    try:
        info = tk.info
        return {"shares": share_count(info.get("sharesOutstanding")),
                "shares_all": shares_outstanding(info)[0]}
    except Exception as e:
        errors["shares"] = _err(e)
        return {"shares": None, "shares_all": None}


def fetch_fundamentals(ticker: str, kind: str, ticker_factory=yf.Ticker, known=None) -> dict:
    """JSON-ready record for one ticker. Network (through ticker_factory). `known` is the
    `statements` of the cached record, for gather. Never raises on a failed field; a bad ticker
    spelling raises ValueError before any fetch."""
    t = canonical(ticker)
    today = dt.date.today()
    errors: dict = {}
    record = {"ticker": t, "kind": kind, "fetched": today.isoformat()}
    fund = kind == "etf"
    if kind != "etf":
        # the record needs no price, so gather fetches no history
        more = {} if known is None else {"known": known, "today": today}
        inputs = fair_value.gather(t, use_short_interest=False, history=False,
                                   ticker_factory=ticker_factory, **more)
        record.update({k: inputs.get(k) for k in STOCK_KEYS})
        record.update({k: inputs[k] for k in ("statements", "statement_kept") if inputs.get(k)})
        fund = inputs.get("quote_type") in FUND_TYPES
        if not fund:            # gather's errors are about the valuation, which a fund does not have
            errors.update(inputs.get("errors") or {})
    try:
        tk = ticker_factory(t)
    except Exception as e:
        tk = None
        errors["ticker"] = _err(e)
    extra = _extra(tk, kind, today, errors, fund) if tk is not None else dict.fromkeys(EXTRA_KEYS)
    if tk is not None and kind != "etf":
        extra.update(_shares(tk, inputs, errors))
    try:
        marks = price_marks(tk.history(period="1y", auto_adjust=True), today)
    except Exception:
        marks = None            # without them the record is read as it is
    if marks:
        record["price_marks"] = marks
    record["errors"] = errors
    record["extra"] = extra
    return clean_json(record)


def has_history(rec) -> bool:
    """True when rec carries all three history keys in its extra block (any value)."""
    extra = rec.get("extra") if isinstance(rec, dict) else None
    return isinstance(extra, dict) and all(k in extra for k in HISTORY_KEYS)


def carry_history(new, old):
    """A copy of new where each history field that is not a list takes the cached list from old.

    An empty list in new is a real answer and is kept. new is never mutated."""
    if not isinstance(new, dict) or not isinstance(new.get("extra"), dict):
        return new
    out = copy.deepcopy(new)
    old_extra = old.get("extra") if isinstance(old, dict) else None
    if isinstance(old_extra, dict):
        for key in HISTORY_KEYS:
            if not isinstance(out["extra"].get(key), list) and isinstance(old_extra.get(key), list):
                out["extra"][key] = copy.deepcopy(old_extra[key])
    return out


def fundamentals_path(ticker: str, cache_dir: Path) -> Path:
    return Path(cache_dir) / "fundamentals" / f"{canonical(ticker)}.json"


def load_fundamentals(ticker: str, cache_dir: Path) -> dict | None:
    """The cached record, or None when missing, unreadable or not a record for this ticker."""
    rec = read_json(fundamentals_path(ticker, cache_dir))
    return rec if isinstance(rec, dict) and rec.get("ticker") == canonical(ticker) else None
