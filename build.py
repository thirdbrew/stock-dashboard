"""Build the static site: JSON files, the page, and (in public mode) the forecast log.

    python build.py --mode public --out out --cache cache [--tickers A,B]

Order of work: blocked set, universe minus blocked, SPY closes (they set the as-of date; with the
typed holidays they set the sessions, see market_sessions), each ticker's closes and forecast, then in public mode the append of tonight's
forecasts and the grading of matured ones, the scorecard, every ticker's panels, the files, and
last the public-output check, which is the final guard before anything is published.

Exit codes of build(): 0 success; 1 the public-output check found a violation; 2 SPY closes are
unavailable, so nothing could be built (out/ is left untouched).

Only completed sessions are ever kept: the fetcher handed to load_closes is wrapped so that
the price cache never holds a half-finished bar, in either mode, and the loaded series are cut
once more (a cache written by older code). A manual daytime run can therefore neither forecast
from nor grade against a session that has not closed. Each ticker is isolated: one that fails is
listed ok false with a warning, and the build goes on. The site is written to a staging folder
beside the output folder, checked there, and swapped in only when the check passes. Paths never
depend on the current directory: the template and static files sit beside this file, and `root`
holds config/ and forecasts/.
"""

import argparse
import html
import json
import math
import os
import re
import shutil
import sys
import zlib
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import jinja2
import pandas as pd

from core.blocked import blocked_tickers
from core.data.cache import clean_json, purge_cached_files, write_json
from core.data.basis import restated
from core.data.fundamentals import load_fundamentals
from core.data.prices import download_closes, load_closes
from core.data.short_interest import load_short_interest
from core.data.universe import ETF_GROUPS, SHARE_CLASSES, load_universe
from core.events.calendar import (
    holidays, horizon_warning, load_calendar, market_events, past_events, sessions_after,
)
from core.events.moves import chart_events, typical_earnings_move
from core.forecast.bands import make_forecast
from core.forecast.cone import cone, past_brackets
from core.forecast.grader import grade_matured, pending_rows, read_grades
from core.forecast.log import (KEY, MODEL_VERSION, append_forecasts, existing_keys, forecast_rows,
                               may_write, month_file, read_log)
from core.forecast.har import HORIZONS
from core.forecast.scorecard import RULE, build_scorecard, on_grid
from core.metrics import fair_value
from core.metrics.radar import KINDS as RADAR_KINDS
from core.symbols import canonical, is_coin
# BENCHMARK, RATES_PROXY and CRYPTO_PROXY are defined in panels (the panels need them and must not
# import this module); build.BENCHMARK, build.RATES_PROXY and build.CRYPTO_PROXY are the same names.
from panels import BENCHMARK, CRYPTO_FUNDS, CRYPTO_PROXY, RATES_PROXY  # noqa: F401
from panels import COMMON_JS, Panel, TickerContext, load_panels

HERE = Path(__file__).resolve().parent
SITE_DIR = HERE / "site"
ROOT_DIR = SITE_DIR / "root"    # files of the public site's root: the manifest and the service worker
NY = ZoneInfo("America/New_York")
SCHEMA = 1
MAX_RETURNS = 1260              # five years of sessions; the page's correlation uses the last 252
LOGGED_APART = 0.0005       # a logged bound this far from the shown one is a different range (0.05 points)
CHART_KEYS = ("cone", "brackets", "events", "typical_earnings_move")
RADAR_MOVES_MAX = 50             # the most moves outside the wide range that data/radar.json lists
RADAR_COMING_DAYS = 14           # dates within this many calendar days after as_of are listed
# the columns of data/market.json, in the order of its rows
MARKET_FIELDS = ("ticker", "kind", "group", "weight", "d1", "d5", "m1", "m3", "m12", "z", "outside",
                 "vol", "beta", "fall", "yield", "vs200", "trend", "fv", "fv_conf", "fv_range", "high", "low",
                 "earnings", "dtc")
# the Fair value tab's three answers about the price against the model's range; any other answer there
# (no verdict) is no answer here
MODEL_RANGE = {fair_value.V_UNDER: "below", fair_value.V_INSIDE: "inside", fair_value.V_OVER: "above"}
MARKET_BIG = 1e6                 # no figure of the public data/market.json is this large; a company value is
SESSION_DONE = (16, 30)          # New York hour and minute from which today's bar counts as final
                                 # (a coin's day ends at midnight UTC instead)
LOG_LATE_WARNING = "forecast log not written: the run started after the next session's cutoff"
LOG_REFUSED_WARNING = "forecast log not written: the rows were refused"
LOG_DAMAGED_WARNING = "forecast log has {n} damaged line(s); they are ignored"
GRADES_DAMAGED_WARNING = "forecast grades have {n} damaged line(s); they are ignored"
BENCHMARK_STALE_WARNING = "benchmark prices were not refreshed: the latest session shown may be out of date"
DAY_IN_DOUBT_WARNING = ("the holiday calendar and the prices disagree about {day}: outcomes from that day on "
                        "are not graded yet")

SILENT_SESSIONS = 21             # later closes after which a weekday that no series has counts as closed


@dataclass(frozen=True)
class Fetchers:
    """The two network calls of a build; tests pass fakes."""
    closes: Callable = download_closes
    short_interest: Callable = fair_value.fetch_short_interest


@dataclass
class Shared:
    """Everything the tickers of one build have in common."""
    mode: str
    as_of: date
    sessions: list[date]                # up to a day in doubt, if there is one (market_sessions)
    spy_closes: pd.Series
    short_interest: dict | None
    grades: pd.DataFrame
    scorecard: dict
    first_date: date | None
    cache_dir: Path
    fetchers: Fetchers
    blocked: set[str]
    started: datetime
    closes: dict = field(default_factory=dict)         # ticker -> loaded series or None
    forecasts: dict = field(default_factory=dict)      # ticker -> make_forecast result
    log: pd.DataFrame = field(default_factory=pd.DataFrame)    # the forecast log, as with_scores read it
    benchmark_fresh: bool = True        # False when SPY's prices were not refreshed (cache used)
    rates_closes: pd.Series | None = None    # the rates proxy's completed-session closes, or None
    crypto_closes: pd.Series | None = None   # the bitcoin measure's completed-session closes, or None


# ---------------------------------------------------------------- prices and sessions

def completed_sessions(closes: pd.Series, started: datetime, coin: bool = False) -> pd.Series:
    """Drop every bar dated after started's New York date, and the bar dated on that date too
    unless New York time is 16:30 or later. A coin's bar lasts a whole UTC day, so for a coin
    every bar from started's UTC date on is dropped."""
    if started.tzinfo is None or started.utcoffset() is None:
        raise ValueError("started must be timezone-aware")
    day = pd.DatetimeIndex(closes.index).normalize()
    if coin:
        return closes[day < pd.Timestamp(started.astimezone(timezone.utc).date())]
    ny = started.astimezone(NY)
    today = pd.Timestamp(ny.date())
    keep = day <= today if (ny.hour, ny.minute) >= SESSION_DONE else day < today
    return closes[keep]


def completed_fetchers(fetchers: Fetchers, clock: Callable[[], datetime]) -> Fetchers:
    """Fetchers whose closes are cut to completed sessions at the moment of each fetch, before
    load_closes validates and caches them: the price cache never holds a partial bar."""
    inner = fetchers.closes

    def fetch(ticker: str) -> pd.Series:
        return completed_sessions(inner(ticker), clock(), is_coin(ticker))

    return replace(fetchers, closes=fetch)


def load_series_checked(ticker: str, cache_dir: Path, fetchers: Fetchers, mode: str,
                        started: datetime) -> tuple[pd.Series | None, bool]:
    """What load_series returns, and whether the fetch gave the data (False when the cached
    history was used instead)."""
    closes, fresh = load_closes(ticker, cache_dir, fetchers.closes)
    if closes is None or len(closes) == 0:
        return None, fresh
    closes = completed_sessions(closes, started, is_coin(ticker))
    return (closes if len(closes) else None), fresh


def load_series(ticker: str, cache_dir: Path, fetchers: Fetchers, mode: str,
                started: datetime) -> pd.Series | None:
    """The ticker's completed-session closes, or None when there are none. The cut is applied in
    every mode and again after loading, which covers a cache written by older code."""
    return load_series_checked(ticker, cache_dir, fetchers, mode, started)[0]


def _forecast_days(root: Path) -> tuple[set[date], set[tuple[date, int, date]]]:
    """What the forecast files say about sessions: the days that were one (a forecast was logged for
    them, or they were an outcome date), and the (date, horizon, outcome date) of every grade."""
    days = {date.fromisoformat(d) for d in read_log(root)["date"].unique()}
    g = read_grades(root)[["date", "horizon", "outcome_date"]].drop_duplicates()
    spans = {(date.fromisoformat(d), int(h), date.fromisoformat(o))
             for d, h, o in g.itertuples(index=False)}
    return days.union(*((d, o) for d, _h, o in spans)), spans


def _counted_before(d: date, sessions: list[date], open_days: list[date], sure: set[date],
                    spans: Iterable[tuple[date, int, date]]) -> bool | None:
    """Whether the grades already written took d for a session; None when they do not say.

    `sessions` are the settled ones before d, `open_days` the weekdays from d on without a typed
    holiday, `sure` the days known to be sessions. A grade that reaches over d says by its horizon
    how many of the open days up to its outcome date it left out: none, or every unsure one, d
    among them. Any other number does not tell which."""
    left_out = False
    for made, h, outcome in spans:
        if made < d < outcome:
            ahead = open_days[:bisect_right(open_days, outcome)]
            unused = len(sessions) - bisect_right(sessions, made) + len(ahead) - h
            if unused == 0:
                return True
            left_out = left_out or unused == sum(x not in sure for x in ahead)
    return False if left_out else None


def market_sessions(spy: pd.Series, others: Iterable[pd.Series | None],
                    root: Path) -> tuple[list[date], date | None]:
    """(the sessions up to the first day in doubt, that day or None).

    The price source loses a day now and then, for SPY alone or for nearly every ticker, and gives
    it back days later. Taken for no session, such a day would move every outcome date and the
    scoring grid by one, and a grade is never rewritten. So from the first typed holiday to the end
    of the last typed year the sessions up to SPY's last close are the weekdays without a typed
    holiday, and the prices only confirm them. Outside those years, or without a calendar that can
    be read, the sessions are the dates of SPY's closes.

    A weekday without a typed holiday is a session when SPY has a close. One that SPY lacks stays
    what the forecast files already took it for, so a day lost long after it changes nothing. A new
    one is a session when more than half of the `others` that cover it have it, and is taken for a
    closure nobody typed when no series has it after SILENT_SESSIONS later closes. A typed holiday
    that SPY and most others traded on is not believed. Any other disagreement leaves the day in
    doubt, and the list ends before it, so that the outcomes from there on wait."""
    own = [d.date() for d in spy.index]
    try:
        closed = holidays(load_calendar(Path(root) / "config" / "calendar.csv"))
    except Exception:
        closed = set()
    if not closed:
        return own, None
    first, last = min(closed), date(max(closed).year, 12, 31)
    traded = set(own)
    indexes = [s.index for s in others if s is not None and len(s)]
    days = [d.date() for d in pd.bdate_range(max(first, own[0]), min(last, own[-1]))]
    days = [d for d in days if d not in closed]
    logged = spans = None
    out: list[date] = []
    for d in sorted(traded.union(days)):
        if not first <= d <= last:
            out.append(d)
            continue
        if d.weekday() >= 5:
            continue
        if d in traded and d not in closed:
            out.append(d)
            continue
        day = pd.Timestamp(d)
        have = [day in index for index in indexes if index[0] <= day <= index[-1]]
        most = 2 * sum(have) > len(have)
        if d in closed:
            if most:
                return out, d
            continue
        if logged is None:                              # read only on a night that needs it
            logged, spans = _forecast_days(root)
        before = d in logged or _counted_before(d, out, days[bisect_left(days, d):],
                                                traded | logged, spans)
        if before or (before is None and most):
            out.append(d)
        elif before is None and (any(have) or not have
                                 or len(own) - bisect_right(own, d) < SILENT_SESSIONS):
            return out, d
    return out, None


# ---------------------------------------------------------------- shared inputs

def _json_checked(obj):
    """obj itself, after proving it serialises (as write_json will write it) without NaN."""
    json.dumps(clean_json(obj), allow_nan=False, ensure_ascii=False)
    return obj


def empty_scorecard(as_of: date, first_date: date | None, ungraded_matured: int = 0) -> dict:
    """The scorecard.json content with no horizons: the shape every failure and every empty
    start falls back to, so that build and local mode cannot differ."""
    return {"rule": RULE, "as_of": as_of.isoformat(),
            "first_forecast_date": first_date.isoformat() if first_date is not None else None,
            "horizons": {}, "ungraded_matured": ungraded_matured}


def index_payload(started: datetime, as_of: date | None, mode: str, panels: list[Panel],
                  rows: Sequence[dict], warnings: Sequence[str],
                  payloads: Mapping[str, dict] | None = None) -> dict:
    """The content of data/index.json, for the build and for local mode alike, so that a key
    added here reaches both. `payloads` (ticker to its file content) gives each ticker's as_of
    and ok; without one every ticker is listed as ok with no as_of."""
    def entry(row: dict) -> dict:
        mine = (payloads or {}).get(row["ticker"])
        return {"ticker": row["ticker"], "name": row["name"], "kind": row["kind"],
                "as_of": mine["as_of"] if mine else None, "ok": mine["ok"] if mine else True}

    return {
        "schema": SCHEMA,
        "built_at": started.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": as_of.isoformat() if as_of is not None else None,
        "mode": mode, "model_version": MODEL_VERSION,
        "panels": [{"id": p.id, "title": p.title} for p in panels],
        "tickers": [entry(r) for r in rows],
        "warnings": list(warnings),
    }


def calendar_payload(root: Path, today: date, warnings: list[str],
                     last_session: date | None = None) -> dict:
    """The content of data/calendar.json. The horizon note, or a warning that the calendar failed
    (naming the exception type only), is appended to `warnings`; a calendar that cannot be read
    gives the empty shape. `sessions_ahead` counts from the last completed session (from today
    when none is given), skipping weekends and the typed holidays."""
    try:
        rows = load_calendar(Path(root) / "config" / "calendar.csv")
        note = horizon_warning(rows, today)
        if note:
            warnings.append(note)
        hol = holidays(rows)
        events = _json_checked(market_events(today, rows))
        past = _json_checked(past_events(today, rows))
        hol_days = sorted(d.isoformat() for d in hol)
        ahead = [d.isoformat() for d in sessions_after(last_session or today, hol)]
    except Exception as exc:
        events, hol_days, past, ahead = [], [], [], []
        warnings.append(f"calendar failed: {type(exc).__name__}")
    return {"as_of": today.isoformat(), "events": events, "holidays": hol_days,
            "past": past, "sessions_ahead": ahead}


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _radar_date(x) -> date | None:
    try:
        return date.fromisoformat(x) if isinstance(x, str) else None
    except ValueError:
        return None


def radar_payload(as_of: date | None, payloads: Mapping[str, dict]) -> dict:
    """The content of data/radar.json, gathered from the radar block of every ticker file, for the
    build and for local mode alike. A ticker file that is not ok, has no radar block, or has an
    as_of other than the given one (a ticker that lags the build) adds nothing. Every number is a ratio, a return or a count; no price level and no key `local`
    or `price`. With no as_of, or no payloads, it is the same shape with zeros and empty lists."""
    out = {"as_of": as_of.isoformat() if as_of is not None else None, "tickers": 0,
           "outside68": 0, "outside95": 0, "moves": [], "conditions": [], "earnings": [],
           "ex_dividends": []}
    if as_of is None or not payloads:
        return out
    last = as_of + timedelta(days=RADAR_COMING_DAYS)
    moves, found, earnings, dividends = [], [], [], []
    for t, payload in payloads.items():
        fresh = (isinstance(payload, dict) and payload.get("ok") is True
                 and payload.get("as_of") == out["as_of"])
        panels = payload.get("panels") if fresh else None
        block = panels.get("radar") if isinstance(panels, dict) else None
        if not isinstance(block, dict):
            continue
        move = block.get("move")
        if (isinstance(move, dict) and _finite(move.get("z")) and _finite(move.get("ret"))
                and move.get("outside") in (0, 68, 95)):
            out["tickers"] += 1
            if move["outside"] in (68, 95):
                out["outside68"] += 1
            if move["outside"] == 95:
                out["outside95"] += 1
                moves.append({"ticker": t, "ret": move["ret"], "z": move["z"]})
        names = block.get("conditions")
        for kind in names if isinstance(names, list) else []:
            if kind in RADAR_KINDS:
                found.append({"ticker": t, "kind": kind})
        coming = block.get("earnings")
        d = _radar_date(coming.get("date") if isinstance(coming, dict) else None)
        if d is not None and as_of < d <= last:
            earnings.append({"ticker": t, "date": d.isoformat()})
        d = _radar_date(block.get("ex_dividend"))
        if d is not None and as_of < d <= last:
            dividends.append({"ticker": t, "date": d.isoformat()})
    out["moves"] = sorted(moves, key=lambda m: (-abs(m["z"]), m["ticker"]))[:RADAR_MOVES_MAX]
    out["conditions"] = sorted(found, key=lambda c: (RADAR_KINDS.index(c["kind"]), c["ticker"]))
    out["earnings"] = sorted(earnings, key=lambda e: (e["date"], e["ticker"]))
    out["ex_dividends"] = sorted(dividends, key=lambda e: (e["date"], e["ticker"]))
    return out


def _block_of(payload: dict, name: str):
    """The named block of a ticker file, or None when the file or the block is not a dict."""
    panels = payload.get("panels")
    block = panels.get(name) if isinstance(panels, dict) else None
    return block if isinstance(block, dict) else None


def _number_or_none(block, key):
    """block[key] when it is a finite number, else None (a missing block or key, NaN, a string)."""
    value = block.get(key) if isinstance(block, dict) else None
    return value if _finite(value) else None


def crypto_payload(as_of: date | None, payloads: Mapping[str, dict],
                   funds: Sequence[tuple[str, str]] | None = None) -> dict:
    """The content of data/crypto.json: one row per crypto fund, gathered from the fund's own
    ticker file, for the build and for local mode alike. `funds` is a list of (ticker, coin); None
    means CRYPTO_FUNDS (looked up when called). A fund whose file is missing, is not ok, or has an
    as_of other than the given one (a fund that lags the build) is left out, never shown with old
    numbers. A row holds the radar block's move, the compare block's returns, volatility and
    drawdown, and the five-session 68% range of the bands block; a value that is missing or not a
    finite number is None. Nothing is computed from prices here and nothing is rounded again; no
    price level and no key `local` or `price`. With no as_of the list is empty."""
    funds = CRYPTO_FUNDS if funds is None else funds
    out = {"as_of": as_of.isoformat() if as_of is not None else None, "proxy": CRYPTO_PROXY,
           "funds": []}
    if as_of is None:
        return out
    for ticker, coin in funds:
        payload = payloads.get(ticker)
        if not (isinstance(payload, dict) and payload.get("ok") is True
                and payload.get("as_of") == out["as_of"]):
            continue
        compare = _block_of(payload, "compare")
        radar = _block_of(payload, "radar")
        bands = _block_of(payload, "bands")
        five = bands.get("5") if bands is not None else None
        name = payload.get("name")
        out["funds"].append({
            "ticker": ticker, "name": name if isinstance(name, str) else ticker, "holds": coin,
            "move": _number_or_none(radar.get("move") if radar is not None else None, "ret"),
            "ret_1m": _number_or_none(compare, "ret_1m"),
            "ret_3m": _number_or_none(compare, "ret_3m"),
            "ret_12m": _number_or_none(compare, "ret_12m"),
            "vol_1y": _number_or_none(compare, "vol_1y"),
            "max_drawdown": _number_or_none(compare, "max_drawdown"),
            "lo68": _number_or_none(five, "lo68"), "hi68": _number_or_none(five, "hi68")})
    return out


def _shares_of(record: dict, ticker: str, own_class: bool) -> float | None:
    """The share count of a weekly record: of all classes, or of the listed class alone. A record
    from before a count was kept gives the next best: the listed class's, then the count its
    fair-value base was made with. That one is not used when it came from another listing's page,
    nor for one class of two when it counts all of them."""
    extra, base = record.get("extra"), record.get("base")
    counts = [] if own_class else [_number_or_none(extra, "shares_all")]
    counts.append(_number_or_none(extra, "shares"))
    if record.get("fund_ticker", ticker) == ticker and isinstance(base, dict) and (
            not own_class or base.get("shares_source") == "info"):
        counts.append(_number_or_none(base, "shares"))
    return next((n for n in counts if n is not None and n > 0), None)


def company_sizes(rows: Sequence[dict], prices: Mapping[str, float], cache_dir: Path,
                  closes: Mapping[str, pd.Series] | None = None) -> dict[str, dict]:
    """{ticker: {"price": last close, "value": company value}} for market_payload, from the last
    closes given and the weekly records in the cache. The company value is the shares of all classes
    times the last close; where both listed classes of one company are among the rows, each has the
    value of its own class, so that nothing counts twice (SHARE_CLASSES). `value` is None for a fund,
    without a share count and without a price. With the histories in `closes` a share count from
    before a stock split is put on the new shares."""
    listed = {row["ticker"] for row in rows}
    paired = {t for pair in SHARE_CLASSES if listed.issuperset(pair) for t in pair}
    out = {}
    for row in rows:
        t = row["ticker"]
        price = prices.get(t)
        price = price if _finite(price) and price > 0 else None
        value = None
        if row["kind"] != "etf" and price is not None:
            record = restated(load_fundamentals(t, cache_dir), (closes or {}).get(t))
            shares = _shares_of(record or {}, t, t in paired)
            value = shares * price if shares is not None else None
        out[t] = {"price": price, "value": value}
    return out


def _as_is(block, key) -> float | None:
    """The block's own number, never rounded here: the page rounds it once, as the ticker's tabs round
    theirs, so that both show the same digits. Only a negative zero loses its sign."""
    value = _number_or_none(block, key)
    return None if value is None else value + 0.0


def _market_row(row: dict, payload: dict, as_of: str) -> dict:
    """One name's figures for data/market.json, by field; its weight is set by market_payload."""
    radar, compare, trend, fair, position = (
        _block_of(payload, name) or {} for name in ("radar", "compare", "trend", "fair_value",
                                                    "positioning"))
    move, extreme, coming = (radar.get(k) if isinstance(radar.get(k), dict) else {}
                             for k in ("move", "extreme", "earnings"))
    # with fewer than 252 sessions the block says neither high nor low: that is not a "no"
    judged = (_number_or_none(extreme, "sessions") or 0) > 0
    vs_base = _number_or_none(fair, "vs_base")               # percent points in the block
    next_report = _radar_date(coming.get("date"))
    confidence = fair.get("confidence")
    return {
        "ticker": row["ticker"], "kind": "etf" if row["kind"] == "etf" else "stock",
        "group": (ETF_GROUPS.get(row["ticker"]) if row["kind"] == "etf" else row.get("sector")) or None,
        "weight": None,
        "d1": _as_is(move, "ret"), "d5": _as_is(radar.get("rise"), "ret"),
        "m1": _as_is(compare, "ret_1m"), "m3": _as_is(compare, "ret_3m"), "m12": _as_is(compare, "ret_12m"),
        "z": _as_is(move, "z"), "outside": move.get("outside") if move.get("outside") in (0, 68, 95) else None,
        "vol": _as_is(compare, "vol_1y"), "beta": _as_is(compare, "beta"),
        "fall": _as_is(compare, "max_drawdown"), "yield": _as_is(compare, "yield"),
        "vs200": _as_is(trend, "vs_200d"),
        "trend": trend.get("state") if trend.get("state") in ("rising", "mixed", "falling") else None,
        "fv": None if vs_base is None else vs_base / 100 + 0.0,
        "fv_conf": confidence if vs_base is not None and confidence in ("high", "medium", "low") else None,
        "fv_range": MODEL_RANGE.get(fair.get("verdict")) if isinstance(fair.get("verdict"), str) else None,
        "high": extreme.get("high") is True if judged else None,
        "low": extreme.get("low") is True if judged else None,
        "earnings": next_report.isoformat() if next_report and next_report.isoformat() > as_of else None,
        "dtc": _as_is(position, "percentile"),
    }


def market_payload(as_of: date | None, rows: Sequence[dict], payloads: Mapping[str, dict],
                   sizes: Mapping[str, dict], mode: str) -> dict:
    """The content of data/market.json: one row of figures for every name of `rows`, gathered from
    the names' own ticker files, for the build and for local mode alike. A name whose file is not
    ok, or has an as_of other than the given one, is listed in `left_out` instead. Every figure is
    the one the page's tabs show, not rounded; a figure that is missing or not finite is None, and nothing is computed from prices here except `weight`: the stock's share, in percent,
    of the summed company value of the stocks listed, from `sizes` (company_sizes). Dollar figures
    exist in local mode only, under the key `local`: last close and company value (a fund's total
    assets) in the order of the rows. With no as_of it is the same shape with empty lists."""
    out = {"as_of": as_of.isoformat() if as_of is not None else None, "left_out": [],
           "fields": list(MARKET_FIELDS), "rows": []}
    found, prices, values = [], [], []
    for row in rows if as_of is not None else ():
        t = row["ticker"]
        payload = payloads.get(t)
        if not (isinstance(payload, dict) and payload.get("ok") is True
                and payload.get("as_of") == out["as_of"]):
            out["left_out"].append(t)
            continue
        size = sizes.get(t)
        fund = row["kind"] == "etf"
        found.append(_market_row(row, payload, out["as_of"]))
        prices.append(_number_or_none(size, "price"))
        values.append(_number_or_none(_block_of(payload, "compare"), "total_assets") if fund
                      else _number_or_none(size, "value"))
    total = sum(v for r, v in zip(found, values) if r["kind"] == "stock" and v is not None)
    for r, v in zip(found, values):
        if r["kind"] == "stock" and v is not None and total > 0:
            r["weight"] = round(100 * v / total, 3)
    out["rows"] = [[r[name] for name in MARKET_FIELDS] for r in found]
    if mode == "local":
        out["local"] = {"price": prices, "value": values}
    return out


def with_scores(shared: Shared, root: Path, warnings: list[str] | None = None) -> Shared:
    """A copy of shared with grades, first forecast date and scorecard read from the log files.

    A file that cannot be read raises (a broken public log must stop the build). A scorecard that
    cannot be computed or written as JSON becomes one with empty horizons, and a warning naming
    the exception type when `warnings` is given. A line of a log or grades file with the wrong number
    of fields is skipped wherever it is, with one warning per file (the file is never rewritten);
    a wrong header or a right-sized line with a bad value raises. The scorecard
    also carries `ungraded_matured`:
    the number of log rows whose outcome date is a known session but which have no grade."""
    bad_grades: dict[str, int] = {}
    bad_log: dict[str, int] = {}
    grades = read_grades(root, bad_grades)
    log = read_log(root, bad_log)
    if warnings is not None:
        warnings.extend(LOG_DAMAGED_WARNING.format(n=n) for n in bad_log.values())
        warnings.extend(GRADES_DAMAGED_WARNING.format(n=n) for n in bad_grades.values())
    first = date.fromisoformat(str(log["date"].min())) if len(log) else None
    pending = len(pending_rows(log, grades, shared.sessions))
    try:
        card = _json_checked(build_scorecard(grades, first, shared.as_of, shared.sessions))
        card["ungraded_matured"] = pending
    except Exception as exc:
        card = empty_scorecard(shared.as_of, first, pending)
        if warnings is not None:
            warnings.append(f"scorecard failed: {type(exc).__name__}")
    return replace(shared, grades=grades, first_date=first, scorecard=card, log=log)


def prepare_shared(mode: str, cache_dir: Path, root: Path, fetchers: Fetchers, blocked: set[str],
                   started: datetime | None = None) -> Shared | None:
    """SPY closes, sessions, short interest and the scorecard as the log files stand now.

    None when SPY closes are unavailable. Pass fetchers wrapped with completed_fetchers(), so that
    the price cache never holds a partial bar.
    """
    if mode not in ("public", "local"):
        raise ValueError(f"mode must be 'public' or 'local', not {mode!r}")
    started = started or datetime.now(NY)
    cache_dir = Path(cache_dir)
    spy, spy_fresh = load_series_checked("SPY", cache_dir, fetchers, mode, started)
    if spy is None:
        return None
    rates = None                        # the rates block says "unavailable"; nothing else stops
    if RATES_PROXY not in blocked:      # a blocked name is never fetched
        try:
            rates = load_series(RATES_PROXY, cache_dir, fetchers, mode, started)
        except Exception:
            rates = None
    crypto = None                       # the crypto block says "unavailable"; nothing else stops
    if CRYPTO_PROXY not in blocked:     # a blocked name is never fetched
        try:
            crypto = load_series(CRYPTO_PROXY, cache_dir, fetchers, mode, started)
        except Exception:
            crypto = None
    sessions, _doubt = market_sessions(spy, (rates, crypto), root)
    si, _fresh = load_short_interest(started.astimezone(NY).date(), cache_dir,
                                     fetch=fetchers.short_interest)
    shared = Shared(mode=mode, as_of=spy.index[-1].date(), sessions=sessions, spy_closes=spy,
                    short_interest=si, grades=pd.DataFrame(), scorecard={}, first_date=None,
                    cache_dir=cache_dir, fetchers=fetchers, blocked=set(blocked), started=started,
                    benchmark_fresh=spy_fresh, rates_closes=rates, crypto_closes=crypto)
    shared.closes["SPY"] = spy
    if rates is not None:
        shared.closes[RATES_PROXY] = rates      # the build does not fetch the proxy a second time
    if crypto is not None:
        shared.closes[CRYPTO_PROXY] = crypto    # nor the bitcoin measure
    return with_scores(shared, Path(root))


def select_rows(root: Path, blocked: set[str], tickers: Sequence[str] | None) -> list[dict]:
    """Universe rows minus blocked; with `tickers`, just those (unknown ones as stocks)."""
    universe = load_universe(Path(root) / "config" / "universe.csv", blocked)
    if tickers is None:
        return universe
    known = {r["ticker"]: r for r in universe}
    rows, seen = [], set()
    for t in tickers:
        c = canonical(t)
        if c in blocked or c in seen:
            continue
        seen.add(c)
        rows.append(known.get(c) or {"ticker": c, "name": c, "kind": "stock"})
    return rows


# ---------------------------------------------------------------- one ticker

def _ticker_grades(ticker: str, shared: Shared) -> pd.DataFrame:
    """This ticker's graded rows that lie on the scoring grid of their horizon."""
    g = shared.grades
    mine = g[g["ticker"] == ticker]
    if mine.empty or shared.first_date is None:
        return mine.iloc[0:0]
    parts = []
    for h in HORIZONS:
        rows = mine[mine["horizon"] == h]
        if rows.empty:
            continue
        dates = rows["date"].map(date.fromisoformat)
        keep = on_grid(set(dates), shared.first_date, h, shared.sessions)
        parts.append(rows[dates.isin(keep)])
    return pd.concat(parts, ignore_index=True) if parts else mine.iloc[0:0]


def _context(row: dict, shared: Shared, closes: pd.Series, forecast: dict | None) -> TickerContext:
    t = row["ticker"]
    return TickerContext(
        ticker=t, name=row["name"], kind=row["kind"], mode=shared.mode,
        as_of=closes.index[-1].date(), closes=closes, spy_closes=shared.spy_closes,
        fundamentals=restated(load_fundamentals(t, shared.cache_dir), closes),
        short_interest=shared.short_interest,
        forecast=forecast, grades=_ticker_grades(t, shared), rates_closes=shared.rates_closes,
        crypto_closes=shared.crypto_closes)


def _closes_of(row: dict, shared: Shared) -> pd.Series | None:
    t = row["ticker"]
    if t not in shared.closes:
        shared.closes[t] = load_series(t, shared.cache_dir, shared.fetchers, shared.mode,
                                       shared.started)
    return shared.closes[t]


def _forecast_of(row: dict, shared: Shared, closes: pd.Series) -> dict | None:
    t = row["ticker"]
    if t not in shared.forecasts:
        shared.forecasts[t] = make_forecast(closes)
    return shared.forecasts[t]


def _returns(closes: pd.Series) -> tuple[list[float], list[str]]:
    r = closes.pct_change().dropna().iloc[-MAX_RETURNS:]
    return [round(float(x), 6) + 0.0 for x in r.to_numpy()], [d.date().isoformat() for d in r.index]


def failed_payload(row: dict, mode: str, panels: list[Panel]) -> dict:
    """The file of a ticker that could not be built: ok false, every panel and the chart null."""
    payload = {"schema": SCHEMA, "ticker": row["ticker"], "name": row["name"],
               "kind": row["kind"], "as_of": None, "ok": False, "mode": mode, "returns": [],
               "returns_from": None, "return_dates": [], "panels": {p.id: None for p in panels}, "chart": None}
    if mode == "local":
        payload["price"] = None
    return payload


def _sigma(forecast: dict | None, horizon: int) -> float | None:
    """The forecast's sigma of one horizon; None when the forecast, the horizon or the sigma is missing."""
    rec = forecast.get(horizon) if isinstance(forecast, dict) else None
    return rec.get("sigma") if isinstance(rec, dict) else None


def logged_other(ticker: str, as_of: date, forecast: dict[int, dict] | None,
                 log: pd.DataFrame) -> tuple[int, ...]:
    """The horizons for which the log already holds a range of the ticker for the session `as_of` that
    is not the one of `forecast`: a bound differs by LOGGED_APART or more. An earlier run wrote it, its
    source had other closes then, and it is the one that is graded. A log with two rows for one key
    counts with the first, as the grader does."""
    if not forecast or log.empty:
        return ()
    day = log[log["date"] == as_of.isoformat()]
    mine = day[day["ticker"] == ticker].drop_duplicates("horizon").set_index("horizon")
    return tuple(h for h, rec in forecast.items() if h in mine.index
                 and any(round(abs(float(mine.at[h, k]) - rec[k]), 6) >= LOGGED_APART
                         for k in ("lo68", "hi68", "lo95", "hi95")))


def chart_block(ctx: TickerContext, forecast: dict[int, dict] | None, shared: Shared) -> dict:
    """What the page draws for one ticker: the cone from this run's two sigmas, the past monthly
    brackets from the log, the dated events and the typical earnings move. Every number is a
    fraction; there is no price level and no key `local` or `price`. It can raise (a damaged log
    date); ticker_payload turns that into a null chart."""
    events = chart_events(ctx.fundamentals, ctx.closes, ctx.as_of)
    return {"cone": cone(_sigma(forecast, 5), _sigma(forecast, 21)),
            "brackets": past_brackets(shared.log, ctx.ticker, shared.first_date, shared.sessions,
                                      shared.as_of),
            "events": events,
            "typical_earnings_move": typical_earnings_move(events)}


def ticker_payload(row: dict, shared: Shared, panels: list[Panel],
                   warnings: list[str] | None = None) -> tuple[dict, dict[int, dict] | None]:
    """(the ticker's JSON file content, its forecast). A panel whose compute raises gets a null
    block, and a chart block that raises gives a null chart; with `warnings` given, each adds a
    warning naming the panel or the chart, the ticker and the exception type (never its message,
    which could carry a path)."""
    t = row["ticker"]
    closes = _closes_of(row, shared)
    head = {"schema": SCHEMA, "ticker": t, "name": row["name"], "kind": row["kind"]}
    if closes is None:
        return failed_payload(row, shared.mode, panels), None
    forecast = _forecast_of(row, shared, closes)
    ctx = _context(row, shared, closes, forecast)
    ctx = replace(ctx, logged_other=logged_other(t, ctx.as_of, forecast, shared.log))
    blocks = {}
    for p in panels:
        try:
            blocks[p.id] = p.compute(ctx)
        except Exception as exc:
            blocks[p.id] = None
            if warnings is not None:
                warnings.append(f"panel {p.id} failed for {t}: {type(exc).__name__}")
    try:
        chart = chart_block(ctx, forecast, shared)
    except Exception as exc:
        chart = None
        if warnings is not None:
            warnings.append(f"chart failed for {t}: {type(exc).__name__}")
    returns, dates = _returns(closes)
    start = closes.index[-len(returns) - 1].date().isoformat()      # the close the first return is from
    payload = {**head, "as_of": ctx.as_of.isoformat(), "ok": True, "mode": shared.mode,
               "returns": returns, "returns_from": start, "return_dates": dates, "panels": blocks, "chart": chart}
    if shared.mode == "local":
        payload["price"] = float(closes.iloc[-1])
    return payload, forecast


def _local_numbers(obj, inside: bool = False) -> Iterator[float]:
    """Every number under a "local" key anywhere in obj."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _local_numbers(v, inside or k == "local")
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _local_numbers(v, inside)
    elif inside and isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield float(obj)


def price_levels(row: dict, shared: Shared, panels: list[Panel]) -> list[float]:
    """The ticker's last close plus every price level its panels would show in local mode."""
    closes = _closes_of(row, shared)
    if closes is None:
        return []
    levels = [float(closes.iloc[-1])]
    ctx = replace(_context(row, shared, closes, _forecast_of(row, shared, closes)), mode="local")
    for p in panels:
        try:
            levels.extend(_local_numbers(p.compute(ctx)))
        except Exception:
            continue            # a panel that fails is reported by ticker_payload
    return [v for v in levels if v == v and abs(v) != float("inf")]


# ---------------------------------------------------------------- the page

def render_page(panels: list[Panel], mode: str) -> str:
    """index.html: controls, status, warnings, every panel's template in order, the footer."""
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(SITE_DIR / "templates")),
                             autoescape=True, keep_trailing_newline=True)
    return env.get_template("index.html.j2").render(panels=panels, common_js=COMMON_JS, mode=mode)


# ---------------------------------------------------------------- the public-output check

_WORDS = re.compile(r"\b(?:buy|sell|buying|selling|price target)\b", re.IGNORECASE)
_ALLOWED = re.compile(r"not a buy (?:list|signal)", re.IGNORECASE)
_ARROW_CODES = r"21[9a-f][0-9a-f]|2b0[0-9a-f]|2b1[01]|25b[2-5]|25b[c-f]"
_ARROWS = re.compile("[\u2190-\u21ff\u2b00-\u2b11\u25b2-\u25b5\u25bc-\u25bf]")
# a JavaScript escape or a CSS escape of an arrow code point, as it is written in source text
_ARROW_ESCAPES = re.compile(r"\\u\{?0*(?:" + _ARROW_CODES + r")\}?|\\0{0,4}(?:" + _ARROW_CODES
                            + r")(?![0-9a-f])", re.IGNORECASE)
_PAGE_SUFFIXES = (".html", ".js", ".css")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_KINDS = (b"IHDR", b"IDAT", b"IEND")
_LEVEL_DECIMALS = (6, 4, 2)
_FORBIDDEN_KEYS = ("local", "price")


def _js_unescape(text: str) -> str:
    """Text with JavaScript \\uXXXX and \\u{X...} escapes replaced by the characters they name."""
    def one(m):
        try:
            return chr(int(m.group(1) or m.group(2), 16))
        except (ValueError, OverflowError):
            return m.group(0)

    return re.sub(r"\\u(?:([0-9a-fA-F]{4})|\{([0-9a-fA-F]{1,6})\})", one, text)


def _png_problem(data: bytes) -> str | None:
    """None when `data` is a well-formed PNG made of image data alone: the signature, then chunks
    (4-byte length, 4-byte type, data, CRC32 of type and data) that run to the last byte, IHDR of 13
    bytes first, one or more IDAT, and IEND of no bytes last. Otherwise the problem: "is not a PNG
    image" for anything malformed, "has a chunk other than image data" for a well-formed chunk of
    another type (a text chunk, for instance). Never raises, whatever the bytes."""
    bad = "is not a PNG image"
    if not data.startswith(_PNG_SIGNATURE):
        return bad
    pos, chunks = len(_PNG_SIGNATURE), []
    while pos < len(data):
        if len(data) - pos < 12:
            return bad
        size = int.from_bytes(data[pos:pos + 4], "big")
        end = pos + 12 + size
        if end > len(data):
            return bad
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]
        if int.from_bytes(data[end - 4:end], "big") != zlib.crc32(kind + body) & 0xFFFFFFFF:
            return bad
        chunks.append((kind, size))
        pos = end
    if not chunks or chunks[0] != (b"IHDR", 13) or chunks[-1] != (b"IEND", 0):
        return bad
    core = [kind for kind, _ in chunks if kind in _PNG_KINDS]
    if core != [b"IHDR"] + [b"IDAT"] * (len(core) - 2) + [b"IEND"] or len(core) < 3:
        return bad
    return None if len(core) == len(chunks) else "has a chunk other than image data"


def _reject_constant(name: str):
    raise ValueError("non-finite constant " + name)


def _strings(obj) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def _without_names(obj, names: frozenset[str]):
    """obj with every value of a `name` key that is exactly one of `names` replaced by "": the
    company names of the universe, which are the only strings the word test lets through."""
    if isinstance(obj, dict):
        return {k: ("" if k == "name" and isinstance(v, str) and v in names
                    else _without_names(v, names)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_without_names(v, names) for v in obj]
    return obj


def _keys(obj) -> Iterator[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


def _floats(obj) -> Iterator[float]:
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _floats(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _floats(v)
    elif isinstance(obj, float):
        yield obj


def _numbers(obj) -> Iterator[float]:
    """Every number of a parsed JSON value, whole ones too."""
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _numbers(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield obj


def _has_level(obj, levels: Iterable[float]) -> bool:
    """True when obj holds a non-integer number equal to one of the price levels as the site would
    round it (whole numbers are skipped, so counts cannot collide with a round price)."""
    want = {round(float(v), d) for v in levels for d in _LEVEL_DECIMALS}
    return any(not x.is_integer() and round(x, 6) in want for x in _floats(obj))


def _finra_days_to_cover(short_interest: dict | None,
                         tickers: Iterable[str]) -> dict[str, float | None]:
    """{ticker: its days to cover in FINRA's file, None without a row there}. A ticker is looked up
    as the Positioning panel does it: as written, then with a dot for a dash, then the other way
    round, and the first row of a symbol counts. A row that is no row is passed over: this runs for
    the whole site at once, so it must not raise where a panel would fail for itself."""
    first: dict[str, float] = {}
    for r in (short_interest or {}).get("rows") or []:
        if isinstance(r, dict) and isinstance(r.get("symbol"), str):
            first.setdefault(r["symbol"], r.get("dtc"))
    return {t: next((first[s] for s in (t, t.replace("-", "."), t.replace(".", "-")) if s in first),
                    None) for t in tickers}


def _without_days_to_cover(parsed, own: float | None):
    """A ticker's file without the days to cover of its Positioning block when that number is `own`,
    the ticker's figure in FINRA's file; otherwise the file as it is."""
    block = _block_of(parsed, "positioning") if isinstance(parsed, dict) else None
    if own is None or block is None or block.get("dtc") != own:
        return parsed
    return {**parsed, "panels": {**parsed["panels"], "positioning": {**block, "dtc": None}}}


def _blocked_pattern(blocked: set[str]) -> re.Pattern | None:
    if not blocked:
        return None
    names = "|".join(re.escape(b) for b in sorted(blocked, key=len, reverse=True))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + names + r")(?![A-Za-z0-9])")


def _text(x) -> bool:
    return isinstance(x, str) and x != ""


def _day(x) -> bool:
    return isinstance(x, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", x) is not None and _radar_date(x) is not None


def _one_of(*values) -> Callable[[object], bool]:
    """A test for being one of the values, a truth value never passing for a number or back."""
    return lambda x: any(type(x) is type(v) and x == v for v in values)


# what may stand in each place of a row of data/market.json; a field not named here holds a number,
# and every place but the first two may hold null
MARKET_TYPES: dict[str, Callable[[object], bool]] = {
    "ticker": _text, "kind": _one_of("stock", "etf"), "group": _text, "outside": _one_of(0, 68, 95),
    "trend": _one_of("rising", "mixed", "falling"), "fv_conf": _one_of("high", "medium", "low"),
    "fv_range": _one_of("below", "inside", "above"),
    "high": _one_of(True, False), "low": _one_of(True, False), "earnings": _day}
MARKET_NEEDED = ("ticker", "kind")


def _market_place_ok(name: str, x) -> bool:
    if x is None:
        return name not in MARKET_NEEDED
    return MARKET_TYPES.get(name, _finite)(x)


def _market_problems(parsed, levels: Mapping[str, list[float]]) -> list[str]:
    """What check_public_output finds in data/market.json beyond the checks of every file: any key
    but the four of the public file, or one missing; fields other than MARKET_FIELDS in their
    order, or rows of another length, which cannot be checked by ticker; a value of a type its
    place never has; a number equal to a price level of the row's own ticker; and a number as large
    as a company value."""
    whole = parsed if isinstance(parsed, dict) else {}
    rows, left = whole.get("rows"), whole.get("left_out")
    problems = []
    if set(whole) != {"as_of", "left_out", "fields", "rows"}:
        problems.append("has other keys than as_of, left_out, fields and rows")
    readable = (whole.get("fields") == list(MARKET_FIELDS) and isinstance(rows, list)
                and all(isinstance(r, list) and len(r) == len(MARKET_FIELDS) for r in rows))
    if not readable:
        problems.append("has rows that cannot be checked by ticker")
        rows = []
    if not (_day(whole.get("as_of")) and isinstance(left, list) and all(_text(t) for t in left)
            and all(_market_place_ok(name, x) for r in rows for name, x in zip(MARKET_FIELDS, r))):
        problems.append("has a value of a type its place never has")
    at = MARKET_FIELDS.index("ticker")
    if any(_has_level(r, levels.get(r[at], [])) for r in rows if _text(r[at])):
        problems.append("has a number equal to a price level")
    if any(abs(x) >= MARKET_BIG for x in _numbers(parsed)):
        problems.append("has a number as large as a company value")
    return problems


BLOCKED_NAMED_MESSAGE = "a file names a blocked ticker"     # no file name: the job's log is public


def check_public_output(out_dir: Path, root: Path, blocked: set[str],
                        levels: dict[str, list[float]], names: Iterable[str] = (),
                        days_to_cover: Mapping[str, float | None] | None = None) -> list[str]:
    """Problems found in every file under out_dir and root/forecasts, as messages naming the file
    and the kind of problem (never the text or number found). [] means clean. A blocked ticker
    found in any number of files gives one message, BLOCKED_NAMED_MESSAGE, which names no file.

    Per file at most one message per kind: a key `local` or `price` (JSON); a word the site never
    uses (buy, sell, buying, selling, price target; the phrases "not a buy list" and "not a buy
    signal" are removed first); an arrow character; a blocked ticker as a case-sensitive whole
    word; for a ticker's own file under data/tickers, a non-integer number equal at six decimals
    to one of that ticker's price levels (whole numbers are skipped so counts cannot collide
    with a round price); JSON that does not parse or holds NaN or Infinity. The list-wide file
    data/market.json is held to the same price-level test row by row, and to its exact shape: the
    keys, the fields and their order, the type of each place, and no number as large as a company
    value (_market_problems).

    A file whose name ends in .png is never read as text: it must be a well-formed PNG made of
    image data alone (IHDR, IDAT, IEND, checksums right, no byte after IEND), else "is not a PNG
    image" or "has a chunk other than image data", and it must lie under static/icons/.

    `names` are the universe's own company names. In a JSON file a string that is the value of a
    `name` key and is exactly one of them is left out of the word test (a company called "Best
    Buy" is not advice); the same words anywhere else in the file are still found, and a name is
    still subject to every other check.

    `days_to_cover` is each ticker's own figure in FINRA's file. FINRA rounds it to two decimals, so
    it can equal a low price level in cents by chance. The `dtc` of the ticker's Positioning block is
    left out of the price-level test when it is exactly that figure; any other number there, and the
    same number anywhere else in the file, is still found.
    """
    out_dir, root = Path(out_dir), Path(root)
    exempt = frozenset(names)
    files: list[tuple[Path, str]] = []
    for base in (out_dir, root / "forecasts"):
        if base.is_dir():
            anchor = out_dir if base == out_dir else root
            files += [(p, p.relative_to(anchor).as_posix())
                      for p in sorted(base.rglob("*")) if p.is_file()]
    tickers_dir = out_dir / "data" / "tickers"
    pattern = _blocked_pattern(set(blocked))
    messages: list[str] = []
    names_blocked = False
    for path, rel in files:
        if path.suffix.lower() == ".png":            # an image is not text: two checks of its own
            problem = _png_problem(path.read_bytes())
            if problem is not None:
                messages.append(f"{rel}: {problem}")
            if not rel.startswith("static/icons/"):
                messages.append(f"{rel}: an image outside static/icons")
            continue
        raw = path.read_bytes().decode("utf-8", errors="replace")
        texts, parsed = [raw], None
        if path.suffix.lower() == ".json":
            try:
                parsed = json.loads(raw, parse_constant=_reject_constant)
            except ValueError:
                messages.append(f"{rel}: not valid JSON, or it holds NaN or Infinity")
            else:
                texts += list(_strings(parsed))             # also what escapes decode to
                for key in _FORBIDDEN_KEYS:
                    if key in set(_keys(parsed)):
                        messages.append(f"{rel}: has the key '{key}', which public files never have")
        page_file = path.suffix.lower() in _PAGE_SUFFIXES
        if page_file:
            texts.append(html.unescape(raw))                 # entities and character references
            texts.append(_js_unescape(raw))                  # JavaScript escapes of letters
        text = "\n".join(texts)
        # a parsed JSON file has no word outside its strings and keys, so those are what is tested
        word_text = ("\n".join(_strings(_without_names(parsed, exempt))) if parsed is not None
                     and exempt else text)
        if _WORDS.search(_ALLOWED.sub(" ", word_text)):
            messages.append(f"{rel}: has a word the site never uses (buy, sell or price target)")
        if _ARROWS.search(text) or (page_file and _ARROW_ESCAPES.search(raw)):
            messages.append(f"{rel}: has an arrow character")
        if pattern is not None and pattern.search(text):
            names_blocked = True
        if parsed is not None and path.parent == tickers_dir:
            own = (days_to_cover or {}).get(path.stem)
            if _has_level(_without_days_to_cover(parsed, own), levels.get(path.stem, [])):
                messages.append(f"{rel}: has a number equal to a price level")
        if rel == "data/market.json" and parsed is not None:
            messages += [f"{rel}: {problem}" for problem in _market_problems(parsed, levels)]
    if names_blocked:
        messages.append(BLOCKED_NAMED_MESSAGE)
    return messages


# ---------------------------------------------------------------- the build

def _closes_for_grading(root: Path, shared: Shared, listed: set[str],
                        blocked: set[str]) -> dict[str, pd.Series]:
    """Closes of every ticker that has a logged forecast waiting for its grade although it is no
    longer in tonight's universe (it left the index inside its horizon). Without them the rows of
    names that dropped out would never be graded, and deletions lean toward names that fell.

    These closes are for grading only: such a ticker gets no payload, no forecast row and no page
    entry. A blocked ticker is never fetched, and a ticker that fails or has no data is skipped
    (its rows stay pending and are counted in the scorecard)."""
    out: dict[str, pd.Series] = {}
    pending = pending_rows(read_log(root), read_grades(root), shared.sessions)
    for t in sorted({str(r["ticker"]) for r in pending} - listed - set(shared.closes)):
        try:
            if canonical(t) != t or t in blocked:
                continue
            closes = _closes_of({"ticker": t}, shared)
        except Exception:
            continue                  # isolated: one failing ticker never stops the night
        if closes is not None:
            out[t] = closes
    return out


def _unlogged(root: Path, as_of: date, rows: list[dict]) -> bool:
    """True when some of the rows are not in the forecast month file yet. On a market holiday the
    previous session's rows were logged the night before and the cutoff has passed; a night with
    nothing new to write has nothing to warn about."""
    have = existing_keys(month_file(root, "log", as_of.isoformat()[:7]))
    return any(tuple(str(r[c]) for c in KEY) not in have for r in rows)


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _compact_json(obj) -> str:
    """One line of JSON: the list-wide table is a grid of numbers, and an indent would treble it."""
    return json.dumps(clean_json(obj), allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


def _check_out_dir(out_dir: Path, root: Path, cache_dir: Path) -> Path:
    """The resolved output folder, or ValueError when replacing it would destroy sources: the
    root, the folder holding build.py, the cache, or anything inside the site source folder."""
    out = out_dir.resolve()
    if out.parent == out:
        raise ValueError("the output folder cannot be a filesystem root")
    for what, path in (("the root folder", root), ("the folder of build.py", HERE),
                       ("the cache folder", cache_dir)):
        path = path.resolve()
        if out == path or out in path.parents:
            raise ValueError(f"the output folder would replace {what}")
    site = SITE_DIR.resolve()
    if out == site or site in out.parents:
        raise ValueError("the output folder is inside the site source folder")
    return out


def _swap(staging: Path, out_dir: Path) -> None:
    """Replace out_dir by the staging folder; the old folder is put back if the move fails."""
    old = out_dir.with_name(out_dir.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    had = out_dir.exists()
    if had:
        os.replace(out_dir, old)
    try:
        os.replace(staging, out_dir)
    except Exception:
        if had:
            os.replace(old, out_dir)
        raise
    shutil.rmtree(old, ignore_errors=True)


def build(mode: str, out_dir: Path, cache_dir: Path, root: Path, clock: Callable[[], datetime],
          fetchers: Fetchers = Fetchers(), tickers: Sequence[str] | None = None,
          env: Mapping[str, str] | None = None) -> int:
    """Build the site into out_dir. `clock` returns a timezone-aware datetime; it is read at the
    start, at every price fetch (to cut the fetched series to completed sessions), and again just
    before the log is written, because a build can run for minutes.

    The site is written into <out_dir>.staging, checked there (public mode) and swapped in only
    when the check passes; on a violation or an exception out_dir is left as it was.
    Returns 0, 1 (public-output check failed) or 2 (SPY closes unavailable, nothing built).
    Raises ValueError, before doing anything, for a bad mode or an out_dir that holds the sources.
    """
    if mode not in ("public", "local"):
        raise ValueError(f"mode must be 'public' or 'local', not {mode!r}")
    cache_dir, root = Path(cache_dir), Path(root)
    out_dir = _check_out_dir(Path(out_dir), root, cache_dir)
    started = clock()
    fetchers = completed_fetchers(fetchers, clock)
    blocked = blocked_tickers(env, path=root / "config" / "blocked_tickers.txt")
    if mode == "public":
        purge_cached_files(cache_dir, blocked)       # no cached price or company file of a blocked name
    rows = select_rows(root, blocked, tickers)
    warnings: list[str] = []
    today = started.astimezone(NY).date()
    shared = prepare_shared(mode, cache_dir, root, fetchers, blocked, started)
    if shared is None:
        print("SPY closes are unavailable: nothing was built.")
        return 2
    calendar = calendar_payload(root, today, warnings, last_session=shared.as_of)
    panels = load_panels()

    # closes of every ticker (a failed fetch keeps the cached history)
    loaded: dict[str, pd.Series] = {"SPY": shared.spy_closes}
    if shared.rates_closes is not None:     # in shared.closes, so grading never fetches it: seed it here
        loaded[RATES_PROXY] = shared.rates_closes
    if shared.crypto_closes is not None:    # the same reason for the bitcoin measure
        loaded[CRYPTO_PROXY] = shared.crypto_closes
    failed: dict[str, str] = {}
    for row in rows:
        try:
            closes = _closes_of(row, shared)
        except Exception as exc:
            failed[row["ticker"]] = type(exc).__name__
            continue
        if closes is not None:
            loaded[row["ticker"]] = closes
    # a benchmark fetched without the new session's close is stale too; only a newer close of another
    # ticker tells that from a day without a session
    if not shared.benchmark_fresh or any(c.index[-1].date() > shared.as_of for c in loaded.values()):
        warnings.append(BENCHMARK_STALE_WARNING)
    sessions, doubt = market_sessions(shared.spy_closes,
                                      [c for t, c in loaded.items() if t != "SPY"], root)
    shared = replace(shared, sessions=sessions)
    if doubt is not None:
        warnings.append(DAY_IN_DOUBT_WARNING.format(day=doubt.isoformat()))
    if mode == "public":
        loaded.update(_closes_for_grading(root, shared, {r["ticker"] for r in rows}, blocked))
        grade_matured(root, loaded, shared.sessions)     # a row graded needs no row of tonight
    shared = with_scores(shared, root)

    # each ticker on its own: a failure anywhere gives it a failed file, no log row, one warning
    payloads: dict[str, dict] = {}
    levels: dict[str, list[float]] = {}
    log_rows: list[dict] = []
    for row in rows:
        t = row["ticker"]
        reason = failed.get(t)
        if reason is None:
            notes: list[str] = []
            try:
                payload, forecast = ticker_payload(row, shared, panels, notes)
                level = price_levels(row, shared, panels) if mode == "public" else []
                _json_checked(payload)
                mine = (forecast_rows(shared.as_of, t, forecast)
                        if forecast is not None and payload["as_of"] == shared.as_of.isoformat()
                        else [])
            except Exception as exc:
                reason = type(exc).__name__
        if reason is not None:
            payload, level, mine = failed_payload(row, mode, panels), [], []
            warnings.append(f"ticker {t} failed: {reason}")
        else:
            warnings.extend(notes)
        payloads[t], levels[t] = payload, level
        log_rows += mine

    if mode == "public":
        fresh = clock()                      # never the clock of the start: this may be minutes later
        try:
            if may_write(shared.as_of, fresh):
                append_forecasts(root, log_rows, shared.as_of, fresh)
            elif _unlogged(root, shared.as_of, log_rows):
                warnings.append(LOG_LATE_WARNING)     # silent when there is nothing new to write
        except ValueError:
            warnings.append(LOG_REFUSED_WARNING)
    shared = with_scores(shared, root, warnings)

    index = index_payload(started, shared.as_of, mode, panels, rows, warnings, payloads)
    last = {t: float(c.iloc[-1]) for t, c in shared.closes.items() if c is not None and len(c)}
    market = market_payload(shared.as_of, rows, payloads,
                            company_sizes(rows, last, cache_dir, shared.closes), mode)
    page = render_page(panels, mode)

    # everything above is computed and serialisable; now write, check, and swap
    staging = out_dir.with_name(out_dir.name + ".staging")
    shutil.rmtree(staging, ignore_errors=True)
    problems: list[str] = []
    try:
        for t, payload in payloads.items():
            write_json(staging / "data" / "tickers" / f"{t}.json", payload)
        write_json(staging / "data" / "scorecard.json", shared.scorecard)
        write_json(staging / "data" / "calendar.json", calendar)
        write_json(staging / "data" / "radar.json", radar_payload(shared.as_of, payloads))
        write_json(staging / "data" / "crypto.json", crypto_payload(shared.as_of, payloads))
        _write_text(staging / "data" / "market.json", _compact_json(market))
        write_json(staging / "data" / "index.json", index)
        shutil.copytree(SITE_DIR / "static", staging / "static")
        if mode == "public":
            shutil.copytree(ROOT_DIR, staging, dirs_exist_ok=True)   # the manifest and the worker, beside index.html
        _write_text(staging / "index.html", page)
        if mode == "public":
            problems = check_public_output(staging, root, blocked, levels,
                                           names={r["name"] for r in rows},
                                           days_to_cover=_finra_days_to_cover(shared.short_interest,
                                                                              payloads))
        if not problems:
            _swap(staging, out_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    print(_ascii(f"built {len(payloads)} tickers, as of {index['as_of']}, mode {mode}"))
    for w in warnings:
        print(_ascii("warning: " + w))
    if problems:
        print("public-output check failed; the previous output folder was left as it was:")
        for msg in problems:
            print(_ascii("  " + msg))
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build.py", description="Build the static stock site.")
    parser.add_argument("--mode", choices=("public", "local"), default="public")
    parser.add_argument("--out", default="out", help="folder to write the site into")
    parser.add_argument("--cache", default="cache", help="folder of cached prices and records")
    parser.add_argument("--tickers", default=None, help="comma-separated tickers to build")
    args = parser.parse_args(argv)
    tickers = None
    if args.tickers is not None:
        try:
            tickers = [canonical(t) for t in args.tickers.split(",") if t.strip()]
        except ValueError as exc:
            parser.error(str(exc))
    return build(mode=args.mode, out_dir=Path(args.out), cache_dir=Path(args.cache), root=HERE,
                 clock=lambda: datetime.now(ZoneInfo("America/New_York")), tickers=tickers)


if __name__ == "__main__":
    sys.exit(main())
