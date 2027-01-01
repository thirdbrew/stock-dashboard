"""Tests for the site build: files written, the public-output guard, the clock rules, the page,
and app.js (syntax with `node --check`, behaviour against a tiny fake DOM).

Offline: fake fetchers and made-up data only. Every build runs against a temporary copy of
config/ and writes its forecast log under that copy, never into the repository.
"""

import dataclasses
import json
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

import build as build_mod
from build import (BLOCKED_NAMED_MESSAGE, Fetchers, build, check_public_output, completed_sessions,
                   main, render_page)
from core.data.cache import write_json
from core.forecast.grader import read_grades
from core.forecast.log import LOG_COLUMNS, append_csv_rows, month_file, read_log
from panels import COMMON_JS, PANEL_IDS, load_panels

REPO = Path(__file__).resolve().parent.parent
NY = ZoneInfo("America/New_York")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

SAT = datetime(2026, 12, 5, 12, 0, tzinfo=NY)          # the weekend after Friday 2026-12-04
FRI = date(2026, 12, 4)
BLOCK_ENV = {"STOCKDASH_BLOCKED": "zzblk"}
CHART_URL = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.js"
CHART_INTEGRITY = "sha256-dEAdc43T4D7l37O2hBIQ/ixOrYqWDEARykugt4qf2PM="
FOOTER = ("Sources: Yahoo Finance (no price levels), FINRA, Wikipedia (list of index members, "
          "CC BY-SA 4.0), Federal Reserve, Bureau of Labor Statistics. Forecast ranges assume zero "
          "drift; they say nothing about direction. Nothing here is a recommendation.")
FOOTER_LOCAL = FOOTER.replace(" (no price levels)", "")      # local mode shows price levels
UNIVERSE = ("ticker,name,kind\nSPY,Fund One,etf\nQQQ,Fund Two,etf\nAAA,Alpha Co,stock\n"
            "BBB,Beta Co,stock\nETF1,Fund Three,etf\nZZBLK,Blocked Co,stock\n")


# ---- made-up world ---------------------------------------------------------------------

def _prices(returns, index):
    vals = 100.0 * np.concatenate([[1.0], np.cumprod(1.0 + returns)])
    return pd.Series(vals[1:], index=index, name="close")


def _full_world():
    idx = pd.bdate_range("2025-01-01", "2026-12-31")
    n = len(idx)
    rng = np.random.default_rng(11)
    r_aaa = rng.normal(0.0004, 0.012, n)
    spy = _prices(np.random.default_rng(12).normal(0.0003, 0.008, n), idx)
    return {"SPY": spy, "QQQ": spy.copy(), "AAA": _prices(r_aaa, idx),
            "BBB": _prices(-r_aaa, idx),            # simple returns are the exact negation of AAA's
            "ETF1": _prices(np.random.default_rng(13).normal(0.0002, 0.01, n), idx),
            "ZZBLK": _prices(np.random.default_rng(14).normal(0.0, 0.01, n), idx)}


FULL = _full_world()


def world(end=FRI, etf_len=30):
    """Series per ticker ending on `end` (a business day); ETF1 keeps only its last etf_len closes."""
    cut = pd.Timestamp(end)
    out = {k: v[v.index <= cut].copy() for k, v in FULL.items()}
    out["ETF1"] = out["ETF1"].iloc[-etf_len:]
    return out


def _rates_fund():
    """A made-up Treasury fund over the same dates as the rest of the world (not in `world()`)."""
    idx = FULL["SPY"].index
    return _prices(np.random.default_rng(15).normal(0.0001, 0.004, len(idx)), idx)


RATES_FUND = _rates_fund()


def rates_world(end=FRI):
    """world() plus the rates proxy; ETF1 keeps 400 closes, enough for a fit."""
    out = world(end, etf_len=400)
    out["IEF"] = RATES_FUND[RATES_FUND.index <= pd.Timestamp(end)].copy()
    return out


def _crypto_fund():
    """A made-up bitcoin fund over the same dates as the rest of the world (not in `world()`)."""
    idx = FULL["SPY"].index
    return _prices(np.random.default_rng(16).normal(0.0004, 0.02, len(idx)), idx)


CRYPTO_FUND = _crypto_fund()


def crypto_world(end=FRI):
    """world() plus the bitcoin measure; ETF1 keeps 400 closes, enough for a fit."""
    out = world(end, etf_len=400)
    out["IBIT"] = CRYPTO_FUND[CRYPTO_FUND.index <= pd.Timestamp(end)].copy()
    return out


def si_row(sym, dtc):
    return dict(symbol=sym, name="Some Co", market="NYSE", short=2_000_000, adv=2_000_000,
                dtc=float(dtc), change=0.0, settlement="2026-11-13")


def si_rows():
    rows = [si_row(f"S{i}", i) for i in range(1, 101) if i != 50]
    rows.append(si_row("AAA", 50))
    return rows


def dval(per_share):
    return dict(per_share=per_share, growth=0.05, discount=0.09, fcf_base=100.0, shares=10.0,
                shares_source="info", normalized=False)


def stock_record():
    ex = {"dividends_12m": 2.0, "expense_ratio_pct": None, "total_assets": None,
          "next_earnings": "2026-12-20", "ex_dividend": "2026-12-12", "last_split": None}
    return {"ticker": "AAA", "kind": "stock", "fetched": "2026-12-04", "fund_ticker": "AAA",
            "fx": 1.0, "fin_ccy": "USD", "base": dval(100.0), "bull": dval(150.0),
            "bear": dval(50.0),
            "meta": {"method": "standard", "confidence": "high", "candidate_ok": True,
                     "reason": "made up"},
            "roic": {"roic": 0.12, "wacc": 0.09, "creates_value": True},
            "piotroski": [7, 9, {}],
            "leverage": {"de": 0.5, "coverage": 9.0, "flags": ["thin coverage"]},
            "errors": {}, "extra": ex}


def history_record():
    """stock_record() with the three history lists a refreshed record carries: seven past
    ex-dividend days, one split, and nine earnings dates (eight past, one coming). The v1 fields
    stay, so 2026-12-12 (ex-dividend) and 2026-12-20 (earnings) are coming as well."""
    rec = stock_record()
    rec["extra"] = {
        **rec["extra"],
        "ex_dividends": ["2025-03-14", "2025-06-13", "2025-09-12", "2025-12-12", "2026-03-13",
                         "2026-06-12", "2026-09-11"],
        "splits": [{"date": "2025-06-02", "ratio": 2.0}],
        "earnings_dates": ["2025-01-30", "2025-05-01", "2025-07-31", "2025-10-30", "2026-01-29",
                           "2026-04-30", "2026-07-30", "2026-10-29", "2027-01-28"]}
    return rec


def log_row(day, ticker="AAA", horizon=21, lo68=-0.05, hi68=0.05, lo95=-0.1, hi95=0.1):
    """One row of a forecast log file, in the log's own columns and number format."""
    row = {"date": day, "ticker": ticker, "horizon": horizon, "sigma": "0.050000",
           "lo68": "%.6f" % lo68, "hi68": "%.6f" % hi68, "lo95": "%.6f" % lo95,
           "hi95": "%.6f" % hi95, "base_sigma": "0.050000", "base_lo68": "%.6f" % lo68,
           "base_hi68": "%.6f" % hi68, "base_lo95": "%.6f" % lo95, "base_hi95": "%.6f" % hi95,
           "fallback": 0, "model_version": "har-1"}
    assert list(row) == LOG_COLUMNS
    return row


class Fake:
    """Fake fetchers: closes from a dict, a failure for any name in `fail` or not in the dict."""

    def __init__(self, data, fail=()):
        self.data, self.fail, self.calls = dict(data), set(fail), []

    def closes(self, ticker):
        self.calls.append(ticker)
        if ticker in self.fail or ticker not in self.data:
            raise RuntimeError("no data for " + ticker)
        return self.data[ticker].copy()

    def short_interest(self, today):
        return si_rows(), date(2026, 11, 13)

    def fetchers(self):
        return Fetchers(closes=self.closes, short_interest=self.short_interest)


class SeqClock:
    """Returns the given datetimes in turn, then the last one for ever; counts the calls."""

    def __init__(self, *times):
        self.times, self.n = list(times), 0

    def __call__(self):
        t = self.times[min(self.n, len(self.times) - 1)]
        self.n += 1
        return t


def make_root(base: Path) -> Path:
    """A temporary root with a copy of config/ and a small universe, and a cache of fundamentals."""
    root = base / "root"
    shutil.copytree(REPO / "config", root / "config")
    (root / "config" / "universe.csv").write_text(UNIVERSE, encoding="utf-8")
    return root


def make_cache(base: Path) -> Path:
    cache = base / "cache"
    write_json(cache / "fundamentals" / "AAA.json", stock_record())
    return cache


def go(base: Path, mode="public", clock=None, fake=None, root=None, cache=None, out=None,
       tickers=None, env=BLOCK_ENV):
    """One build into base; returns (code, out, root, fake)."""
    root = make_root(base) if root is None else root
    cache = make_cache(base) if cache is None else cache
    out = base / "out" if out is None else out
    fake = Fake(world()) if fake is None else fake
    code = build(mode, out, cache, root, clock or SeqClock(SAT), fetchers=fake.fetchers(),
                 tickers=tickers, env=env)
    return code, out, root, fake


def boom(constant):
    raise ValueError("non-finite constant " + constant)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=boom)


def last_close(name, end=FRI):
    return float(world(end)[name].iloc[-1])


def all_files(*roots):
    for r in roots:
        if Path(r).is_dir():
            yield from sorted(p for p in Path(r).rglob("*") if p.is_file())


def whole_word_in_files(word, *roots):
    pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])")
    return [p for p in all_files(*roots)
            if pat.search(p.read_text(encoding="utf-8", errors="replace"))]


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """One finished public build, shared by the read-only tests and copied by the guard tests."""
    base = tmp_path_factory.mktemp("site")
    code, out, root, fake = go(base)
    assert code == 0
    return {"out": out, "root": root, "fake": fake, "base": base}


@pytest.fixture
def copy_of_site(site, tmp_path):
    out, root = tmp_path / "out", tmp_path / "root"
    shutil.copytree(site["out"], out)
    shutil.copytree(site["root"], root)
    return out, root


LEVELS = {"AAA": [last_close("AAA")], "BBB": [last_close("BBB")]}
BLOCKED = {"ZZBLK"}


# ---- the public build ------------------------------------------------------------------

def test_public_build_passes_guard(site):
    assert (site["out"] / "index.html").is_file()
    assert (site["out"] / "static" / "app.js").is_file()
    assert (site["out"] / "static" / "style.css").is_file()
    assert check_public_output(site["out"], site["root"], BLOCKED, LEVELS) == []


def test_public_build_has_the_install_files(site):
    out = site["out"]
    for name in ("manifest.webmanifest", "sw.js"):
        assert (out / name).read_bytes() == (REPO / "site" / "root" / name).read_bytes(), name
    for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
        assert (out / "static" / "icons" / name).is_file(), name
    assert build_mod.ROOT_DIR == REPO / "site" / "root"


def test_local_build_has_no_manifest_and_no_worker(tmp_path):
    code, out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    assert (out / "index.html").is_file()
    assert not (out / "manifest.webmanifest").exists() and not (out / "sw.js").exists()
    assert "manifest" not in (out / "index.html").read_text(encoding="utf-8")


def test_blocked_in_no_file(site):
    assert "ZZBLK" not in site["fake"].calls
    assert not (site["out"] / "data" / "tickers" / "ZZBLK.json").exists()
    assert whole_word_in_files("ZZBLK", site["out"], site["root"] / "forecasts") == []
    index = load(site["out"] / "data" / "index.json")
    assert [t["ticker"] for t in index["tickers"]] == ["SPY", "QQQ", "AAA", "BBB", "ETF1"]


def _fake_with_a_blocked_short_interest_row():
    fake = Fake(world())
    fake.short_interest = lambda today: (si_rows() + [si_row("ZZBLK", 75)], date(2026, 11, 13))
    return fake


def test_a_public_build_deletes_the_cached_files_of_a_blocked_ticker(tmp_path):
    cache = make_cache(tmp_path)
    prices = cache / "ZZBLK.csv"
    prices.write_text("date,close\n2026-12-04,10.0\n", encoding="utf-8")
    write_json(cache / "fundamentals" / "ZZBLK.json", {"ticker": "ZZBLK"})
    code, out, root, fake = go(tmp_path, cache=cache)
    assert code == 0
    assert not prices.exists() and not (cache / "fundamentals" / "ZZBLK.json").exists()
    assert (cache / "AAA.csv").is_file() and (cache / "fundamentals" / "AAA.json").is_file()
    assert (cache / "short_interest.json").is_file()
    # a local build leaves the cache as it finds it
    prices.write_text("date,close\n2026-12-04,10.0\n", encoding="utf-8")
    code, *_ = go(tmp_path / "local", mode="local", cache=cache)
    assert code == 0 and prices.is_file()


def test_a_public_build_keeps_every_short_interest_row_and_publishes_none_of_the_blocked(tmp_path):
    source = {r["symbol"] for r in _fake_with_a_blocked_short_interest_row().short_interest(None)[0]}
    code, out, root, fake = go(tmp_path, fake=_fake_with_a_blocked_short_interest_row())
    assert code == 0 and "ZZBLK" in source
    cached = load(tmp_path / "cache" / "short_interest.json")
    assert {r["symbol"] for r in cached["rows"]} == source
    assert whole_word_in_files("ZZBLK", out, root / "forecasts") == []
    assert not (out / "data" / "tickers" / "ZZBLK.json").exists()
    assert "zzblk" not in "".join(p.read_text(encoding="utf-8", errors="replace").lower()
                                  for p in all_files(out, root / "forecasts"))
    assert check_public_output(out, root, BLOCKED, LEVELS) == []


def test_percentiles_do_not_depend_on_whether_a_ticker_is_blocked(tmp_path):
    def positioning(base, env):
        base.mkdir()
        code, out, _, _ = go(base, fake=_fake_with_a_blocked_short_interest_row(), env=env)
        assert code == 0
        return {t: load(out / "data" / "tickers" / f"{t}.json")["panels"]["positioning"]
                for t in ("AAA", "BBB")}

    blocked, open_ = positioning(tmp_path / "b", BLOCK_ENV), positioning(tmp_path / "o", {})
    assert blocked == open_
    assert blocked["AAA"]["status"] == "ok" and blocked["AAA"]["percentile"] is not None


INDEX_KEYS = {"schema", "built_at", "as_of", "mode", "model_version", "panels", "tickers",
              "warnings"}
TICKER_KEYS = {"schema", "ticker", "name", "kind", "as_of", "ok", "mode", "returns",
               "returns_from", "return_dates", "panels", "chart"}


def test_json_keys_exact(site, tmp_path):
    index = load(site["out"] / "data" / "index.json")
    assert set(index) == INDEX_KEYS
    assert index["schema"] == 1 and index["mode"] == "public" and index["as_of"] == "2026-12-04"
    assert index["model_version"] == "har-1"
    assert index["panels"] == [{"id": p.id, "title": p.title} for p in load_panels()]
    assert set(index["tickers"][0]) == {"ticker", "name", "kind", "as_of", "ok"}
    item = load(site["out"] / "data" / "tickers" / "AAA.json")
    assert set(item) == TICKER_KEYS
    assert item["schema"] == 1 and item["mode"] == "public" and item["ok"] is True
    assert item["kind"] == "stock" and item["name"] == "Alpha Co" and item["as_of"] == "2026-12-04"
    assert set(item["panels"]) == set(PANEL_IDS)
    code, out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    local = load(out / "data" / "tickers" / "AAA.json")
    assert set(local) == TICKER_KEYS | {"price"} and local["mode"] == "local"
    assert local["price"] == pytest.approx(last_close("AAA"))
    assert set(load(out / "data" / "index.json")) == INDEX_KEYS


def test_built_at_format_and_extra_files(site):
    index = load(site["out"] / "data" / "index.json")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", index["built_at"])
    assert index["built_at"] == "2026-12-05T17:00:00Z"          # SAT is 12:00 New York, UTC-5
    cal = load(site["out"] / "data" / "calendar.json")
    assert set(cal) == {"as_of", "events", "holidays", "past", "sessions_ahead"}
    assert isinstance(cal["events"], list)
    assert cal["sessions_ahead"][0] == "2026-12-07"          # SPY's last close is Friday 2026-12-04
    sc = load(site["out"] / "data" / "scorecard.json")
    assert set(sc) == {"rule", "as_of", "first_forecast_date", "horizons", "ungraded_matured"}
    assert sc["rule"] == "dm-1" and sc["ungraded_matured"] == 0


def test_nan_is_null_and_returns_shape(site):
    files = list(all_files(site["out"] / "data"))
    assert len(files) >= 8
    for f in files:
        load(f)                                                   # raises on NaN or Infinity
    item = load(site["out"] / "data" / "tickers" / "AAA.json")
    # 503 business-day closes from 2025-01-01 to 2026-12-04 give 502 returns, all under the cap
    assert len(item["returns"]) == 502 == len(item["return_dates"])
    assert all(round(x, 6) == x for x in item["returns"])
    assert item["return_dates"] == sorted(item["return_dates"])
    assert item["return_dates"][-1] == "2026-12-04"
    closes = world()["AAA"]
    expect = closes.pct_change().dropna().iloc[-252:]
    assert item["returns"][-1] == pytest.approx(float(expect.iloc[-1]), abs=1e-6)
    thin = load(site["out"] / "data" / "tickers" / "ETF1.json")      # 30 closes: many nulls
    assert thin["ok"] is True and len(thin["returns"]) == 29
    text = (site["out"] / "data" / "tickers" / "ETF1.json").read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text


def test_forecast_rows_logged_once(site):
    log = read_log(site["root"])
    mine = log[log["ticker"] == "AAA"]
    assert sorted(mine["horizon"]) == [5, 21] and set(mine["date"]) == {"2026-12-04"}
    assert "ZZBLK" not in set(log["ticker"])
    assert set(log["model_version"]) == {"har-1"}


# ---- five years of returns and the chart block -----------------------------------------

def test_returns_cap_at_1260():
    idx = pd.bdate_range(end="2026-12-04", periods=1300)
    r, d = build_mod._returns(pd.Series(np.linspace(100, 200, 1300), index=idx))
    # 1300 closes give 1299 returns; the last 1260 start at idx[40], which is 2022-02-07
    assert len(r) == len(d) == 1260 and d[0] == "2022-02-07" and d[-1] == "2026-12-04"


def test_constants_that_mean_the_same_thing_agree():
    from core.data import fundamentals
    from core.events import calendar
    from core.forecast import cone
    chart = (REPO / "site" / "static" / "focus_chart.js").read_text(encoding="utf-8")
    page_cone = int(re.search(r"var CONE_SESSIONS = (\d+);", chart).group(1))
    page_5y = int(re.search(r'var SESSIONS = \{[^}]*"5Y": (\d+)', chart).group(1))
    assert calendar.SESSIONS_AHEAD == cone.CONE_SESSIONS == page_cone == 21
    assert fundamentals.HISTORY_DAYS == calendar.PAST_DAYS
    assert build_mod.MAX_RETURNS == page_5y


def _css_rule(css: str, selector: str) -> str:
    """The body of the first rule whose selector list is exactly `selector`."""
    m = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_chart_boxes_have_a_fixed_height_and_a_minimum_width():
    css = (REPO / "site" / "static" / "style.css").read_text(encoding="utf-8")
    chart = _css_rule(css, ".chart")
    assert "height: 240px" in chart and "min-width: 260px" in chart
    assert "min-height" not in chart and "position: relative" in chart
    assert "height: 420px" in _css_rule(css, ".focus-body .chart")
    assert "overflow-x: auto" in _css_rule(css, ".panel-body, .focus-body")
    narrow = css[css.index("@media (max-width: 600px)"):]
    assert re.search(r"\.focus-body \.chart\s*\{\s*height: 300px;\s*\}", narrow)


def test_chart_block_in_the_site(site):
    item = load(site["out"] / "data" / "tickers" / "AAA.json")
    ch = item["chart"]
    assert list(ch) == list(build_mod.CHART_KEYS)
    assert list(item)[-2:] == ["panels", "chart"]                  # chart directly after panels
    bands = item["panels"]["bands"]
    assert len(ch["cone"]) == 21
    # entry k=5 is built from sigma5 alone, k=21 from sigma21 alone: the bands panel's own bounds
    assert ch["cone"][4]["hi95"] == pytest.approx(bands["5"]["hi95"], abs=1e-6)
    assert ch["cone"][20]["lo68"] == pytest.approx(bands["21"]["lo68"], abs=1e-6)
    assert ch["brackets"] == []                                    # no matured monthly row yet
    assert ch["events"] == [   # stock_record(): v1 fields only
        {"date": "2026-12-12", "kind": "EX_DIVIDEND", "label": "Ex-dividend", "day_move": None,
         "next_move": None},
        {"date": "2026-12-20", "kind": "EARNINGS", "label": "Earnings (expected)",
         "day_move": None, "next_move": None}]
    assert ch["typical_earnings_move"] is None


def test_chart_key_order_in_local_mode(tmp_path):
    code, out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    local = load(out / "data" / "tickers" / "AAA.json")
    assert list(local) == ["schema", "ticker", "name", "kind", "as_of", "ok", "mode", "returns",
                           "returns_from", "return_dates", "panels", "chart", "price"]


def test_short_ticker_has_no_cone(tmp_path):
    # ETF1 keeps 21 closes: 20 returns, too few for either horizon, so there is no sigma to draw
    code, out, _, _ = go(tmp_path, fake=Fake(world(etf_len=21)))
    assert code == 0
    item = load(out / "data" / "tickers" / "ETF1.json")
    assert item["ok"] is True
    assert list(item["chart"]) == list(build_mod.CHART_KEYS)
    assert item["chart"]["cone"] == [] and item["chart"]["events"] == []
    assert item["chart"]["brackets"] == [] and item["chart"]["typical_earnings_move"] is None


def test_chart_block_reads_missing_sigmas_as_none():
    ctx = build_mod.TickerContext(
        ticker="AAA", name="Alpha Co", kind="stock", mode="public", as_of=FRI,
        closes=world()["AAA"], spy_closes=world()["SPY"], fundamentals=None, short_interest=None,
        forecast=None, grades=pd.DataFrame())
    shared = build_mod.Shared(
        mode="public", as_of=FRI, sessions=[], spy_closes=world()["SPY"], short_interest=None,
        grades=pd.DataFrame(), scorecard={}, first_date=None, cache_dir=Path("."),
        fetchers=Fetchers(), blocked=set(), started=SAT)
    assert shared.log.empty                                        # the default is an empty frame
    for fc in (None, {}, {5: {"sigma": 0.02}}, {21: {"sigma": 0.04}}, {5: {}, 21: {}}):
        assert build_mod.chart_block(ctx, fc, shared)["cone"] == [], fc
    good = {5: {"sigma": 0.02}, 21: {"sigma": 0.04}}
    assert len(build_mod.chart_block(ctx, good, shared)["cone"]) == 21


def test_chart_moves_match_the_closes(tmp_path):
    cache = make_cache(tmp_path)
    write_json(cache / "fundamentals" / "AAA.json", history_record())
    code, out, _, _ = go(tmp_path, cache=cache)
    assert code == 0
    ch = load(out / "data" / "tickers" / "AAA.json")["chart"]
    c = world()["AAA"]

    def at(day):
        return float(c[pd.Timestamp(day)])

    by = {(e["date"], e["kind"]): e for e in ch["events"]}
    # 19 events: ten earnings (eight past, 2026-12-20 and 2027-01-28 coming), eight ex-dividend
    # days (seven past, 2026-12-12 coming) and one split
    assert len(ch["events"]) == 19 == len(by)
    jul = by[("2026-07-30", "EARNINGS")]
    assert jul["label"] == "Earnings"
    assert jul["day_move"] == pytest.approx(round(at("2026-07-30") / at("2026-07-29") - 1, 6), abs=1e-9)
    assert jul["next_move"] == pytest.approx(round(at("2026-07-31") / at("2026-07-30") - 1, 6), abs=1e-9)
    assert by[("2025-06-02", "SPLIT")]["label"] == "Split 2-for-1"
    soon = by[("2027-01-28", "EARNINGS")]
    assert soon["label"] == "Earnings (expected)" and soon["day_move"] is None and soon["next_move"] is None
    assert by[("2026-12-20", "EARNINGS")]["label"] == "Earnings (expected)"
    # the typical move: median over the eight past reports of |close[d+1] / close[d-1] - 1|, which
    # is the product of the two single-session moves
    past = ["2025-01-30", "2025-05-01", "2025-07-31", "2025-10-30", "2026-01-29", "2026-04-30",
            "2026-07-30", "2026-10-29"]
    two = []
    for d in past:
        i = c.index.get_loc(pd.Timestamp(d))
        two.append(abs(float(c.iloc[i + 1]) / float(c.iloc[i - 1]) - 1))
    assert ch["typical_earnings_move"]["count"] == 8
    assert ch["typical_earnings_move"]["median"] == pytest.approx(float(np.median(two)), abs=2e-6)


def test_brackets_from_a_logged_monthly_row(tmp_path):
    root = make_root(tmp_path)
    # 2026-11-04 is the first logged date, so it is the grid origin. Its 21st following session
    # is 2026-12-03 (four weeks of five sessions is 20 sessions, to 2026-12-02, plus one).
    # 2026-12-03 is also on the grid (21 sessions on), but its outcome session is not there yet.
    append_csv_rows(month_file(root, "log", "2026-11"), LOG_COLUMNS,
                    [log_row("2026-11-04"),
                     log_row("2026-12-03", lo68=-0.02, hi68=0.02, lo95=-0.04, hi95=0.04),
                     log_row("2026-11-04", ticker="BBB", lo68=-0.07, hi68=0.07, lo95=-0.2, hi95=0.2),
                     log_row("2026-11-04", horizon=5)])         # a 5-session row is not a bracket
    code, out, _, _ = go(tmp_path, root=root)
    assert code == 0
    assert load(out / "data" / "tickers" / "AAA.json")["chart"]["brackets"] == [
        {"date": "2026-11-04", "outcome_date": "2026-12-03", "lo68": -0.05, "hi68": 0.05,
         "lo95": -0.1, "hi95": 0.1}]
    assert load(out / "data" / "tickers" / "BBB.json")["chart"]["brackets"] == [
        {"date": "2026-11-04", "outcome_date": "2026-12-03", "lo68": -0.07, "hi68": 0.07,
         "lo95": -0.2, "hi95": 0.2}]
    assert load(out / "data" / "tickers" / "ETF1.json")["chart"]["brackets"] == []


def test_a_failing_chart_block_fails_only_the_chart(tmp_path, monkeypatch):
    real = build_mod.chart_block

    def chart_block(ctx, forecast, shared):
        if ctx.ticker == "AAA":
            raise RuntimeError("C:/Users/somebody/private/path.csv")
        return real(ctx, forecast, shared)

    monkeypatch.setattr(build_mod, "chart_block", chart_block)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    item = load(out / "data" / "tickers" / "AAA.json")
    assert item["ok"] is True and item["chart"] is None
    assert set(item["panels"]) == set(PANEL_IDS) and item["panels"]["bands"] is not None
    warnings = load(out / "data" / "index.json")["warnings"]
    assert "chart failed for AAA: RuntimeError" in warnings
    assert not any("private" in w or "path.csv" in w for w in warnings)      # the type only
    assert load(out / "data" / "tickers" / "BBB.json")["chart"] is not None
    log = read_log(root)
    assert sorted(log[log["ticker"] == "AAA"]["horizon"]) == [5, 21]         # still logged tonight


def _key_names(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _key_names(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _key_names(v)


def test_chart_has_no_price_key_in_either_mode(site, tmp_path):
    code, local_out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    seen = 0
    for out in (site["out"], local_out):
        for f in sorted((out / "data" / "tickers").glob("*.json")):
            ch = load(f)["chart"]
            if ch is None:
                continue
            seen += 1
            assert list(ch) == list(build_mod.CHART_KEYS)
            assert not {"local", "price"} & set(_key_names(ch)), f
    assert seen == 10                      # five tickers (SPY, QQQ, AAA, BBB, ETF1) in two builds


# ---- the guard -------------------------------------------------------------------------

def plant(path: Path, **extra):
    data = load(path)
    data.update(extra)
    path.write_text(json.dumps(data), encoding="utf-8")


def one_message(out, root, filename, levels=LEVELS, blocked=BLOCKED):
    msgs = check_public_output(out, root, blocked, levels)
    assert len(msgs) == 1, msgs
    assert filename in msgs[0]
    return msgs[0]


def test_guard_word(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "tickers" / "AAA.json", note="Sell now")
    one_message(out, root, "AAA.json")


def test_guard_word_variants(tmp_path):
    out, root = tmp_path / "out", tmp_path / "root"
    (out / "data").mkdir(parents=True)
    f = out / "data" / "x.json"
    for text in ("buy", "SELLING", "a price target here", "Buying power", "buy.", "see \u0062uy"):
        f.write_text(json.dumps({"t": text}), encoding="utf-8")
        assert len(check_public_output(out, root, set(), {})) == 1, text
    for text in ("buyer", "resell", "not a buy list", "this is not a buy signal", "Not A Buy List",
                 "targeted price"):
        f.write_text(json.dumps({"t": text}), encoding="utf-8")
        assert check_public_output(out, root, set(), {}) == [], text
    f.write_text('{"t": "se\\u006cl"}', encoding="utf-8")                  # a JSON escape on disk
    assert f.read_text(encoding="utf-8") == r'{"t": "se\u006cl"}'
    assert len(check_public_output(out, root, set(), {})) == 1


def test_guard_arrow(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "tickers" / "AAA.json", note="up \u2191")
    one_message(out, root, "AAA.json")
    for arrow in "\u2193\u25b2\u25bc\u2b06\u2b07":
        plant(out / "data" / "tickers" / "BBB.json", note="x" + arrow)
        msgs = check_public_output(out, root, BLOCKED, LEVELS)
        assert any("BBB.json" in m for m in msgs), arrow
        shutil.copy(out / "data" / "tickers" / "AAA.json", out / "data" / "tickers" / "BBB.json")


def test_guard_key_local(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "index.json", local={"a": 1})
    one_message(out, root, "index.json")


def test_guard_key_price(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "tickers" / "AAA.json", price=1)
    one_message(out, root, "AAA.json")


def test_guard_price_level(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "tickers" / "AAA.json", note=round(last_close("AAA"), 6))
    msg = one_message(out, root, "AAA.json")
    assert str(round(last_close("AAA"), 6)) not in msg


def test_guard_reads_the_chart_block(copy_of_site):
    out, root = copy_of_site
    path = out / "data" / "tickers" / "AAA.json"
    item = load(path)
    assert item["chart"]["events"], "the fixture's ticker has events to plant into"
    item["chart"]["events"][0]["day_move"] = round(last_close("AAA"), 6)
    path.write_text(json.dumps(item), encoding="utf-8")
    msg = one_message(out, root, "AAA.json")
    assert "price level" in msg


def test_guard_level_is_per_ticker_and_skips_whole_numbers(copy_of_site, tmp_path):
    out, root = copy_of_site
    # AAA's close inside BBB's file is not a hit: each ticker is compared with its own file only
    plant(out / "data" / "tickers" / "BBB.json", note=round(last_close("AAA"), 6))
    assert check_public_output(out, root, BLOCKED, LEVELS) == []
    plant(out / "data" / "tickers" / "AAA.json", whole=100, whole_float=100.0)
    assert check_public_output(out, root, BLOCKED, {"AAA": [100.0]}) == []
    plant(out / "data" / "tickers" / "AAA.json", near=100.25)
    assert len(check_public_output(out, root, BLOCKED, {"AAA": [100.25, 100.0]})) == 1
    # equality is at six decimals; the level rounded to 4 and to 2 decimals counts too
    assert len(check_public_output(out, root, BLOCKED, {"AAA": [100.2500004]})) == 1
    assert len(check_public_output(out, root, BLOCKED, {"AAA": [100.250012]})) == 1       # 4 decimals: 100.2500
    assert len(check_public_output(out, root, BLOCKED, {"AAA": [100.2549]})) == 1         # 2 decimals: 100.25
    assert check_public_output(out, root, BLOCKED, {"AAA": [100.26]}) == []


def test_guard_level_rounded_forms(copy_of_site):
    out, root = copy_of_site
    close = last_close("AAA")
    for value in (round(close, 2), round(close, 4)):
        assert value != int(value)
        plant(out / "data" / "tickers" / "AAA.json", rounded=value)
        one_message(out, root, "AAA.json")
        plant(out / "data" / "tickers" / "AAA.json", rounded=None)


def test_guard_blocked_word(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "index.json", note="see ZZBLK today")
    assert check_public_output(out, root, BLOCKED, LEVELS) == [BLOCKED_NAMED_MESSAGE]
    plant(out / "data" / "index.json", note="ZZBLKX zzblk AZZBLK")      # not whole, not same case
    assert check_public_output(out, root, BLOCKED, LEVELS) == []


def test_guard_forecasts_folder(copy_of_site):
    out, root = copy_of_site
    log = next((root / "forecasts" / "log").glob("*.csv"))
    with open(log, "a", encoding="utf-8", newline="") as f:
        f.write("2026-12-04,ZZBLK,5,0,0,0,0,0,0,0,0,0,0,0,har-1\n")
    assert check_public_output(out, root, BLOCKED, LEVELS) == [BLOCKED_NAMED_MESSAGE]


def test_a_blocked_ticker_in_several_files_gives_one_message_that_names_no_file(copy_of_site):
    out, root = copy_of_site
    plant(out / "data" / "index.json", note="see ZZBLK today")
    plant(out / "data" / "calendar.json", note="and ZZBLK again")
    msgs = check_public_output(out, root, BLOCKED, LEVELS)
    assert msgs == ["a file names a blocked ticker"]


def test_guard_allowed_phrases_and_clean(site):
    assert check_public_output(site["out"], site["root"], BLOCKED, LEVELS) == []


def test_guard_bad_json_is_one_message(tmp_path):
    out, root = tmp_path / "out", tmp_path / "root"
    (out / "data").mkdir(parents=True)
    (out / "data" / "nan.json").write_text('{"x": NaN}', encoding="utf-8")
    msgs = check_public_output(out, root, set(), {})
    assert len(msgs) == 1 and "nan.json" in msgs[0]


def test_guard_untouched_install_build_reports_nothing(copy_of_site):
    out, root = copy_of_site
    assert (out / "static" / "icons" / "icon-192.png").is_file()
    assert check_public_output(out, root, BLOCKED, LEVELS) == []


def test_guard_a_png_that_is_text_is_not_a_png_image(copy_of_site):
    out, root = copy_of_site
    (out / "static" / "icons" / "fake.png").write_bytes(b"Sell now, this is only text\n")
    assert check_public_output(out, root, BLOCKED, LEVELS) == ["static/icons/fake.png: is not a PNG image"]
    (out / "static" / "icons" / "fake.png").write_bytes(b"\x89PNG")           # a cut-off signature
    assert check_public_output(out, root, BLOCKED, LEVELS) == ["static/icons/fake.png: is not a PNG image"]


def test_guard_an_icon_outside_static_icons_is_reported(copy_of_site):
    out, root = copy_of_site
    shutil.copy(out / "static" / "icons" / "icon-192.png", out / "stray.png")
    assert check_public_output(out, root, BLOCKED, LEVELS) == ["stray.png: an image outside static/icons"]
    (out / "stray.png").unlink()
    (out / "data" / "x.png").write_bytes(b"not an image")                     # both problems, two messages
    msgs = check_public_output(out, root, BLOCKED, LEVELS)
    assert sorted(msgs) == ["data/x.png: an image outside static/icons", "data/x.png: is not a PNG image"]


def test_guard_still_reads_the_worker_and_the_manifest_as_text(copy_of_site):
    out, root = copy_of_site
    worker = out / "sw.js"
    worker.write_text(worker.read_text(encoding="utf-8") + '\nvar note = "Sell now";\n', encoding="utf-8")
    one_message(out, root, "sw.js")
    (out / "sw.js").write_text("var a = 1;\n", encoding="utf-8")
    manifest = out / "manifest.webmanifest"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("Stocks", "Sell stocks"), encoding="utf-8")
    one_message(out, root, "manifest.webmanifest")


# ---- an image passes the guard only when it is image data alone ---------------------------

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
NOT_PNG = "is not a PNG image"
OTHER_CHUNK = "has a chunk other than image data"
ICON_FILES = ("icon-192.png", "icon-512.png", "apple-touch-icon.png")


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def icon_chunks(name="icon-192.png"):
    """The chunks of a committed icon as (type, data)."""
    data = (REPO / "site" / "static" / "icons" / name).read_bytes()
    pos, out = 8, []
    while pos < len(data):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        out.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]))
        pos += 12 + size
    return out


def png_of(chunks) -> bytes:
    return PNG_SIGNATURE + b"".join(png_chunk(k, d) for k, d in chunks)


def real_icon(name="icon-192.png") -> bytes:
    return (REPO / "site" / "static" / "icons" / name).read_bytes()


@pytest.mark.parametrize("name", ICON_FILES)
def test_png_problem_is_none_for_each_committed_icon(name):
    assert build_mod._png_problem(real_icon(name)) is None
    assert png_of(icon_chunks(name)) == real_icon(name)            # the helper's own builder agrees


def test_png_problem_names_bytes_after_the_end_chunk():
    assert build_mod._png_problem(real_icon() + b"Sell now, appended text") == NOT_PNG


def test_png_problem_names_a_signature_followed_by_text():
    assert build_mod._png_problem(PNG_SIGNATURE + b"plain text that is long enough to hold a header") == NOT_PNG
    assert build_mod._png_problem(PNG_SIGNATURE) == NOT_PNG          # a signature and nothing after it


def test_png_problem_names_a_chunk_other_than_image_data():
    ihdr, idat, iend = icon_chunks()
    assert build_mod._png_problem(png_of([ihdr, (b"tEXt", b"Comment\x00some words"), idat, iend])) == OTHER_CHUNK
    assert build_mod._png_problem(png_of([ihdr, idat, (b"zzzz", b""), iend])) == OTHER_CHUNK


def test_png_problem_names_a_flipped_byte_in_the_image_data():
    data = bytearray(real_icon())
    start = data.index(b"IDAT") + 4
    data[start + 10] ^= 0xFF
    assert build_mod._png_problem(bytes(data)) == NOT_PNG


def test_png_problem_never_raises_on_cut_empty_or_huge_length_input():
    data = real_icon()
    for cut in (len(data) // 2, 20, 33, 8 + 12, len(data) - 1, len(data) - 12):
        assert build_mod._png_problem(data[:cut]) == NOT_PNG, cut
    assert build_mod._png_problem(b"") == NOT_PNG
    assert build_mod._png_problem(PNG_SIGNATURE + struct.pack(">I", 0xFFFFFFFF) + b"IHDR") == NOT_PNG
    assert build_mod._png_problem(PNG_SIGNATURE + struct.pack(">I", 0xFFFFFFFF) + b"IHDR" + b"\x00" * 40) == NOT_PNG


def test_png_problem_names_a_wrong_order_and_a_missing_chunk():
    ihdr, idat, iend = icon_chunks()
    assert build_mod._png_problem(png_of([idat, ihdr, iend])) == NOT_PNG
    assert build_mod._png_problem(png_of([ihdr, iend])) == NOT_PNG
    assert build_mod._png_problem(png_of([ihdr, idat])) == NOT_PNG
    assert build_mod._png_problem(png_of([idat, iend])) == NOT_PNG
    assert build_mod._png_problem(png_of([ihdr, idat, iend, iend])) == NOT_PNG
    assert build_mod._png_problem(png_of([ihdr, idat, idat, iend])) is None      # two image data chunks are fine
    assert build_mod._png_problem(png_of([(b"IHDR", b"\x00" * 12), idat, iend])) == NOT_PNG    # IHDR must hold 13 bytes
    assert build_mod._png_problem(png_of([ihdr, idat, (b"IEND", b"x")])) == NOT_PNG           # IEND must be empty


def test_guard_an_icon_with_a_text_chunk_is_reported_by_name(copy_of_site):
    out, root = copy_of_site
    ihdr, idat, iend = icon_chunks()
    target = out / "static" / "icons" / "icon-512.png"
    target.write_bytes(png_of([ihdr, (b"tEXt", b"Comment\x00Sell now"), idat, iend]))
    assert check_public_output(out, root, BLOCKED, LEVELS) == [f"static/icons/icon-512.png: {OTHER_CHUNK}"]
    target.write_bytes(real_icon("icon-512.png"))
    assert check_public_output(out, root, BLOCKED, LEVELS) == []


def test_guard_an_upper_case_png_of_text_under_static_icons_is_reported(copy_of_site):
    out, root = copy_of_site
    (out / "static" / "icons" / "x.PNG").write_bytes(PNG_SIGNATURE + b"Sell now, ZZBLK, up \xe2\x86\x91")
    assert check_public_output(out, root, BLOCKED, LEVELS) == [f"static/icons/x.PNG: {NOT_PNG}"]


def test_guard_an_icon_outside_static_icons_with_a_bad_body_gets_both_messages(copy_of_site):
    out, root = copy_of_site
    ihdr, idat, iend = icon_chunks()
    (out / "stray.png").write_bytes(png_of([ihdr, (b"tEXt", b"x"), idat, iend]))
    assert sorted(check_public_output(out, root, BLOCKED, LEVELS)) == [
        "stray.png: an image outside static/icons", f"stray.png: {OTHER_CHUNK}"]


# ---- the guard and company names (the word test exempts a universe name, nothing else) ----

NAMES_UNIVERSE = ("ticker,name,kind\nSPY,Fund One,etf\nQQQ,Fund Two,etf\n"
                  "AAA,Best Buy Co,stock\nBBB,Sell Corp,stock\n")


def names_out(base, index_extra=None, names=("Best Buy Co",)):
    """A tiny output folder: index.json listing `names`, plus whatever `index_extra` adds."""
    out, root = base / "out", base / "root"
    (out / "data").mkdir(parents=True)
    index = {"tickers": [{"ticker": f"T{i}", "name": n} for i, n in enumerate(names)]}
    index.update(index_extra or {})
    (out / "data" / "index.json").write_text(json.dumps(index), encoding="utf-8")
    return out, root


def test_company_names_with_a_flagged_word_build_cleanly_in_public_mode(tmp_path):
    root = make_root(tmp_path)
    (root / "config" / "universe.csv").write_text(NAMES_UNIVERSE, encoding="utf-8")
    code, out, root, _ = go(tmp_path, root=root)
    assert code == 0
    index = load(out / "data" / "index.json")
    assert [t["name"] for t in index["tickers"]] == ["Fund One", "Fund Two", "Best Buy Co",
                                                     "Sell Corp"]
    assert load(out / "data" / "tickers" / "AAA.json")["name"] == "Best Buy Co"
    assert load(out / "data" / "tickers" / "BBB.json")["name"] == "Sell Corp"


def test_the_word_planted_anywhere_but_a_name_value_still_fails(tmp_path):
    names = {"Best Buy Co", "Sell Corp"}
    cases = [
        {"warnings": ["Best Buy Co"]},                               # a whole name, but a warning
        {"warnings": ["Sell Corp failed"]},
        {"label": "Best Buy Co"},                                     # a label
        {"panels": [{"id": "x", "title": "Sell Corp"}]},             # a panel block
        {"panels": {"bands": {"note": "buy more"}}},
        {"note": "buy"},
        {"nested": {"name": "Best Buy Co and a sell"}},             # not exactly a universe name
        {"nested": {"name": "buy"}},                                  # a name that is not in the list
        {"Best Buy Co": 1},                                          # a name used as a key
    ]
    for i, extra in enumerate(cases):
        out, root = names_out(tmp_path / f"c{i}", extra)
        msgs = check_public_output(out, root, set(), {}, names=names)
        assert len(msgs) == 1 and "index.json" in msgs[0], (extra, msgs)


def test_a_name_value_is_exempt_only_for_the_word_test(tmp_path):
    out, root = names_out(tmp_path / "a")
    assert check_public_output(out, root, set(), {}, names={"Best Buy Co"}) == []
    # without the set the same file fails, so the exemption is what clears it
    assert len(check_public_output(out, root, set(), {})) == 1
    # a name that holds a blocked ticker or an arrow still fails
    for tmp, name, what in ((tmp_path / "b", "Best Buy ZZBLK", "blocked ticker"),
                            (tmp_path / "c", "Best Buy ↑ Co", "arrow")):
        out, root = names_out(tmp, names=(name,))
        msgs = check_public_output(out, root, {"ZZBLK"}, {}, names={name})
        assert len(msgs) == 1 and what in msgs[0], msgs


def test_every_real_universe_name_passes_the_word_test(tmp_path):
    from core.data.universe import load_universe
    rows = load_universe(REPO / "config" / "universe.csv", set())
    assert len(rows) > 500
    names = {r["name"] for r in rows}
    out, root = names_out(tmp_path, names=sorted(names))
    assert check_public_output(out, root, set(), {}, names=names) == []


# ---- the guard and days to cover (two decimals in FINRA's own file, so a chance match) ------

def build_with_days_to_cover(tmp_path, days):
    """A public build in which AAA has the given days to cover and a bear value of 3.1683 a share."""
    cache = make_cache(tmp_path)
    rec = stock_record()
    rec.update(bear=dval(3.1683), base=dval(6.0419), bull=dval(9.3377))
    write_json(cache / "fundamentals" / "AAA.json", rec)
    fake = Fake(world())
    rows = [r for r in si_rows() if r["symbol"] != "AAA"] + [si_row("AAA", days)]
    fake.short_interest = lambda today: (rows, date(2026, 11, 13))
    return go(tmp_path, cache=cache, fake=fake)


def test_days_to_cover_equal_to_a_price_level_in_cents_do_not_stop_the_build(tmp_path, capsys):
    code, out, _, _ = build_with_days_to_cover(tmp_path, 3.17)
    assert code == 0, capsys.readouterr().out
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["positioning"]["dtc"] == 3.17


@pytest.mark.parametrize("days", [3.16, 3.18])
def test_days_to_cover_a_cent_beside_a_price_level_build_cleanly(tmp_path, days):
    code, out, _, _ = build_with_days_to_cover(tmp_path, days)
    assert code == 0
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["positioning"]["dtc"] == days


def test_only_the_tickers_own_days_to_cover_are_left_out_of_the_price_level_test(copy_of_site):
    out, root = copy_of_site
    path = out / "data" / "tickers" / "AAA.json"
    item = load(path)
    item["panels"]["positioning"]["dtc"] = 3.17
    path.write_text(json.dumps(item), encoding="utf-8")
    levels = {"AAA": [3.1683]}
    assert check_public_output(out, root, BLOCKED, levels, days_to_cover={"AAA": 3.17}) == []
    # without FINRA's figure, with another one, or with only another ticker's, the number is a price level
    for own in (None, {}, {"AAA": None}, {"AAA": 3.18}, {"BBB": 3.17}):
        msgs = check_public_output(out, root, BLOCKED, levels, days_to_cover=own)
        assert msgs == ["data/tickers/AAA.json: has a number equal to a price level"], own
    plant(path, note=3.17)                                       # the same number in another place
    msgs = check_public_output(out, root, BLOCKED, levels, days_to_cover={"AAA": 3.17})
    assert msgs == ["data/tickers/AAA.json: has a number equal to a price level"]


@pytest.mark.parametrize("bad", [None, 5, {"dtc": 3.17}, {"symbol": ["AAA"], "dtc": 3.17}],
                         ids=["null", "a number", "no symbol", "a list for a symbol"])
def test_a_broken_row_of_the_cached_short_interest_file_does_not_stop_the_build(tmp_path, bad):
    """FINRA cannot be reached and the cached file has a row that is no row: the panels that read it
    fail by themselves, ticker by ticker, and the rest of the site is published."""
    def down(today):
        raise RuntimeError("no answer")

    cache = make_cache(tmp_path)
    write_json(cache / "short_interest.json", {"rows": [bad, *si_rows()], "settlement": "2026-11-13"})
    fake = Fake(world())
    fake.short_interest = down
    code, out, _, _ = go(tmp_path, cache=cache, fake=fake)
    assert code == 0
    item = load(out / "data" / "tickers" / "AAA.json")
    assert item["ok"] is True and item["panels"]["bands"] is not None
    assert build_mod._finra_days_to_cover({"rows": [bad, si_row("AAA", 9.99)]}, ["AAA"]) == {"AAA": 9.99}


def test_finras_days_to_cover_are_looked_up_as_the_positioning_panel_does():
    rows = [si_row("AAA", 3.17), si_row("AAA", 9.99), si_row("CCC.B", 4.25), si_row("DDD-B", 5.75)]
    si = {"rows": rows, "settlement": "2026-11-13"}
    assert build_mod._finra_days_to_cover(si, ["AAA", "BBB", "CCC-B", "DDD.B"]) == {
        "AAA": 3.17, "BBB": None, "CCC-B": 4.25, "DDD.B": 5.75}
    for missing in (None, {"rows": None}, {"rows": []}):
        assert build_mod._finra_days_to_cover(missing, ["AAA"]) == {"AAA": None}


# ---- failures and edge cases of a build ------------------------------------------------

def test_failed_fetch_keeps_last_good(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    monday = datetime(2026, 12, 7, 20, 0, tzinfo=NY)
    fake2 = Fake(world(date(2026, 12, 7)), fail={"AAA"})
    code, _, _, _ = go(tmp_path, clock=SeqClock(monday), fake=fake2, root=root,
                       cache=tmp_path / "cache", out=out)
    assert code == 0
    item = load(out / "data" / "tickers" / "AAA.json")
    assert item["ok"] is True and item["as_of"] == "2026-12-04"
    log = read_log(root)
    assert set(log[log["ticker"] == "AAA"]["date"]) == {"2026-12-04"}       # no new AAA row
    assert "2026-12-07" in set(log[log["ticker"] == "SPY"]["date"])
    index = load(out / "data" / "index.json")
    assert index["as_of"] == "2026-12-07"
    assert next(t for t in index["tickers"] if t["ticker"] == "AAA")["as_of"] == "2026-12-04"


def test_no_cache_listed_not_blank(tmp_path):
    fake = Fake(world(), fail={"BBB"})
    code, out, root, _ = go(tmp_path, fake=fake)
    assert code == 0
    index = load(out / "data" / "index.json")
    row = next(t for t in index["tickers"] if t["ticker"] == "BBB")
    assert row["ok"] is False and row["as_of"] is None
    item = load(out / "data" / "tickers" / "BBB.json")
    assert item["ok"] is False and item["returns"] == [] and item["return_dates"] == []
    assert set(item["panels"]) == set(PANEL_IDS) and all(v is None for v in item["panels"].values())
    assert item["chart"] is None
    assert "BBB" not in set(read_log(root)["ticker"])


def test_spy_unavailable_exits_2_and_leaves_out_untouched(tmp_path):
    out = tmp_path / "out"
    (out / "data").mkdir(parents=True)
    (out / "data" / "keep.txt").write_text("keep", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in all_files(out)}
    fake = Fake({}, fail={"SPY"})
    code, _, root, _ = go(tmp_path, fake=fake, out=out)
    assert code == 2
    assert {p.name: p.read_bytes() for p in all_files(out)} == before
    assert not (root / "forecasts").exists()


def _forecast_bytes(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted((root / "forecasts").rglob("*")) if p.is_file()}


def test_a_stale_benchmark_leaves_one_warning(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    assert build_mod.BENCHMARK_STALE_WARNING not in load(out / "data" / "index.json")["warnings"]
    code, _, _, _ = go(tmp_path, fake=Fake(world(), fail={"SPY"}), root=root,
                       cache=tmp_path / "cache", out=out)
    assert code == 0          # in public mode, 0 also means the public-output check passed
    index = load(out / "data" / "index.json")
    assert index["warnings"].count(build_mod.BENCHMARK_STALE_WARNING) == 1


def test_a_benchmark_refetched_with_the_same_last_date_is_not_stale(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    code, _, _, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out)
    assert code == 0
    assert build_mod.BENCHMARK_STALE_WARNING not in load(out / "data" / "index.json")["warnings"]


def test_without_any_benchmark_nothing_is_built(tmp_path):
    code, _, root, _ = go(tmp_path, fake=Fake(world(), fail={"SPY"}))
    assert code == 2
    assert not (root / "forecasts").exists()


def test_prepare_shared_reports_the_benchmark_freshness(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    good = Fake(world()).fetchers()
    shared = build_mod.prepare_shared("public", cache, root, good, set(), SAT)
    assert shared is not None and shared.benchmark_fresh is True
    bad = Fake(world(), fail={"SPY"}).fetchers()
    shared = build_mod.prepare_shared("public", cache, root, bad, set(), SAT)
    assert shared is not None and shared.benchmark_fresh is False
    series, fresh = build_mod.load_series_checked("SPY", cache, bad, "public", SAT)
    assert fresh is False and series is not None
    assert series.equals(build_mod.load_series("SPY", cache, bad, "public", SAT))


def test_the_rates_names_are_the_ones_the_panel_uses():
    assert build_mod.BENCHMARK == "SPY" and build_mod.RATES_PROXY == "IEF"


def test_prepare_shared_loads_the_rates_proxy_once_and_shares_it(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    data = {**world(), "IEF": RATES_FUND}                     # the fund's bars run to the end of 2026
    fake = Fake(data)
    shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), set(), SAT)
    assert shared is not None and shared.rates_closes is not None
    assert shared.rates_closes.index[-1] == pd.Timestamp(FRI)         # cut to completed sessions
    pd.testing.assert_series_equal(shared.rates_closes, completed_sessions(RATES_FUND, SAT),
                                   check_names=False, check_freq=False)
    assert shared.closes["IEF"] is shared.rates_closes
    assert fake.calls.count("IEF") == 1 and fake.calls.index("SPY") < fake.calls.index("IEF")


def test_prepare_shared_without_the_rates_proxy_still_returns_shared(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    for fake in (Fake(rates_world(), fail={"IEF"}), Fake(world())):    # raises, and unknown
        shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), set(), SAT)
        assert shared is not None and shared.rates_closes is None
        assert shared.benchmark_fresh is True and shared.as_of == FRI


def test_prepare_shared_does_not_fetch_a_blocked_rates_proxy(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    fake = Fake(rates_world())
    shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), {"IEF"}, SAT)
    assert shared is not None and shared.rates_closes is None
    assert "IEF" not in fake.calls and "IEF" not in shared.closes


def test_a_build_without_the_rates_proxy_says_so_in_every_ticker_file(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(rates_world(), fail={"IEF"}))
    assert code == 0                                          # the public-output check passed too
    index = load(out / "data" / "index.json")
    assert not [w for w in index["warnings"] if "IEF" in w or "rates" in w.lower()]
    for entry in index["tickers"]:
        item = load(out / "data" / "tickers" / f"{entry['ticker']}.json")
        assert item["ok"] is True, entry["ticker"]
        block = item["panels"]["rates"]
        assert block["fit"] is None and block["reason"] == "rates measure unavailable"
        assert block["proxy"] == "IEF"


def test_a_public_build_with_the_rates_proxy_fits_every_ticker(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(rates_world()))
    assert code == 0                                          # the public-output check passed
    assert fake.calls.count("IEF") == 1                       # fetched once, not once per ticker
    roles = {}
    for name in ("SPY", "QQQ", "AAA", "BBB", "ETF1"):
        block = load(out / "data" / "tickers" / f"{name}.json")["panels"]["rates"]
        assert block["fit"] is not None and block["reason"] == "", name
        assert type(block["fit"]["n"]) is int and block["fit"]["n"] > 100
        assert not {"local", "price"} & set(block), name
        roles[name] = block["role"]
    assert roles == {"SPY": "market", "QQQ": "ticker", "AAA": "ticker", "BBB": "ticker",
                     "ETF1": "ticker"}
    assert load(out / "data" / "tickers" / "SPY.json")["panels"]["rates"]["fit"]["beta_market"] is None
    assert isinstance(load(out / "data" / "tickers" / "AAA.json")["panels"]["rates"]["fit"]["beta_market"], float)


def test_the_rates_proxy_listed_as_a_ticker_is_fetched_once_and_has_no_fit(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(rates_world()), tickers=["IEF", "AAA"])
    assert code == 0
    assert fake.calls.count("IEF") == 1
    block = load(out / "data" / "tickers" / "IEF.json")["panels"]["rates"]
    assert block == {"proxy": "IEF", "role": "proxy", "fit": None,
                     "reason": "this fund is the rates measure itself"}
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["rates"]["fit"] is not None


# ---- the bitcoin measure: the rates measure's twin ------------------------------------

def test_the_bitcoin_measure_name_is_the_one_the_panel_uses():
    assert build_mod.CRYPTO_PROXY == "IBIT"


def test_prepare_shared_loads_the_bitcoin_measure_once_and_shares_it(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    fake = Fake({**world(), "IBIT": CRYPTO_FUND})              # the fund's bars run to the end of 2026
    shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), set(), SAT)
    assert shared is not None and shared.crypto_closes is not None
    assert shared.crypto_closes.index[-1] == pd.Timestamp(FRI)         # cut to completed sessions
    pd.testing.assert_series_equal(shared.crypto_closes, completed_sessions(CRYPTO_FUND, SAT),
                                   check_names=False, check_freq=False)
    assert shared.closes["IBIT"] is shared.crypto_closes
    assert fake.calls.count("IBIT") == 1 and fake.calls.index("SPY") < fake.calls.index("IBIT")


def test_prepare_shared_without_the_bitcoin_measure_still_returns_shared(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    for fake in (Fake(crypto_world(), fail={"IBIT"}), Fake(world())):    # raises, and unknown
        shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), set(), SAT)
        assert shared is not None and shared.crypto_closes is None and "IBIT" not in shared.closes
        assert shared.benchmark_fresh is True and shared.as_of == FRI


def test_prepare_shared_does_not_fetch_a_blocked_bitcoin_measure(tmp_path):
    root, cache = make_root(tmp_path), make_cache(tmp_path)
    fake = Fake(crypto_world())
    shared = build_mod.prepare_shared("public", cache, root, fake.fetchers(), {"IBIT"}, SAT)
    assert shared is not None and shared.crypto_closes is None
    assert "IBIT" not in fake.calls and "IBIT" not in shared.closes


def test_a_build_without_the_bitcoin_measure_says_so_in_every_ticker_file(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(crypto_world(), fail={"IBIT"}))
    assert code == 0                                          # the public-output check passed too
    index = load(out / "data" / "index.json")
    assert not [w for w in index["warnings"] if "IBIT" in w or "bitcoin" in w.lower()]
    assert index["tickers"]
    for entry in index["tickers"]:
        item = load(out / "data" / "tickers" / f"{entry['ticker']}.json")
        assert item["ok"] is True, entry["ticker"]
        block = item["panels"]["crypto"]
        assert block["fit"] is None and block["reason"] == "bitcoin measure unavailable"
        assert block["proxy"] == "IBIT"


def test_the_usual_world_has_no_bitcoin_fund_and_still_builds(tmp_path):
    code, out, _, _ = go(tmp_path)                            # world(): no IBIT at all
    assert code == 0
    block = load(out / "data" / "tickers" / "AAA.json")["panels"]["crypto"]
    assert block["fit"] is None and block["reason"] == "bitcoin measure unavailable"


def test_a_public_build_with_the_bitcoin_measure_fits_every_ticker(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(crypto_world()))
    assert code == 0                                          # the public-output check passed
    assert fake.calls.count("IBIT") == 1                      # fetched once, not once per ticker
    roles = {}
    for name in ("SPY", "QQQ", "AAA", "BBB", "ETF1"):
        block = load(out / "data" / "tickers" / f"{name}.json")["panels"]["crypto"]
        assert block["fit"] is not None and block["reason"] == "", name
        assert type(block["fit"]["n"]) is int and block["fit"]["n"] > 100
        assert not {"local", "price"} & set(block), name
        roles[name] = block["role"]
    assert roles == {"SPY": "market", "QQQ": "ticker", "AAA": "ticker", "BBB": "ticker",
                     "ETF1": "ticker"}
    assert load(out / "data" / "tickers" / "SPY.json")["panels"]["crypto"]["fit"]["beta_market"] is None


def test_the_bitcoin_fund_listed_as_a_ticker_is_fetched_once_and_has_no_fit(tmp_path):
    code, out, _, fake = go(tmp_path, fake=Fake(crypto_world()), tickers=["IBIT", "AAA"])
    assert code == 0
    assert fake.calls.count("IBIT") == 1
    block = load(out / "data" / "tickers" / "IBIT.json")["panels"]["crypto"]
    assert block == {"proxy": "IBIT", "role": "proxy", "fit": None,
                     "reason": "this fund is the bitcoin measure itself"}
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["crypto"]["fit"] is not None


def test_the_stale_night_writes_no_other_forecast_rows(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    before = _forecast_bytes(root)
    assert before
    code, _, _, _ = go(tmp_path, fake=Fake(world(), fail={"SPY"}), root=root,
                       cache=tmp_path / "cache", out=out)
    assert code == 0
    assert _forecast_bytes(root) == before


def test_a_stale_night_gives_refreshed_tickers_no_row(tmp_path):
    """HANDOFF item 41: when the benchmark was not refreshed, a ticker whose own prices moved on
    past it gets no forecast row (its file is newer than the site's last session)."""
    d0, d1 = FRI, date(2026, 12, 7)                       # the benchmark's last session, and the next one
    code, out, root, _ = go(tmp_path)                     # the first night: everything fresh, as of d0
    assert code == 0
    assert load(out / "data" / "index.json")["as_of"] == d0.isoformat()
    before = _forecast_bytes(root)
    assert before and all(b"2026-12-07" not in blob for blob in before.values())
    after_close = datetime(2026, 12, 7, 17, 0, tzinfo=NY)
    code, _, _, _ = go(tmp_path, clock=SeqClock(after_close), fake=Fake(world(end=d1), fail={"SPY"}),
                       root=root, cache=tmp_path / "cache", out=out)
    assert code == 0                                      # in public mode, 0 also means the output check passed
    index = load(out / "data" / "index.json")
    assert index["warnings"].count(build_mod.BENCHMARK_STALE_WARNING) == 1
    assert not [w for w in index["warnings"] if w.startswith("forecast log not written")]
    assert index["as_of"] == d0.isoformat()
    for ticker in ("AAA", "BBB", "QQQ"):                  # refreshed one session past the stale benchmark
        assert load(out / "data" / "tickers" / f"{ticker}.json")["as_of"] == d1.isoformat(), ticker
    assert load(out / "data" / "tickers" / "SPY.json")["as_of"] == d0.isoformat()
    assert _forecast_bytes(root) == before                # no row for d1, and no other change


def test_a_benchmark_without_tonights_close_leaves_the_same_warning(tmp_path):
    """The source answers for the benchmark, but its history still ends one session before the other
    tickers' does. No ticker gets a row for the new session, so the page has to say so."""
    d0, d1 = FRI, date(2026, 12, 7)                       # the benchmark's last session, and the next one
    code, out, root, _ = go(tmp_path)                     # the first night: everything fresh, as of d0
    assert code == 0
    before = _forecast_bytes(root)
    evening = datetime(2026, 12, 7, 22, 15, tzinfo=NY)
    late = {**world(end=d1), "SPY": world(end=d0)["SPY"]}
    code, _, _, _ = go(tmp_path, clock=SeqClock(evening), fake=Fake(late), root=root,
                       cache=tmp_path / "cache", out=out)
    assert code == 0
    index = load(out / "data" / "index.json")
    assert index["as_of"] == d0.isoformat()
    assert load(out / "data" / "tickers" / "AAA.json")["as_of"] == d1.isoformat()
    assert _forecast_bytes(root) == before                # no row for d1
    assert index["warnings"].count(build_mod.BENCHMARK_STALE_WARNING) == 1


def test_an_evening_without_a_newer_close_for_any_ticker_leaves_no_warning(tmp_path):
    """The same evening when no ticker has a newer close, as on a market holiday: nothing is missing."""
    code, out, root, _ = go(tmp_path)
    assert code == 0
    before = _forecast_bytes(root)
    evening = datetime(2026, 12, 7, 22, 15, tzinfo=NY)
    code, _, _, _ = go(tmp_path, clock=SeqClock(evening), fake=Fake(world(end=FRI)), root=root,
                       cache=tmp_path / "cache", out=out)
    assert code == 0
    assert load(out / "data" / "index.json")["warnings"] == []
    assert _forecast_bytes(root) == before


def test_stale_ticker_files_removed_and_blocked_on_second_build(tmp_path):
    code, out, root, _ = go(tmp_path, env={})                    # nothing blocked: ZZBLK is built
    assert code == 0 and (out / "data" / "tickers" / "ZZBLK.json").is_file()
    (out / "data" / "tickers" / "OLD.json").write_text("{}", encoding="utf-8")
    root2 = tmp_path / "second"
    root2.mkdir()
    root2 = make_root(root2)                                     # a fresh log, so no ZZBLK in it
    code, _, _, _ = go(tmp_path, env=BLOCK_ENV, out=out, root=root2, cache=tmp_path / "cache")
    assert code == 0
    assert not (out / "data" / "tickers" / "OLD.json").exists()
    assert not (out / "data" / "tickers" / "ZZBLK.json").exists()
    assert whole_word_in_files("ZZBLK", out) == []


def test_blocked_ticker_already_in_the_log_fails_the_guard(tmp_path):
    code, out, root, _ = go(tmp_path, env={})                    # ZZBLK logged while allowed
    assert code == 0
    code, _, _, _ = go(tmp_path, env=BLOCK_ENV, out=out, root=root, cache=tmp_path / "cache")
    assert code == 1
    assert not (tmp_path / "out.staging").exists()          # the old out/ stays as it was, unpublished


def test_tickers_option_and_unknown_ticker(tmp_path):
    data = world()
    data["NEWCO"] = data["AAA"].copy()
    code, out, root, fake = go(tmp_path, fake=Fake(data), tickers=["newco", "AAA", "aaa", "ZZBLK"])
    assert code == 0
    index = load(out / "data" / "index.json")
    assert [(t["ticker"], t["name"], t["kind"]) for t in index["tickers"]] == [
        ("NEWCO", "NEWCO", "stock"), ("AAA", "Alpha Co", "stock")]
    assert "ZZBLK" not in fake.calls


def test_failing_panel_gives_null_block_and_type_name_warning(tmp_path, monkeypatch):
    def explode(ctx):
        raise RuntimeError("secret-path-private-folder")

    panels = [dataclasses.replace(p, compute=explode) if p.id == "compare" else p
              for p in load_panels()]
    monkeypatch.setattr(build_mod, "load_panels", lambda *a, **k: panels)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    item = load(out / "data" / "tickers" / "AAA.json")
    assert item["panels"]["compare"] is None and item["panels"]["trend"] is not None
    warnings = load(out / "data" / "index.json")["warnings"]
    assert "panel compare failed for AAA: RuntimeError" in warnings
    assert whole_word_in_files("secret-path", out) == []
    assert not any("secret" in w for w in warnings)


# ---- the clock -------------------------------------------------------------------------

def test_late_run_writes_no_log_and_exits_0(tmp_path):
    before = datetime(2026, 12, 5, 12, 0, tzinfo=NY)
    after = datetime(2026, 12, 7, 10, 0, tzinfo=NY)               # past Monday 09:30
    clock = SeqClock(before, after)
    code, out, root, _ = go(tmp_path, clock=clock)
    assert code == 0 and clock.n >= 2                              # read at the start and again
    assert not (root / "forecasts" / "log").exists()
    warnings = load(out / "data" / "index.json")["warnings"]
    assert ("forecast log not written: the run started after the next session's cutoff"
            in warnings)
    assert load(out / "data" / "index.json")["built_at"] == "2026-12-05T17:00:00Z"


def test_early_clock_writes_rows_and_second_build_adds_none(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    n = len(read_log(root))
    assert n >= 2 and not any("not written" in w for w in load(out / "data" / "index.json")["warnings"])
    code, _, _, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out)
    assert code == 0 and len(read_log(root)) == n


# ---- survivorship: a ticker that left the universe is still graded ----------------------

NEXT_FRI = date(2026, 12, 11)                      # the fifth session after FRI
NEXT_SAT = datetime(2026, 12, 12, 12, 0, tzinfo=NY)
WITHOUT_BBB = "".join(ln for ln in UNIVERSE.splitlines(keepends=True) if not ln.startswith("BBB,"))


def second_night(tmp_path, universe=WITHOUT_BBB, env=BLOCK_ENV, fail=()):
    """Night one builds the full universe; night two, a week later, builds `universe`."""
    code, out, root, _ = go(tmp_path)
    assert code == 0
    assert "BBB" in set(read_log(root)["ticker"])
    (root / "config" / "universe.csv").write_text(universe, encoding="utf-8")
    fake = Fake(world(end=NEXT_FRI), fail=fail)
    code = build("public", out, tmp_path / "cache", root, SeqClock(NEXT_SAT),
                 fetchers=fake.fetchers(), env=env)
    return code, out, root, fake


def test_a_ticker_dropped_from_the_universe_is_still_graded(tmp_path):
    code, out, root, fake = second_night(tmp_path)
    assert code == 0
    g = read_grades(root)
    mine = g[(g["ticker"] == "BBB") & (g["date"] == FRI.isoformat())]
    assert list(mine["horizon"]) == [5]                      # the 21-session row has not matured
    assert "BBB" in fake.calls                               # fetched, for grading only
    # no payload, no forecast row, no index entry for it
    assert not (out / "data" / "tickers" / "BBB.json").exists()
    assert "BBB" not in {t["ticker"] for t in load(out / "data" / "index.json")["tickers"]}
    log = read_log(root)
    assert "BBB" not in set(log[log["date"] == NEXT_FRI.isoformat()]["ticker"])
    assert load(out / "data" / "scorecard.json")["ungraded_matured"] == 0


def test_a_blocked_ticker_is_not_fetched_for_grading(tmp_path):
    code, out, root, fake = second_night(tmp_path, env={"STOCKDASH_BLOCKED": "zzblk,bbb"})
    assert "BBB" not in fake.calls
    assert "BBB" not in set(read_grades(root)["ticker"])
    assert code == 1                                         # its old log rows now fail the guard


def test_ungraded_matured_counts_rows_past_their_outcome_date_with_no_grade(tmp_path):
    code, out, root, fake = second_night(tmp_path, fail={"BBB"})       # no closes to grade it
    assert code == 0
    assert "BBB" not in set(read_grades(root)["ticker"])
    assert load(out / "data" / "scorecard.json")["ungraded_matured"] == 1
    # the 21-session rows have not reached their outcome date and are not counted


def rates_second_night(tmp_path, first):
    """Night one builds `first` (tickers); night two, a week later, builds AAA alone. The rates
    proxy is never among night two's rows."""
    code, out, root, _ = go(tmp_path, fake=Fake(rates_world()), tickers=first)
    assert code == 0
    fake = Fake(rates_world(end=NEXT_FRI))
    code = build("public", out, tmp_path / "cache", root, SeqClock(NEXT_SAT),
                 fetchers=fake.fetchers(), tickers=["AAA"], env=BLOCK_ENV)
    assert code == 0
    return root, fake


def test_a_pending_forecast_of_the_rates_proxy_is_graded_when_it_is_not_in_tonights_rows(tmp_path):
    root, fake = rates_second_night(tmp_path, ["IEF", "AAA"])
    assert "IEF" in set(read_log(root)["ticker"])                      # night one logged it
    g = read_grades(root)
    mine = g[(g["ticker"] == "IEF") & (g["date"] == FRI.isoformat())]
    assert list(mine["horizon"]) == [5]                                # graded: the 5-session row matured
    assert fake.calls.count("IEF") == 1                                # the one fetch of prepare_shared


def test_the_rates_proxy_with_no_pending_row_grades_nothing_and_is_fetched_once(tmp_path):
    root, fake = rates_second_night(tmp_path, ["AAA"])
    assert "IEF" not in set(read_log(root)["ticker"])
    assert set(read_grades(root)["ticker"]) == {"AAA"}
    assert fake.calls.count("IEF") == 1 and sorted(set(fake.calls)) == ["AAA", "IBIT", "IEF", "SPY"]


def crypto_second_night(tmp_path, first):
    """Night one builds `first` (tickers); night two, a week later, builds AAA alone. The bitcoin
    measure is never among night two's rows."""
    code, out, root, _ = go(tmp_path, fake=Fake(crypto_world()), tickers=first)
    assert code == 0
    fake = Fake(crypto_world(end=NEXT_FRI))
    code = build("public", out, tmp_path / "cache", root, SeqClock(NEXT_SAT),
                 fetchers=fake.fetchers(), tickers=["AAA"], env=BLOCK_ENV)
    assert code == 0
    return root, fake


def test_a_pending_forecast_of_the_bitcoin_measure_is_graded_when_it_is_not_in_tonights_rows(tmp_path):
    root, fake = crypto_second_night(tmp_path, ["IBIT", "AAA"])
    assert "IBIT" in set(read_log(root)["ticker"])                     # night one logged it
    g = read_grades(root)
    mine = g[(g["ticker"] == "IBIT") & (g["date"] == FRI.isoformat())]
    assert list(mine["horizon"]) == [5]                                # graded: the 5-session row matured
    assert fake.calls.count("IBIT") == 1                               # the one fetch of prepare_shared


def test_the_bitcoin_measure_with_no_pending_row_grades_nothing_and_is_fetched_once(tmp_path):
    root, fake = crypto_second_night(tmp_path, ["AAA"])
    assert "IBIT" not in set(read_log(root)["ticker"])
    assert set(read_grades(root)["ticker"]) == {"AAA"}
    assert fake.calls.count("IBIT") == 1 and sorted(set(fake.calls)) == ["AAA", "IBIT", "IEF", "SPY"]


def test_damaged_log_lines_are_ignored_with_a_warning_and_the_night_still_logs(tmp_path):
    code, out, root, _ = go(tmp_path, clock=SeqClock(datetime(2026, 12, 4, 22, 15, tzinfo=NY)),
                            fake=Fake(world(end=FRI)))
    assert code == 0
    n = len(read_log(root))
    log = next((root / "forecasts" / "log").glob("*.csv"))
    log.write_bytes(log.read_bytes() + b"2026-12-07,AAA,5,0.0")           # a write cut short
    before = log.read_bytes()
    monday = date(2026, 12, 7)
    code, out, root, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out,
                            clock=SeqClock(datetime(2026, 12, 7, 22, 15, tzinfo=NY)),
                            fake=Fake(world(end=monday)))
    warnings = load(out / "data" / "index.json")["warnings"]
    assert code == 0 and "forecast log has 1 damaged line(s); they are ignored" in warnings
    assert log.read_bytes().startswith(before)                          # never rewritten
    log_now = read_log(root)
    assert len(log_now) > n and monday.isoformat() in set(log_now["date"])      # tonight is logged
    assert "AAA" in set(log_now[log_now["date"] == monday.isoformat()]["ticker"])
    # a third night: the fragment now sits in the middle of the file, and is still just ignored
    code, out, root, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out,
                            clock=SeqClock(datetime(2026, 12, 8, 22, 15, tzinfo=NY)),
                            fake=Fake(world(end=date(2026, 12, 8))))
    assert code == 0
    assert "forecast log has 1 damaged line(s); they are ignored" in load(out / "data" / "index.json")["warnings"]


def test_damaged_grades_lines_are_ignored_with_a_warning(tmp_path):
    code, out, root, _ = second_night(tmp_path, universe=UNIVERSE)
    assert code == 0 and len(read_grades(root)) > 0
    grades = next((root / "forecasts" / "grades").glob("*.csv"))
    grades.write_bytes(grades.read_bytes() + b"2026-12-04,AAA,5,2026-12-1")
    code, out, root, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out,
                            clock=SeqClock(NEXT_SAT), fake=Fake(world(end=NEXT_FRI)))
    warnings = load(out / "data" / "index.json")["warnings"]
    assert code == 0 and "forecast grades have 1 damaged line(s); they are ignored" in warnings
    assert not any("last line" in w for w in warnings)


WED = date(2026, 11, 25)                          # the session before the Thanksgiving holiday


def test_a_holiday_night_with_nothing_new_to_write_is_silent(tmp_path):
    """The night before, the previous session's rows were logged. On the holiday evening the
    cutoff has passed and the data has not moved: nothing is new, so no warning."""
    evening = datetime(2026, 11, 25, 22, 15, tzinfo=NY)
    holiday = datetime(2026, 11, 26, 22, 15, tzinfo=NY)
    code, out, root, _ = go(tmp_path, clock=SeqClock(evening), fake=Fake(world(end=WED)))
    assert code == 0
    n = len(read_log(root))
    assert n >= 2
    code, out, root, _ = go(tmp_path, clock=SeqClock(holiday), fake=Fake(world(end=WED)),
                            root=root, cache=tmp_path / "cache", out=out)
    index = load(out / "data" / "index.json")
    assert code == 0 and index["as_of"] == WED.isoformat()
    assert not any("forecast log" in w for w in index["warnings"]), index["warnings"]
    assert len(read_log(root)) == n


def test_a_late_run_that_has_rows_not_yet_logged_still_warns(tmp_path):
    evening = datetime(2026, 11, 25, 22, 15, tzinfo=NY)
    holiday = datetime(2026, 11, 26, 22, 15, tzinfo=NY)
    code, out, root, _ = go(tmp_path, clock=SeqClock(evening), fake=Fake(world(end=WED)),
                            tickers=["AAA"])
    assert code == 0
    n = len(read_log(root))
    code, out, root, _ = go(tmp_path, clock=SeqClock(holiday), fake=Fake(world(end=WED)),
                            root=root, cache=tmp_path / "cache", out=out)
    warnings = load(out / "data" / "index.json")["warnings"]
    assert code == 0 and build_mod.LOG_LATE_WARNING in warnings
    assert len(read_log(root)) == n                     # still nothing appended after the cutoff


def tuesday(hour, minute):
    return datetime(2026, 12, 8, hour, minute, tzinfo=NY)


@pytest.mark.parametrize("hour,minute,as_of", [(11, 0, "2026-12-07"), (16, 29, "2026-12-07"),
                                                (16, 30, "2026-12-08")])
def test_completed_sessions_only_in_public_mode(tmp_path, hour, minute, as_of):
    fake = Fake(world(date(2026, 12, 9)))                          # bars dated today and tomorrow
    code, out, root, _ = go(tmp_path, clock=SeqClock(tuesday(hour, minute)), fake=fake)
    assert code == 0
    index = load(out / "data" / "index.json")
    assert index["as_of"] == as_of
    assert load(out / "data" / "tickers" / "SPY.json")["return_dates"][-1] == as_of
    log = read_log(root)
    assert "2026-12-08" not in set(log["date"]) or as_of == "2026-12-08"
    assert "2026-12-09" not in set(log["date"])
    if as_of == "2026-12-08":
        assert set(log["date"]) == {"2026-12-08"}


def cached_dates(tmp_path, name):
    return set(pd.read_csv(tmp_path / "cache" / f"{name}.csv")["date"])


def test_local_mode_shows_the_last_completed_close_and_caches_no_partial_bar(tmp_path):
    fake = Fake(world(date(2026, 12, 9)))
    code, out, root, _ = go(tmp_path, mode="local", clock=SeqClock(tuesday(11, 0)), fake=fake)
    assert code == 0                                                                # (d)
    assert load(out / "data" / "index.json")["as_of"] == "2026-12-07"
    assert max(cached_dates(tmp_path, "AAA")) == "2026-12-07"
    assert max(cached_dates(tmp_path, "SPY")) == "2026-12-07"


def test_cache_holds_completed_sessions_only(tmp_path):
    fake = Fake(world(date(2026, 12, 8)))
    code, out, root, _ = go(tmp_path, clock=SeqClock(tuesday(11, 0)), fake=fake)    # (a)
    assert code == 0
    for name in ("SPY", "AAA", "BBB"):
        assert "2026-12-08" not in cached_dates(tmp_path, name)
        assert "2026-12-07" in cached_dates(tmp_path, name)


def test_cached_partial_bar_is_not_used_when_the_evening_fetch_fails(tmp_path):
    go(tmp_path, clock=SeqClock(tuesday(11, 0)), fake=Fake(world(date(2026, 12, 8))))
    # (b) a ticker whose fetch raises at 17:00 keeps its older close, so it gets no row for today
    root, cache, out = tmp_path / "root", tmp_path / "cache", tmp_path / "out"
    code, _, _, _ = go(tmp_path, clock=SeqClock(tuesday(17, 0)), root=root, cache=cache, out=out,
                       fake=Fake(world(date(2026, 12, 8)), fail={"AAA"}))
    assert code == 0
    index = load(out / "data" / "index.json")
    aaa = next(t for t in index["tickers"] if t["ticker"] == "AAA")
    assert index["as_of"] == "2026-12-08" and aaa["as_of"] == "2026-12-07"
    log = read_log(root)
    assert "AAA" not in set(log["ticker"]) and "2026-12-08" in set(log["date"])


def test_cached_partial_bar_is_not_used_when_spy_fetch_fails(tmp_path):
    go(tmp_path, clock=SeqClock(tuesday(11, 0)), fake=Fake(world(date(2026, 12, 8))))
    root, cache, out = tmp_path / "root", tmp_path / "cache", tmp_path / "out"
    code, _, _, _ = go(tmp_path, clock=SeqClock(tuesday(17, 0)), root=root, cache=cache, out=out,
                       fake=Fake(world(date(2026, 12, 8)), fail={"SPY"}))       # (c)
    assert code == 0
    assert load(out / "data" / "index.json")["as_of"] == "2026-12-07"
    assert "2026-12-08" not in set(read_log(root)["date"])


def test_evening_run_with_working_fetch_keeps_todays_bar(tmp_path):
    code, out, root, _ = go(tmp_path, clock=SeqClock(tuesday(17, 0)),
                            fake=Fake(world(date(2026, 12, 8))))                 # (e)
    assert code == 0
    assert "2026-12-08" in cached_dates(tmp_path, "AAA")
    assert load(out / "data" / "index.json")["as_of"] == "2026-12-08"
    assert set(read_log(root)["date"]) == {"2026-12-08"}


def test_short_interest_is_dated_in_new_york(tmp_path):
    fake = Fake(world())
    seen = []
    fake.short_interest = lambda today: seen.append(today) or (si_rows(), date(2026, 11, 13))
    late_utc = datetime(2026, 12, 6, 2, 0, tzinfo=ZoneInfo("UTC"))    # Saturday 21:00 in New York
    code, _, _, _ = go(tmp_path, clock=SeqClock(late_utc), fake=fake)
    assert code == 0 and seen == [date(2026, 12, 5)]


def test_completed_sessions_helper():
    s = world(date(2026, 12, 9))["AAA"]
    assert completed_sessions(s, tuesday(11, 0)).index[-1] == pd.Timestamp("2026-12-07")
    assert completed_sessions(s, tuesday(16, 29)).index[-1] == pd.Timestamp("2026-12-07")
    assert completed_sessions(s, tuesday(16, 30)).index[-1] == pd.Timestamp("2026-12-08")
    assert completed_sessions(s, tuesday(23, 59)).index[-1] == pd.Timestamp("2026-12-08")
    utc = datetime(2026, 12, 8, 21, 30, tzinfo=ZoneInfo("UTC"))      # 16:30 in New York
    assert completed_sessions(s, utc).index[-1] == pd.Timestamp("2026-12-08")
    with pytest.raises(ValueError):
        completed_sessions(s, datetime(2026, 12, 8, 17, 0))


def test_only_current_tickers_get_a_forecast_row(tmp_path):
    data = world(date(2026, 12, 7))
    data["BBB"] = data["BBB"][data["BBB"].index <= pd.Timestamp("2026-12-04")]    # a session behind
    clock = SeqClock(datetime(2026, 12, 7, 20, 0, tzinfo=NY))
    code, out, root, _ = go(tmp_path, clock=clock, fake=Fake(data))
    assert code == 0
    log = read_log(root)
    assert set(log[log["ticker"] == "AAA"]["date"]) == {"2026-12-07"}
    assert "BBB" not in set(log["ticker"])
    index = load(out / "data" / "index.json")
    bbb = next(t for t in index["tickers"] if t["ticker"] == "BBB")
    assert bbb["as_of"] == "2026-12-04" and bbb["ok"] is True
    assert index["as_of"] == "2026-12-07"


def test_matured_forecasts_are_graded_into_the_panels(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0 and read_grades(root).empty
    friday = datetime(2026, 12, 11, 17, 0, tzinfo=NY)
    code, _, _, _ = go(tmp_path, clock=SeqClock(friday), fake=Fake(world(date(2026, 12, 11))),
                       root=root, cache=tmp_path / "cache", out=out)
    assert code == 0
    grades = read_grades(root)
    assert set(grades["horizon"]) == {5} and set(grades["date"]) == {"2026-12-04"}
    block = load(out / "data" / "tickers" / "AAA.json")["panels"]["scorecard"]
    assert block["5"]["n"] == 1 and block["21"]["n"] == 0
    assert load(out / "data" / "scorecard.json")["first_forecast_date"] == "2026-12-04"


def test_local_build_writes_no_log(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(build_mod, "check_public_output", lambda *a, **k: called.append(1) or [])
    code, out, root, _ = go(tmp_path, mode="local")
    assert code == 0 and called == []
    assert not (root / "forecasts").exists()
    for name in ("AAA", "SPY", "ETF1"):
        item = load(out / "data" / "tickers" / f"{name}.json")
        assert "price" in item and item["mode"] == "local"
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["compare"]["local"]["price"]


def test_guard_failure_gives_exit_1(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "check_public_output", lambda *a, **k: ["x.json: a problem"])
    code, _, _, _ = go(tmp_path)
    assert code == 1


# ---- main ------------------------------------------------------------------------------

def test_main_wires_the_arguments(tmp_path, monkeypatch):
    seen = {}

    def fake_build(mode, out_dir, cache_dir, root, clock, fetchers=None, tickers=None, env=None):
        seen.update(mode=mode, out=out_dir, cache=cache_dir, root=root, clock=clock,
                    tickers=tickers)
        return 7

    monkeypatch.setattr(build_mod, "build", fake_build)
    code = main(["--mode", "public", "--out", str(tmp_path / "o"), "--cache", str(tmp_path / "c"),
                 "--tickers", "aaa, bbb"])
    assert code == 7
    assert seen["mode"] == "public" and seen["out"] == tmp_path / "o"
    assert seen["cache"] == tmp_path / "c" and seen["tickers"] == ["AAA", "BBB"]
    assert seen["root"] == REPO
    now = seen["clock"]()
    assert now.tzinfo is not None and now.utcoffset() is not None
    assert now.tzinfo.key == "America/New_York"
    main(["--mode", "local"])
    assert seen["mode"] == "local" and seen["tickers"] is None
    assert seen["out"] == Path("out") and seen["cache"] == Path("cache")
    with pytest.raises(SystemExit):
        main(["--mode", "other"])


# ---- the page --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def page():
    return render_page(load_panels(), "public")


def test_page_has_every_panel_and_orders_scripts(page):
    for p in load_panels():
        assert f'data-panel="{p.id}"' in page
        assert f'registerPanel("{p.id}"' in page
    assert page.count(CHART_URL) == 1
    tag = re.search(r"<script[^>]*" + re.escape(CHART_URL) + r"[^>]*>", page).group(0)
    assert f'integrity="{CHART_INTEGRITY}"' in tag and 'crossorigin="anonymous"' in tag
    first_register = page.index("registerPanel(")
    assert page.index(COMMON_JS) < first_register
    assert page.index('src="static/app.js"') < page.index(COMMON_JS)
    assert (page.index('src="static/app.js"') < page.index('src="static/focus_chart.js"')
            < page.index(COMMON_JS))
    assert page.index('src="static/app.js"') < first_register
    assert page.index('rel="stylesheet" href="static/style.css"') < page.index(CHART_URL)
    assert FOOTER in page
    assert page.index("data-panel=") > page.index('id="warnings"')
    assert page.index('id="warnings"') < page.index('id="focus-card"') < page.index("data-panel=")
    assert page.rindex(FOOTER) > page.rindex("registerPanel(")


STAY_IDS = ["ticker-input", "ticker-list", "add-ticker", "message", "chosen", "panel-toggles", "warnings",
            "status", "mode-banner", "focus-card", "range-buttons", "chart-switches", "focus-body"]
NEW_IDS = ["theme-switch", "settings-button", "settings", "ticker-head", "head-symbol", "head-name",
           "head-kind", "head-change", "head-price", "head-asof", "head-note", "key-figures", "panel-tabs"]


def test_page_layout_scripts_headings_and_ids(page):
    layout, app, focus = (page.index(f'src="static/{n}.js"') for n in ("layout", "app", "focus_chart"))
    assert page.index("<body") < layout < app < focus < page.index(COMMON_JS) < page.index("<header")
    assert page.count("<h1") == 1 and '<h1 id="head-symbol">' in page
    for pid in STAY_IDS + NEW_IDS:
        assert page.count(f'id="{pid}"') == 1, pid
    assert "focus-tabs" not in page
    order = ['<header class="topbar">', 'id="ticker-head"', 'id="focus-card"', 'id="key-figures"',
             'id="panel-tabs"', "data-panel=", 'id="status"', "<footer>"]
    places = [page.index(part) for part in order]
    assert places == sorted(places), order
    assert page.index('id="message"') < page.index("<main")
    assert page.index('id="settings"') < page.index("<main")
    assert page.index('id="panel-toggles"') > page.index('id="settings"')
    assert re.search(r'<div id="settings"[^>]*\bhidden\b', page)
    assert re.search(r'<button id="settings-button" type="button" aria-expanded="false" aria-controls="settings">Panels<', page)
    assert re.search(r'<label class="vh" for="ticker-input">', page)
    assert '<label class="vh" for="ticker-input">Ticker (up to eight)</label>' in page
    assert "up to four" not in page
    assert 'placeholder="Add a ticker"' in page


def test_page_has_the_radar_bell_in_the_top_bar_before_the_theme_switch(page):
    for pid in ("radar-bell", "radar-count"):
        assert page.count(f'id="{pid}"') == 1, pid
    bell = re.search(r'<button id="radar-bell" type="button" class="bell" aria-label="Radar" hidden>(.*?)</button>', page, re.S)
    assert bell, "the bell is a hidden button with the label Radar"
    inner = bell.group(1)
    assert re.search(r'<svg [^>]*aria-hidden="true"', inner) and "<path" in inner
    assert inner.count('<span id="radar-count" class="bell-badge" hidden></span>') == 1
    assert page.index('<header class="topbar">') < page.index('id="radar-bell"') < page.index('id="theme-switch"')
    assert page.index('id="theme-switch"') < page.index('id="settings-button"') < page.index("</header>")
    for pair in ("=" + ">", "-" + ">", "<" + "-"):         # built piecewise: this file never holds them
        assert pair not in bell.group(0), pair


def test_stylesheet_styles_the_bell_and_its_badge():
    css = STYLE.read_text(encoding="utf-8")
    bell, badge = _css_rule(css, ".bell"), _css_rule(css, ".bell-badge")
    assert "position: relative" in bell and "var(--card)" in bell and "var(--border)" in bell
    assert "position: absolute" in badge and "var(--accent)" in badge
    assert "color: var(--bg)" in badge and "#fff" not in badge        # readable on the accent in both themes
    assert re.search(r"\.bell svg\s*\{[^}]*stroke:\s*currentColor", css)


def test_page_outside_resources_and_urls(page):
    http = re.findall(r"https?://[^\s\"'<>)]+", page)
    assert http == [CHART_URL]
    assert not re.search(r"""(?:href|src|action)\s*=\s*["']/""", page)
    assert not re.search(r"""fetch\(\s*["']/""", page)
    assert page.count("<script src=") == 7                        # the chart library and the page's six scripts
    assert page.index("static/market.js") < page.index('static/motion.js" defer')   # movement comes last and waits for the page
    assert "<link " in page and page.count("<link ") == 4        # the stylesheet and the three install links
    for tag in re.findall(r"<link\s[^>]*>", page):
        href = re.search(r'\bhref="([^"]*)"', tag).group(1)
        assert href and not href.startswith(("http", "//", "/")), tag
    assert render_page(load_panels(), "local").count("<link ") == 1


INSTALL_TAGS = ['<link rel="manifest" href="manifest.webmanifest">',
                '<meta name="theme-color" content="#0f1217">',
                '<link rel="icon" href="static/icons/icon-192.png">',
                '<link rel="apple-touch-icon" href="static/icons/apple-touch-icon.png">']


def test_public_page_has_the_four_install_tags_in_its_head_and_the_local_page_none(page):
    local = render_page(load_panels(), "local")
    head = page[page.index("<head>"):page.index("</head>")]
    for tag in INSTALL_TAGS:
        assert head.count(tag) == 1, tag
        assert tag not in local, tag
    for word in ("manifest", "theme-color", "apple-touch-icon", 'rel="icon"', "static/icons"):
        assert word not in local, word


APP = REPO / "site" / "static" / "app.js"
LAYOUT = REPO / "site" / "static" / "layout.js"
FOCUS = REPO / "site" / "static" / "focus_chart.js"
TEMPLATE = REPO / "site" / "templates" / "index.html.j2"
UNSAFE = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(")


def test_app_js_and_template_safety_rules(page):
    app = APP.read_text(encoding="utf-8")
    tpl = TEMPLATE.read_text(encoding="utf-8")
    for name, text in (("app.js", app), ("template", tpl), ("page", page)):
        assert not UNSAFE.search(text), name
    app.encode("ascii")
    assert "http" not in app
    assert not re.search(r"""["']/""", app), "app.js must not use a URL that starts with /"
    assert not re.search(r"\b(buy|sell|buying|selling)\b", app + tpl, re.I)
    assert not any(a in app + tpl for a in "\u2191\u2193\u25b2\u25bc\u2b06\u2b07")
    assert "stockdash:v1" in app and "DOMContentLoaded" in app


def test_app_js_and_template_have_no_arrow_pairs():
    pairs = ["=" + ">", "-" + ">", "<" + "-"]       # built piecewise: this file never holds them
    for path in (APP, TEMPLATE):
        text = path.read_text(encoding="utf-8")
        for pair in pairs:
            assert pair not in text, (path.name, pair)


def test_built_site_serves_relative_urls_only(site):
    html = (site["out"] / "index.html").read_text(encoding="utf-8")
    assert 'src="static/app.js"' in html and 'href="static/style.css"' in html
    assert 'src="static/focus_chart.js"' in html
    assert (site["out"] / "static" / "focus_chart.js").is_file()
    css = (site["out"] / "static" / "style.css").read_text(encoding="utf-8")
    assert "http" not in css and "@import" not in css and "url(" not in css


def test_built_site_has_the_layout_script(site):
    html = (site["out"] / "index.html").read_text(encoding="utf-8")
    assert 'src="static/layout.js"' in html
    assert (site["out"] / "static" / "layout.js").is_file()


def test_stylesheet_declares_both_colour_schemes():
    css = (REPO / "site" / "static" / "style.css").read_text(encoding="utf-8")
    assert re.search(r":root\s*\{[^}]*color-scheme:\s*light dark;", css)


def test_stylesheet_lets_wrap_cells_tables_break_their_text_cells():
    css = (REPO / "site" / "static" / "style.css").read_text(encoding="utf-8")
    cells = _css_rule(css, "table.wrap-cells th, table.wrap-cells td")
    assert re.search(r"white-space:\s*normal\s*;", cells)
    assert "table.wrap-cells th, table.wrap-cells td { white-space: normal; }" in css
    # `.wrap` is the page container's class: no rule names a table of that class
    assert "table.wrap " not in css and "table.wrap{" not in css
    assert "table.wrap," not in css


def test_stylesheet_narrows_the_cell_padding_of_wrap_cells_tables_at_phone_width():
    css = (REPO / "site" / "static" / "style.css").read_text(encoding="utf-8")
    start = css.index("@media (max-width: 600px) {")
    block = css[start:css.index("\n}", start)]
    assert ("  table.wrap-cells th, table.wrap-cells td { padding-left: 6px; padding-right: 6px; }"
            in block)


def test_stylesheet_gives_each_table_its_own_sideways_scroll_box():
    css = (REPO / "site" / "static" / "style.css").read_text(encoding="utf-8")
    assert re.search(r"overflow-x:\s*auto\s*;", _css_rule(css, ".table-scroll"))
    assert "table { border-collapse: collapse; margin: 8px 0; min-width: 100%; }" in css
    assert ".panel-body, .focus-body { overflow-x: auto; }" in css


STYLE = REPO / "site" / "static" / "style.css"
THEME_NAMES = {"--bg", "--card", "--card2", "--border", "--text", "--muted", "--grid", "--accent",
               "--accent-rgb", "--pos", "--neg", "--mk-earn", "--mk-div", "--mk-split", "--mk-fed",
               "--mk-cpi", "--cmp1", "--cmp2", "--cmp3", "--cmp4", "--cmp5", "--cmp6", "--cmp7",
               "--hm-d3", "--hm-d2", "--hm-d1", "--hm-0", "--hm-u1", "--hm-u2", "--hm-u3", "--hm-ink", "--hm-ink3",
               "--warn-bg", "--warn-line", "--shadow"}
TRIPLETS = ["--accent-rgb", "--mk-earn", "--mk-div", "--mk-split", "--mk-fed", "--mk-cpi", "--cmp1", "--cmp2"]
STYLED_CLASSES = ["topbar", "tb-in", "brand", "picker", "chips", "chip", "sym", "rm", "seg", "pills", "head",
                  "chg", "badge-type", "note", "card", "chartcard", "toolbar", "cards", "kcard", "tabs",
                  "tab", "panel", "caption", "pos", "neg", "muted", "vh", "settings", "banner", "warnings",
                  "message", "status", "panel-failed", "warning", "toggle", "toggles"]


def _declared(rule: str) -> dict:
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+);", rule)}


def test_stylesheet_theme_value_sets():
    css = STYLE.read_text(encoding="utf-8")
    light = _css_rule(css, ":root")
    dark = _css_rule(css, ':root[data-theme="dark"]')
    for rule in (light, dark):
        names = re.findall(r"(--[\w-]+)\s*:", rule)
        assert len(names) == len(set(names))
        assert set(names) == THEME_NAMES
    assert re.search(r"color-scheme:\s*dark;", dark)
    assert re.search(r"color-scheme:\s*light;", _css_rule(css, ':root[data-theme="light"]'))
    a, b = _declared(light), _declared(dark)
    for name in TRIPLETS:
        for values in (a, b):
            assert re.fullmatch(r"\d+\s*,\s*\d+\s*,\s*\d+", values[name]), name
    assert a["--mk-split"] == "100,115,135" and b["--mk-split"] == "154,167,186"
    assert a["--mk-split"] != a["--cmp1"] and b["--mk-split"] != b["--cmp1"]
    assert (a["--warn-bg"], a["--warn-line"]) == ("#fff4dd", "#e0b252")
    assert (b["--warn-bg"], b["--warn-line"]) == ("#3a3017", "#8a6d25")
    assert a["--bg"] != b["--bg"] and a["--text"] != b["--text"]


def test_third_compare_colour_is_a_triplet_that_differs_from_the_first_two():
    css = STYLE.read_text(encoding="utf-8")
    light = _declared(_css_rule(css, ":root"))
    dark = _declared(_css_rule(css, ':root[data-theme="dark"]'))
    assert light["--cmp3"] == "127,124,10" and dark["--cmp3"] == "131,139,40"
    for values in (light, dark):
        assert re.fullmatch(r"\d+\s*,\s*\d+\s*,\s*\d+", values["--cmp3"])
        assert len({values[f"--cmp{n}"] for n in range(1, 8)}) == 7


def test_the_four_added_compare_colours_have_exact_values_in_each_theme():
    css = STYLE.read_text(encoding="utf-8")
    light = _declared(_css_rule(css, ":root"))
    dark = _declared(_css_rule(css, ':root[data-theme="dark"]'))
    assert [light[f"--cmp{n}"] for n in (4, 5, 6, 7)] == ["43,162,165", "228,99,9", "161,112,235", "194,61,127"]
    assert [dark[f"--cmp{n}"] for n in (4, 5, 6, 7)] == ["22,148,159", "220,119,2", "95,94,171", "187,54,121"]
    # all seven were picked again together
    assert [light[f"--cmp{n}"] for n in (1, 2, 3)] == ["138,57,21", "118,41,155", "127,124,10"]
    assert [dark[f"--cmp{n}"] for n in (1, 2, 3)] == ["151,85,50", "176,102,218", "131,139,40"]
    for values in (light, dark):
        for n in range(1, 8):
            assert re.fullmatch(r"\d+\s*,\s*\d+\s*,\s*\d+", values[f"--cmp{n}"]), n
        assert len({values[f"--cmp{n}"] for n in range(1, 8)}) == 7


def test_the_chosen_tickers_wrap_onto_further_lines():
    css = STYLE.read_text(encoding="utf-8")
    rule = _css_rule(css, ".chips")
    assert re.search(r"flex-wrap:\s*wrap\s*;", rule) and "display: flex" in rule
    assert re.search(r'<ul id="chosen" class="chips"', TEMPLATE.read_text(encoding="utf-8"))
    assert "white-space: nowrap" in _css_rule(css, ".chip")


def test_every_var_in_the_page_files_names_a_defined_property():
    defined = set(re.findall(r"(--[\w-]+)\s*:", _css_rule(STYLE.read_text(encoding="utf-8"), ":root")))
    static, templates = REPO / "site" / "static", REPO / "site" / "templates"
    files = (sorted(static.glob("*.css")) + sorted(static.glob("*.js")) + sorted(templates.glob("*.j2"))
             + sorted((REPO / "panels").glob("*.py")))
    used: dict = {}
    for path in files:
        for name in re.findall(r"var\(\s*(--[\w-]+)", path.read_text(encoding="utf-8")):
            used.setdefault(name, set()).add(path.name)
    assert used, "the stylesheet uses its custom properties"
    assert {n: sorted(f) for n, f in used.items() if n not in defined} == {}
    assert "--fg" not in defined and "--line" not in defined


def test_stylesheet_styles_the_page_classes_and_keeps_its_rules():
    css = STYLE.read_text(encoding="utf-8")
    for name in STYLED_CLASSES:
        assert re.search(r"\." + re.escape(name) + r"(?![\w-])", css), name
    assert "[hidden] { display: none !important; }" in css
    vh = _css_rule(css, ".vh")
    assert "clip" in vh and "display: none" not in vh and "visibility: hidden" not in vh
    pill_input = _css_rule(css, ".pills .toggle input")
    assert "display: none" not in pill_input and "visibility: hidden" not in pill_input
    for state in ("checked", "disabled", "focus-visible"):
        assert re.search(r"\.pills[^{]*input:" + state + r"\s*\+\s*span\s*\{", css), state
    for width in ("1000px", "640px", "600px"):
        assert f"@media (max-width: {width})" in css, width
    for columns in ("repeat(7,", "repeat(4,", "repeat(2,"):
        assert columns in css, columns


def test_stylesheet_hides_each_panels_own_heading_to_the_eye_only():
    css = STYLE.read_text(encoding="utf-8")
    rule = _css_rule(css, ".panel > h2")
    assert "position: absolute" in rule and "clip" in rule
    assert "display: none" not in rule and "visibility: hidden" not in rule
    assert re.search(r"\.tabs:empty\s*\{[^}]*display:\s*none", css)


def test_stylesheet_makes_the_tab_row_the_offset_parent_of_its_tabs():
    css = STYLE.read_text(encoding="utf-8")
    rule = _css_rule(css, ".tabs")
    assert "position: relative" in rule
    assert "overflow-x: auto" in rule and "display: flex" in rule
    # the class is the tab row's alone: one element of the page template carries it
    template = (REPO / "site" / "templates" / "index.html.j2").read_text(encoding="utf-8")
    assert len(re.findall(r'class="[^"]*\btabs\b', template)) == 1
    assert re.search(r'id="panel-tabs" class="tabs"', template)


def test_stylesheet_keeps_the_chips_in_one_row_at_phone_width():
    css = STYLE.read_text(encoding="utf-8")
    block = re.search(r"@media \(max-width: 640px\) \{(.*?)\n\}", css, re.S)
    assert block, "no 640px block"
    chips = re.findall(r"(?:^|\})\s*\.chips\s*\{([^}]*)\}", "}" + block.group(1))
    assert len(chips) == 1, "one .chips rule in the 640px block"
    assert "flex-wrap: nowrap" in chips[0]
    assert "order: 5" in chips[0] and "flex: 1 1 100%" in chips[0]      # the rule that was there is kept
    base = _css_rule(css, ".chips")
    assert "flex-wrap: wrap" in base and "overflow-x: auto" in base     # wider screens wrap as before
    # no other phone-width block touches the chips
    for other in re.findall(r"@media \(max-width: (?:1000|600)px\) \{(.*?)\n\}", css, re.S):
        assert ".chips" not in other


def test_templates_found_by_the_module_not_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert FOOTER_LOCAL in render_page(load_panels(), "local")
    assert FOOTER in render_page(load_panels(), "public")
    assert "no price levels" not in render_page(load_panels(), "local")


@needs_node
def test_app_js_syntax():
    r = subprocess.run([NODE, "--check", str(APP)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const appSource = fs.readFileSync(process.argv[2], "utf8");
const layoutSource = fs.readFileSync(process.argv[3], "utf8");
const chartSource = fs.readFileSync(process.argv[4], "utf8");
const PANELS = ["compare", "risk", "dates"];
const TICKERS = ["SPY", "QQQ", "AAA", "BBB", "ETF1"];
// the panels of a scenario: the three fake ones, and with o.radar a fourth, "radar", at the end or at o.radarAt
function panelsFor(o) {
  var ids = PANELS.slice();
  if (o.radar) { ids.splice(typeof o.radarAt === "number" ? o.radarAt : ids.length, 0, "radar"); }
  return ids;
}
// a radar block as the build writes it, with the given condition names and range mark
function radarBlock(conds, outside) {
  return { move: { ret: 0.031, z: 2.4, outside: outside }, prev: null, rise: null, extreme: null, earnings: null,
           ex_dividend: null, short_top_tenth: false, conditions: conds };
}

function El(tag) {
  this.tagName = tag; this.children = []; this.parentNode = null; this.className = "";
  this._text = ""; this.attrs = {}; this.listeners = {}; this.value = ""; this.checked = false;
  this.hidden = false; this.type = ""; this.disabled = false; this.id = "";
}
El.prototype.appendChild = function (c) { c.parentNode = this; this.children.push(c); return c; };
El.prototype.removeChild = function (c) {
  var i = this.children.indexOf(c);
  if (i < 0) { throw new Error("not a child"); }
  this.children.splice(i, 1); c.parentNode = null; return c;
};
Object.defineProperty(El.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(El.prototype, "textContent", {
  get: function () { return this._text + this.children.map(function (c) { return c.textContent; }).join(""); },
  set: function (v) { this._text = String(v); this.children = []; }
});
El.prototype.addEventListener = function (t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); };
El.prototype.fire = function (t, ev) { (this.listeners[t] || []).forEach(function (fn) { fn(ev || {}); }); };
El.prototype.focus = function () { globalThis.__active = this; };
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
El.prototype.getAttribute = function (k) { return k in this.attrs ? this.attrs[k] : null; };
El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
El.prototype.querySelector = function (sel) {
  var cls = sel.slice(1), found = null;
  (function walk(n) { n.children.forEach(function (c) {
    if (!found && c.className.split(" ").indexOf(cls) >= 0) { found = c; }
    walk(c);
  }); })(this);
  return found;
};
function names(node) { return node.children.map(function (c) { return c.tagName; }); }
function eq(a, b, what) {
  if (JSON.stringify(a) !== JSON.stringify(b)) { throw new Error(what + ": got " + JSON.stringify(a) + " wanted " + JSON.stringify(b)); }
}
function settle() {
  var p = Promise.resolve();
  for (var i = 0; i < 12; i++) { p = p.then(function () { return new Promise(function (r) { setImmediate(r); }); }); }
  return p;
}

function makeEnv(o) {
  var tickerList = TICKERS.concat(o.extra || []);
  var ids = {};
  ["mode-banner", "status", "warnings", "message", "ticker-input", "ticker-list", "add-ticker",
   "chosen", "panel-toggles", "focus-card", "range-buttons", "chart-switches", "focus-body",
   "theme-switch", "settings-button", "settings", "ticker-head", "head-symbol", "head-name", "head-kind",
   "head-change", "head-price", "head-asof", "head-note", "key-figures", "panel-tabs", "radar-bell", "radar-count"
  ].forEach(function (id) { ids[id] = new El("div"); });
  ids["radar-bell"].hidden = true; ids["radar-count"].hidden = true;    // the template writes both hidden
  var scrolls = [];
  var sections = panelsFor(o).map(function (p) {
    var s = new El("section"); s.attrs["data-panel"] = p;
    var b = new El("div"); b.className = "panel-body"; s.appendChild(b);
    if (o.scroll) { s.scrollIntoView = function (arg) { scrolls.push([p, arg]); }; }   // only the scenarios that look for it
    return s;
  });
  var body = new El("body"); body.attrs["data-mode"] = o.mode || "public";   // the page's body carries its mode
  // with o.tabBoxes ({ tabId: [left, width] }) the tab buttons can be measured, and with o.strip ({ client, scroll, left })
  // so can the tab row; o.tabParent gives each tab a different offset parent than the row, the row's own offsetLeft being 20
  if (o.strip) {
    ids["panel-tabs"].clientWidth = o.strip.client; ids["panel-tabs"].scrollWidth = o.strip.scroll;
    ids["panel-tabs"].scrollLeft = o.strip.left;
  }
  if (o.tabParent || o.rowParent) { ids["panel-tabs"].offsetLeft = 20; }
  // o.rowParent: the row is the tabs' offset parent (as the stylesheet makes it), so offsetLeft counts from the row itself
  var doc = { listeners: {}, documentElement: new El("html"), body: body,
              createElement: function (t) {
                var el = new El(t);
                if (o.tabBoxes && t === "button") {
                  Object.defineProperty(el, "offsetLeft", { get: function () { var b = o.tabBoxes[el.id]; return b ? b[0] + (o.tabParent ? 20 : 0) : undefined; } });
                  Object.defineProperty(el, "offsetWidth", { get: function () { var b = o.tabBoxes[el.id]; return b ? b[1] : undefined; } });
                  if (o.tabParent) { el.offsetParent = {}; }
                  if (o.rowParent) { el.offsetParent = ids["panel-tabs"]; }
                }
                return el;
              },
              getElementById: function (id) { return ids[id] || null; },
              querySelectorAll: function () { return sections; },
              addEventListener: function (t, fn) { (doc.listeners[t] = doc.listeners[t] || []).push(fn); } };
  // with o.tabsTop and o.barHeight the tab row and the top bar can be measured (boxes in the viewport)
  var windowScrolls = [];
  if (o.tabsTop !== undefined) {
    ids["panel-tabs"].getBoundingClientRect = function () { return { top: o.tabsTop, bottom: o.tabsTop + 40, height: 40 }; };
  }
  if (o.barHeight !== undefined) {
    var topbar = new El("header"); topbar.className = "topbar";
    topbar.getBoundingClientRect = function () { return { top: 0, bottom: o.barHeight, height: o.barHeight }; };
    doc.querySelector = function (sel) { return sel === ".topbar" ? topbar : null; };
  }
  var index = { schema: 1, built_at: "2026-12-05T17:00:00Z", as_of: "2026-12-04", mode: o.mode || "public",
                model_version: "har-1", warnings: ["one warning"],
                panels: panelsFor(o).map(function (p) { return { id: p, title: p.toUpperCase() }; }),
                tickers: tickerList.map(function (t) { return { ticker: t, name: t + " name", kind: t === "ETF1" ? "etf" : "stock", as_of: "2026-12-04", ok: true }; }) };
  if (o.indexMode) { index.mode = o.indexMode; }
  var files = { "data/index.json": index, "data/scorecard.json": o.noScorecard ? null : { marker: "sc" },
                "data/calendar.json": { marker: "cal" }, "data/radar.json": o.noRadarFile ? null : { marker: "rd" } };
  tickerList.forEach(function (t) {
    var file = { ticker: t, name: t + " name", ok: true, kind: t === "ETF1" ? "etf" : "stock", as_of: "2026-12-04",
                 returns: [0.01, -0.02, 0.005], return_dates: ["2026-12-02", "2026-12-03", "2026-12-04"], panels: {} };
    if (t === "AAA") { file.chart = { brackets: [{ date: "2026-11-04" }] }; }
    if (t === "BBB") { file.returns = [0.01, 0.02, -0.0123]; }
    if (t === "SPY") {
      file.panels = { compare: { ret_1m: 0.0312, ret_3m: -0.05, ret_12m: 0.2, vol_1y: 0.1834, beta: 1.2345,
                                 max_drawdown: -0.1267, yield: 0.0123 } };
    }
    if (o.mode === "local") { file.price = 123.456; }
    if (o.staleAs && o.staleAs[t]) { file.as_of = o.staleAs[t]; }          // a ticker whose prices were not refreshed
    // with o.radar: SPY has two conditions and a move outside its 95% range (3 lines), QQQ one condition (1), AAA none
    if (o.radar && t === "SPY") { file.panels.radar = radarBlock(["cond_a", "cond_b"], 95); }
    if (o.radar && t === "QQQ") { file.panels.radar = radarBlock(["cond_c"], 68); }
    if (o.radar && t === "AAA") { file.panels.radar = radarBlock([], 0); }
    file.mode = o.mode || "public";
    if (o.replaceSPY && t === "SPY") { Object.assign(file, o.replaceSPY); }
    files["data/tickers/" + t + ".json"] = file;
  });
  (o.missing || []).forEach(function (t) { delete files["data/tickers/" + t + ".json"]; });
  if (o.noIndex) { delete files["data/index.json"]; }
  var fetched = [];
  var release = null, gate = new Promise(function (r) { release = r; });   // o.hold keeps the ticker files back until release()
  var storage = o.storage || { data: o.saved === undefined ? null : o.saved, writes: [],
    getItem: function (k) { return this.data; }, setItem: function (k, v) { this.writes.push([k, v]); this.data = v; } };
  function fetchFn(url) {
    fetched.push(url);
    var f = files[url];
    if (f === undefined || f === null) { return Promise.resolve({ ok: false, json: function () { return Promise.reject(new Error("no")); } }); }
    var answer = Promise.resolve({ ok: true, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(f))); } });
    return o.hold && url.indexOf("data/tickers/") === 0 ? gate.then(function () { return answer; }) : answer;
  }
  return { ids: ids, sections: sections, doc: doc, storage: storage, fetch: fetchFn, fetched: fetched, queries: [], release: release, scrolls: scrolls, windowScrolls: windowScrolls };
}

async function scenario(name, o) {
  var env = makeEnv(o);
  globalThis.window = globalThis;
  globalThis.document = env.doc;
  globalThis.localStorage = env.storage;
  globalThis.fetch = env.fetch;
  // a navigator with a service worker only in the scenarios that pass one
  Object.defineProperty(globalThis, "navigator", { value: o.sw ? { serviceWorker: o.sw } : {}, configurable: true, writable: true });
  // a page address only in the scenarios that pass a host name (a made-up object: no real page here)
  if (o.hostname !== undefined) { globalThis.location = { hostname: o.hostname }; } else { delete globalThis.location; }
  globalThis.__active = null;
  // the window's scrollTo and page offset only in the scenarios that pass them (a made-up window: no real page here)
  if (o.scrollTo) { globalThis.scrollTo = function () { env.windowScrolls.push(Array.prototype.slice.call(arguments)); }; }
  else { delete globalThis.scrollTo; }
  if (o.pageOffset !== undefined) { globalThis.pageYOffset = o.pageOffset; } else { delete globalThis.pageYOffset; }
  delete globalThis.SD;
  delete globalThis.matchMedia;
  if (o.prefersDark !== undefined || o.mediaThrows) {
    globalThis.matchMedia = function (q) {
      env.queries.push(q);
      if (o.mediaThrows) { throw new Error("no media"); }
      return { matches: o.prefersDark, media: q };
    };
  }
  // the page loads layout.js before app.js, and app.js sets the theme while it loads
  if (o.noLayout) {
    delete globalThis.Layout;
  } else {
    vm.runInThisContext(layoutSource, { filename: "layout.js" });
    if (o.layoutThrows) { window.Layout[o.layoutThrows] = function () { throw new Error("layout broke"); }; }
  }
  vm.runInThisContext(appSource, { filename: "app.js" });
  env.themeAtLoad = env.doc.documentElement.getAttribute("data-theme");
  if (o.realChart) {
    // the real chart script with a tiny stand-in for the page's helpers
    window.SD = {
      clear: function (n) { n.children = []; n._text = ""; return n; },
      el: function (tag, text, cls) { var x = new El(tag); if (text !== undefined && text !== null) { x.textContent = String(text); } if (cls) { x.className = cls; } return x; },
      chartBox: function (b) { return b.appendChild(new El("div")); },
      chart: function () { return null; }
    };
    vm.runInThisContext(chartSource, { filename: "focus_chart.js" });
  } else if (o.noFocusChart) {
    delete window.FocusChart;
  } else {
    window.FocusChart = { draws: [], ns: [],
      rangeEnabled: function (n, r) { this.ns.push(n); return r !== "5Y"; },
      effectiveRange: function (n, r) { this.ns.push(n); return r === "5Y" ? "3Y" : r; },
      draw: function (box, view) { if (o.chartThrows) { throw new Error("x"); } this.draws.push(view); } };
  }
  var calls = {}, itemsSeen = {};
  panelsFor(o).forEach(function (id) {
    registerPanel(id, function (el, items, index, view) {
      itemsSeen[id] = items;
      (calls[id] = calls[id] || []).push({ tickers: items.map(function (i) { return i.ticker; }), index: index, view: view, argc: arguments.length });
      if (o.throwIn === id) { throw new Error("panel broke"); }
    });
  });
  (env.doc.listeners["DOMContentLoaded"] || []).forEach(function (fn) { fn({}); });
  if (o.afterBoot) { o.afterBoot(env); }   // the page has booted and its index fetch has not settled
  await settle();
  env.calls = calls;
  env.items = itemsSeen;
  return env;
}
function chosen(env) { return env.ids["chosen"].children.map(function (c) { return c.children[0].textContent; }); }
function symBtns(env) { return env.ids["chosen"].children.map(function (li) { return li.children[0]; }); }
function rmBtn(env, i) {
  return findNode(env.ids["chosen"].children[i], function (n) { return (n.getAttribute("aria-label") || "").indexOf("Remove ") === 0; });
}
function pressed(nodes) { return nodes.map(function (n) { return n.getAttribute("aria-pressed"); }); }
function themeBtn(env, id) { return findNode(env.ids["theme-switch"], function (n) { return n.id === "theme-" + id; }); }
function type(env, text) { env.ids["ticker-input"].value = text; env.ids["add-ticker"].fire("click", {}); }
function findNode(root, test) {
  var found = null;
  (function walk(n) { n.children.forEach(function (c) { if (!found && test(c)) { found = c; } walk(c); }); })(root);
  return found;
}
function sw(env, id) { return findNode(env.ids["chart-switches"], function (n) { return n.getAttribute("data-switch") === id; }); }
function rangeBtn(env, id) { return findNode(env.ids["range-buttons"], function (n) { return n.id === "range-" + id; }); }
var ALL_MARKERS = ["EARNINGS", "EX_DIVIDEND", "SPLIT", "FOMC", "CPI", "NFP"];
function tabBtns(env) { return env.ids["panel-tabs"].children; }
function tabIds(env) { return tabBtns(env).map(function (b) { return b.id; }); }
function tabMarks(env) { return tabBtns(env).map(function (b) { return b.getAttribute("aria-selected"); }); }
function shownSections(env) { return env.sections.map(function (s) { return !s.hidden; }); }
function sectionRoles(env) { return env.sections.map(function (s) { return s.getAttribute("role"); }); }
function toggleBox(env, i) { return env.ids["panel-toggles"].children[i].children.filter(function (c) { return c.type === "checkbox"; })[0]; }
async function tick(box, on) { box.checked = on; box.fire("change", {}); await settle(); }
function drawnPanels(env) { return Object.keys(env.calls).sort(); }

(async function () {
  // 1. no saved state: SPY and QQQ, the active panel (the first) once with two items, the others not drawn
  var e = await scenario("default", {});
  eq(Object.keys(e.calls), ["compare"], "only the active panel called");
  eq(e.calls.compare.length, 1, "compare called once"); eq(e.calls.compare[0].tickers, ["SPY", "QQQ"], "compare items");
  eq(e.calls.compare[0].index.scorecard, { marker: "sc" }, "scorecard attached");
  eq(e.calls.compare[0].index.calendar, { marker: "cal" }, "calendar attached");
  eq(e.fetched.filter(function (u) { return u.indexOf("data/tickers/") === 0; }).sort(), ["data/tickers/QQQ.json", "data/tickers/SPY.json"], "ticker fetches");
  e.fetched.forEach(function (u) { if (u.charAt(0) === "/" || u.indexOf("http") === 0) { throw new Error("bad url " + u); } });
  eq(e.ids["panel-toggles"].children.length, 3, "one toggle per panel");
  eq(e.ids["ticker-list"].children.length, 5, "datalist options");
  eq(e.sections.map(function (s) { return s.hidden; }), [false, true, true], "only the active panel shown");
  eq(chosen(e), ["SPY", "QQQ"], "chosen");
  if (e.ids["status"].textContent.indexOf("2026-12-04") < 0 || e.ids["status"].textContent.indexOf("public") < 0) { throw new Error("status line: " + e.ids["status"].textContent); }
  eq(e.ids["warnings"].children.length, 1, "warnings listed");
  eq(JSON.parse(e.storage.data), { tickers: ["SPY", "QQQ"], panels: PANELS, focus: "SPY", range: "1Y", compare: false,
     markers: ALL_MARKERS, brackets: true, tab: "compare", known: PANELS }, "state saved");
  eq(Object.keys(JSON.parse(e.storage.data)), ["tickers", "panels", "focus", "range", "compare", "markers", "brackets", "tab", "known"], "key order");
  console.log("OK default");

  // 2. saved state with an unknown ticker and an unknown panel
  e = await scenario("unknown", { saved: JSON.stringify({ tickers: ["SPY", "NOPE", "AAA"], panels: ["compare", "nopanel"] }) });
  eq(Object.keys(e.calls), ["compare"], "only compare drawn");
  eq(e.calls.compare[0].tickers, ["SPY", "AAA"], "unknown ticker dropped");
  eq(e.sections.map(function (s) { return s.hidden; }), [false, true, true], "unchecked sections hidden");
  eq(JSON.parse(e.storage.data), { tickers: ["SPY", "AAA"], panels: ["compare"], focus: "SPY", range: "1Y", compare: false,
     markers: ALL_MARKERS, brackets: true, tab: "compare", known: PANELS }, "state rewritten");
  console.log("OK unknown");

  // 3. junk in storage
  e = await scenario("junk", { saved: "not json {" });
  eq(e.calls.compare[0].tickers, ["SPY", "QQQ"], "junk falls back to defaults");
  e = await scenario("junk2", { saved: JSON.stringify({ tickers: "SPY", panels: 5 }) });
  eq(e.calls.compare[0].tickers, ["SPY", "QQQ"], "wrong types fall back to defaults");
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates"], "all panels on"); eq(Object.keys(e.calls), ["compare"], "the active one drawn");
  console.log("OK junk");

  // 4. storage that throws on read and on write
  var bad = { getItem: function () { throw new Error("denied"); }, setItem: function () { throw new Error("denied"); } };
  e = await scenario("throwing", { storage: bad });
  eq(e.calls.compare[0].tickers, ["SPY", "QQQ"], "boot went on");
  type(e, "AAA"); await settle();
  eq(e.calls.compare[e.calls.compare.length - 1].tickers, ["SPY", "QQQ", "AAA"], "adding still works");
  console.log("OK throwing storage");

  // 5. a panel that throws shows its failure line when it is the active one; the other tabs still work
  e = await scenario("throws", { throwIn: "risk", saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, tab: "risk" }) });
  eq(e.calls.risk.length, 1, "risk called"); eq(drawnPanels(e), ["risk"], "only the active panel called");
  var body = e.sections[1].querySelector("panel-body");
  if (e.sections[1].textContent.indexOf("This panel could not be drawn.") < 0) { throw new Error("no failure text: " + e.sections[1].textContent); }
  if (e.sections[0].textContent.indexOf("could not be drawn") >= 0) { throw new Error("healthy panel shows failure"); }
  eq(shownSections(e), [false, true, false], "the failing panel's section is the one shown");
  tabBtns(e)[2].fire("click", {}); await settle();
  eq(e.calls.dates.length, 1, "another tab draws its panel"); eq(shownSections(e), [false, false, true], "and shows it");
  if (e.sections[2].textContent.indexOf("could not be drawn") >= 0) { throw new Error("healthy panel shows failure"); }
  tabBtns(e)[0].fire("click", {}); await settle();
  eq(e.calls.compare.length, 1, "the first tab draws too"); eq(tabMarks(e), ["true", "false", "false"], "marks follow");
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(e.calls.risk.length, 2, "coming back draws the failing panel again"); eq(shownSections(e), [false, true, false], "shown again");
  if (e.sections[1].textContent.indexOf("This panel could not be drawn.") < 0) { throw new Error("failure line lost"); }
  console.log("OK throwing panel");

  // 6. ninth ticker refused; the eighth is accepted; a saved list of ten is cut to its first eight
  var EIGHT = ["SPY", "QQQ", "AAA", "BBB", "ETF1", "CCC", "DDD", "EEE"];
  e = await scenario("eight", { extra: ["CCC", "DDD", "EEE", "FFF", "GGG"], saved: JSON.stringify({ tickers: EIGHT.slice(0, 7), panels: PANELS }) });
  type(e, "EEE"); await settle();
  eq(chosen(e), EIGHT, "the eighth is accepted");
  eq(e.ids["message"].textContent, "", "no message for the eighth");
  e = await scenario("five", { extra: ["CCC", "DDD", "EEE", "FFF", "GGG"], saved: JSON.stringify({ tickers: EIGHT, panels: PANELS }) });
  var before = e.fetched.length, draws = e.calls.compare.length;
  type(e, "FFF"); await settle();
  eq(chosen(e), EIGHT, "still eight");
  eq(e.fetched.length, before, "no fetch for the refused ticker");
  eq(e.calls.compare.length, draws, "no redraw");
  eq(e.ids["message"].textContent, "You can compare at most eight tickers.", "the refusal text");
  e = await scenario("ten saved", { extra: ["CCC", "DDD", "EEE", "FFF", "GGG"], saved: JSON.stringify({ tickers: EIGHT.concat(["FFF", "GGG"]), panels: PANELS }) });
  eq(chosen(e), EIGHT, "a saved list of ten is cut to its first eight");
  eq(e.calls.compare[0].tickers, EIGHT, "and drawn as eight");
  eq(JSON.parse(e.storage.data).tickers, EIGHT, "and saved as eight");
  console.log("OK five");

  // 7. picker rules: public mode needs a known ticker; remove works; duplicates ignored; upper-cased
  e = await scenario("picker", {});
  type(e, "zzz"); await settle();
  eq(chosen(e), ["SPY", "QQQ"], "unknown ticker refused in public mode");
  type(e, "aaa"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "AAA"], "typed ticker upper-cased and added");
  type(e, "AAA"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "AAA"], "no duplicate");
  var removeBtn = rmBtn(e, 0);
  removeBtn.fire("click", {}); await settle();
  eq(chosen(e), ["QQQ", "AAA"], "removed");
  eq(e.calls.compare[e.calls.compare.length - 1].tickers, ["QQQ", "AAA"], "redrawn after remove");
  var box = e.ids["panel-toggles"].children[0].children.filter(function (c) { return c.type === "checkbox"; })[0];
  box.checked = false; box.fire("change", {}); await settle();
  eq(e.sections[0].hidden, true, "unchecked panel hidden");
  eq(JSON.parse(e.storage.data).panels, ["risk", "dates"], "panel choice saved");
  e.ids["ticker-input"].value = "SPY"; e.ids["ticker-input"].fire("keydown", { key: "Enter", preventDefault: function () {} }); await settle();
  eq(chosen(e), ["QQQ", "AAA", "SPY"], "enter adds");
  console.log("OK picker");

  // 7b. a dot is a dash: "BRK.B" finds the site's "BRK-B"; spaces are trimmed; the case is folded
  e = await scenario("dot", { extra: ["ZZ-B"] });
  type(e, " zz.b "); await settle();
  eq(chosen(e), ["SPY", "QQQ", "ZZ-B"], "a dotted spelling finds the dashed ticker");
  eq(e.fetched[e.fetched.length - 1], "data/tickers/ZZ-B.json", "and fetches the dashed file");
  eq(e.ids["message"].textContent, "", "with no complaint");
  type(e, "zz-b"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "ZZ-B"], "the dashed spelling is the same ticker");
  type(e, "zz.c"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "ZZ-B"], "an unknown dotted ticker is refused");
  eq(e.ids["message"].textContent, "ZZ-C is not in this site's list.", "by its dashed name");
  e = await scenario("dot saved", { extra: ["ZZ-B"], saved: JSON.stringify({ tickers: ["zz.b", "SPY"], panels: PANELS }) });
  eq(e.calls.compare[0].tickers, ["ZZ-B", "SPY"], "a saved dotted spelling is normalised too");
  console.log("OK dot");

  // 8. a failed ticker file gives a failed item, not a blank page
  e = await scenario("missing", { missing: ["AAA"], saved: JSON.stringify({ tickers: ["SPY", "AAA"], panels: PANELS }) });
  var item = e.calls.compare[0];
  eq(item.tickers, ["SPY", "AAA"], "failed ticker still an item");
  eq(e.items.compare[1], { ticker: "AAA", name: "AAA", ok: false, panels: {} }, "failed item shape");
  console.log("OK missing");

  // 9. local mode: banner, any well-formed ticker
  e = await scenario("local", { mode: "local" });
  eq(e.ids["mode-banner"].textContent, "Local mode: price levels are shown on this machine only.", "banner");
  type(e, "brk.b"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "BRK-B"], "local accepts a well-formed ticker, dot as dash");
  eq(e.fetched[e.fetched.length - 1], "data/tickers/BRK-B.json", "local fetch path");
  type(e, "bad ticker!"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "BRK-B"], "local rejects a malformed ticker");
  type(e, "ABCDEFGHIJK"); await settle();
  eq(chosen(e), ["SPY", "QQQ", "BRK-B"], "local rejects 11 characters");
  e = await scenario("public banner", {});
  eq(e.ids["mode-banner"].textContent, "", "no banner in public mode");
  console.log("OK local");

  // 10. a missing scorecard file gives null, the page still draws
  e = await scenario("noscorecard", { noScorecard: true });
  eq(e.calls.compare[0].index.scorecard, null, "scorecard null");

  // 11. the chart card: one draw of SPY, nothing else, 1Y pressed, 5Y disabled
  e = await scenario("chart default", {});
  eq(FocusChart.draws.length, 1, "one draw"); eq(FocusChart.draws[0].item.ticker, "SPY", "focus"); eq(FocusChart.draws[0].others, [], "no others");
  eq(FocusChart.draws[0].range, "1Y", "range"); eq(FocusChart.draws[0].siteAsOf, "2026-12-04", "site as of"); eq(FocusChart.draws[0].local, false, "local");
  eq(FocusChart.draws[0].calendar, { marker: "cal" }, "the calendar the page already loaded");
  eq(FocusChart.draws[0].markers, ALL_MARKERS, "markers"); eq(FocusChart.draws[0].brackets, true, "brackets");
  eq(FocusChart.ns.length > 0, true, "the range functions were asked");
  FocusChart.ns.forEach(function (n) { eq(n, 3, "the focus item's number of returns"); });
  eq(rangeBtn(e, "5Y").disabled, true, "5Y disabled"); eq(rangeBtn(e, "1Y").getAttribute("aria-pressed"), "true", "1Y pressed");
  eq(rangeBtn(e, "1Y").disabled, false, "1Y enabled"); eq(rangeBtn(e, "3M").getAttribute("aria-pressed"), "false", "3M not pressed");
  eq(e.ids["range-buttons"].children.length, 6, "six ranges");
  eq(symBtns(e).map(function (c) { return c.textContent; }), ["SPY", "QQQ"], "one chip per ticker");
  eq(pressed(symBtns(e)), ["true", "false"], "focus pressed");
  eq(sw(e, "compare").id, "sw-compare", "switch id"); eq(sw(e, "brackets").id, "sw-brackets", "switch id");
  eq(sw(e, "EARNINGS").id, "sw-EARNINGS", "switch id");
  console.log("OK chart default");
  e = await scenario("chart local", { mode: "local" });
  eq(FocusChart.draws[0].local, true, "local mode");
  console.log("OK chart local");

  // saved choices come back; junk falls back field by field
  e = await scenario("chart saved", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, focus: "QQQ",
    range: "3Y", compare: true, markers: ["FOMC"], brackets: false }) });
  eq(FocusChart.draws[0].item.ticker, "QQQ", "saved focus"); eq(FocusChart.draws[0].others.map(function (i) { return i.ticker; }), ["SPY"], "saved compare");
  eq(FocusChart.draws[0].markers, ["FOMC"], "saved markers"); eq(FocusChart.draws[0].brackets, false, "saved brackets");
  eq(FocusChart.draws[0].range, "3Y", "saved range");
  e = await scenario("chart junk", { saved: JSON.stringify({ tickers: ["SPY"], panels: PANELS, focus: "NOPE",
    range: "9Y", compare: "yes", markers: ["EARNINGS", "BAD"], brackets: 1 }) });
  eq(JSON.parse(e.storage.data), { tickers: ["SPY"], panels: PANELS, focus: "SPY", range: "1Y", compare: false,
     markers: ["EARNINGS"], brackets: true, tab: "compare", known: PANELS }, "junk falls back field by field");
  e = await scenario("chart v1", { saved: JSON.stringify({ tickers: ["AAA", "BBB"], panels: ["risk"] }) });
  eq(JSON.parse(e.storage.data), { tickers: ["AAA", "BBB"], panels: ["risk"], focus: "AAA", range: "1Y", compare: false,
     markers: ALL_MARKERS, brackets: true, tab: "risk", known: PANELS }, "a version 1 value keeps its tickers and panels");
  e = await scenario("chart none", { saved: JSON.stringify({ tickers: [], panels: PANELS, focus: "SPY" }) });
  eq(JSON.parse(e.storage.data).focus, null, "no tickers, no focus"); eq(FocusChart.draws.length, 0, "nothing to draw");
  eq(e.ids["focus-body"].textContent, "", "an empty chart area");
  // a saved range the focus cannot show: the chart and the pressed button fall back, the saved value does not
  e = await scenario("chart fallback", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, range: "5Y" }) });
  eq(FocusChart.draws[0].range, "5Y", "the chart is given the saved range");
  eq(rangeBtn(e, "3Y").getAttribute("aria-pressed"), "true", "the fallback is the pressed button");
  eq(rangeBtn(e, "5Y").getAttribute("aria-pressed"), "false", "the disabled one is not pressed");
  eq(JSON.parse(e.storage.data).range, "5Y", "the saved range is kept");
  sw(e, "compare").checked = true; sw(e, "compare").fire("change", {}); await settle();
  eq(JSON.parse(e.storage.data).range, "5Y", "and kept after a later save");
  eq(FocusChart.draws[FocusChart.draws.length - 1].range, "5Y", "and still what the chart is given");
  console.log("OK chart saved");

  // controls redraw the chart only and are remembered
  e = await scenario("chart controls", {});
  var panelDraws = e.calls.compare.length, fetchCount = e.fetched.length;
  symBtns(e)[1].fire("click", {}); await settle();
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "QQQ", "chip"); eq(JSON.parse(e.storage.data).focus, "QQQ", "focus saved");
  eq(pressed(symBtns(e)), ["false", "true"], "chip pressed");
  eq(globalThis.__active === symBtns(e)[1], true, "the keyboard stays on the clicked chip");
  eq(e.calls.compare.length, panelDraws + 1, "the change of focus drew the active panel once");
  rangeBtn(e, "6M").fire("click", {}); await settle(); eq(JSON.parse(e.storage.data).range, "6M", "range saved");
  eq(rangeBtn(e, "6M").getAttribute("aria-pressed"), "true", "6M pressed"); eq(rangeBtn(e, "1Y").getAttribute("aria-pressed"), "false", "1Y released");
  eq(FocusChart.draws[FocusChart.draws.length - 1].range, "6M", "range drawn");
  var drawsBefore = FocusChart.draws.length;
  rangeBtn(e, "5Y").fire("click", {}); await settle(); eq(JSON.parse(e.storage.data).range, "6M", "disabled: no change");
  eq(FocusChart.draws.length, drawsBefore, "disabled: no redraw");
  sw(e, "compare").checked = true; sw(e, "compare").fire("change", {}); await settle();
  eq(FocusChart.draws[FocusChart.draws.length - 1].others.map(function (i) { return i.ticker; }), ["SPY"], "compare");
  eq(JSON.parse(e.storage.data).compare, true, "compare saved");
  sw(e, "EARNINGS").checked = false; sw(e, "EARNINGS").fire("change", {}); await settle();
  eq(JSON.parse(e.storage.data).markers, ["EX_DIVIDEND", "SPLIT", "FOMC", "CPI", "NFP"], "markers saved");
  eq(FocusChart.draws[FocusChart.draws.length - 1].markers, ["EX_DIVIDEND", "SPLIT", "FOMC", "CPI", "NFP"], "markers drawn");
  sw(e, "EARNINGS").checked = true; sw(e, "EARNINGS").fire("change", {}); await settle();
  eq(JSON.parse(e.storage.data).markers, ALL_MARKERS, "markers keep their order");
  eq(e.calls.compare.length, panelDraws + 1, "the active panel was not redrawn exactly once");
  eq(drawnPanels(e), ["compare"], "no other panel was drawn");
  eq(e.fetched.length, fetchCount, "no ticker file was fetched again");
  console.log("OK chart controls");

  // a fund has no earnings switch; the brackets switch is greyed with its note until there are brackets
  e = await scenario("chart switches", { saved: JSON.stringify({ tickers: ["ETF1", "AAA"], panels: PANELS }) });
  eq(sw(e, "EARNINGS") === null, true, "a fund has no earnings switch"); eq(sw(e, "brackets").disabled, true, "no brackets, no switch");
  if (e.ids["chart-switches"].textContent.indexOf("Past forecasts appear once logged monthly ranges reach their outcome dates.") < 0) { throw new Error("no note"); }
  eq(sw(e, "compare").disabled, false, "two tickers, compare on");
  symBtns(e)[1].fire("click", {}); await settle();
  eq(sw(e, "EARNINGS") !== null, true, "earnings switch for a stock"); eq(sw(e, "brackets").disabled, false, "brackets switch on");
  if (e.ids["chart-switches"].textContent.indexOf("Past forecasts appear") >= 0) { throw new Error("note still shown"); }
  console.log("OK chart switches");

  // removing the focus moves it; one ticker disables Compare; adding when none is focused focuses it
  e = await scenario("chart remove", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, focus: "QQQ" }) });
  rmBtn(e, 1).fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data).focus, "SPY", "focus moved"); eq(sw(e, "compare").disabled, true, "compare off with one ticker");
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "SPY", "drawn");
  eq(e.ids["head-symbol"].textContent, "SPY", "the header follows the moved focus");
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data).focus, null, "no tickers, no focus"); eq(e.ids["focus-body"].textContent, "", "empty chart area");
  eq([e.ids["ticker-head"].hidden, e.ids["key-figures"].hidden], [true, true], "no ticker, no header and no figures");
  type(e, "BBB"); await settle();
  eq(JSON.parse(e.storage.data).focus, "BBB", "adding focuses it");
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "BBB", "and draws it");
  type(e, "AAA"); await settle();
  eq(JSON.parse(e.storage.data).focus, "BBB", "a second ticker leaves the focus");
  console.log("OK chart remove");

  // a chart that throws, or no chart script at all: the failure text, and the panels still drawn
  e = await scenario("chart throws", { chartThrows: true });
  if (e.ids["focus-body"].textContent.indexOf("The chart could not be drawn.") < 0) { throw new Error("no failure text"); }
  eq(e.ids["focus-body"].children[0].tagName, "p", "the failure is a paragraph");
  eq(e.calls.compare.length, 1, "panels drawn once");
  e = await scenario("chart missing", { noFocusChart: true });
  if (e.ids["focus-body"].textContent.indexOf("The chart could not be drawn.") < 0) { throw new Error("no failure text"); }
  eq(e.calls.compare.length, 1, "panels drawn without the chart script");
  eq(symBtns(e).length, 2, "the chips are still there");
  console.log("OK chart failure");

  // a focused ticker whose file did not load: the controls render, the chart gets that item, the panels are drawn
  e = await scenario("chart not ok", { missing: ["AAA"], saved: JSON.stringify({ tickers: ["AAA", "SPY"], panels: PANELS }) });
  eq(FocusChart.draws.length, 1, "one draw"); eq(FocusChart.draws[0].item.ticker, "AAA", "the failed item");
  eq(FocusChart.draws[0].item.ok, false, "not ok");
  eq(FocusChart.ns.length > 0, true, "asked");
  FocusChart.ns.forEach(function (n) { eq(n, 0, "no returns, zero passed"); });
  eq(e.ids["range-buttons"].children.length, 6, "the range buttons render"); eq(sw(e, "brackets").disabled, true, "no brackets");
  eq(e.calls.compare.length, 1, "panels drawn"); eq(drawnPanels(e), ["compare"], "only the active panel drawn");
  e = await scenario("chart not ok compare", { missing: ["QQQ"], saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, compare: true }) });
  eq(FocusChart.draws[0].others, [], "a failed ticker is not a compare line");
  console.log("OK chart not ok");

  // a stale chip: QQQ is removed and the refresh that follows has not settled, so a hold on its old chip is stale;
  // a click on it changes nothing (the saved focus stays a chosen ticker, and nothing is drawn for QQQ)
  e = await scenario("chart stale tab", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, focus: "SPY" }) });
  var staleTab = symBtns(e)[1];
  eq(staleTab.textContent, "QQQ", "the chip to go stale");
  var drawsStale = FocusChart.draws.length;
  rmBtn(e, 1).fire("click", {});
  staleTab.fire("click", {});
  await settle();
  eq(JSON.parse(e.storage.data).tickers, ["SPY"], "QQQ was removed");
  eq(JSON.parse(e.storage.data).focus, "SPY", "the saved focus is still a chosen ticker");
  eq(FocusChart.draws.length > drawsStale, true, "the refresh redrew the chart");
  FocusChart.draws.slice(drawsStale).forEach(function (d) { eq(d.item.ticker, "SPY", "nothing was drawn for the removed ticker"); });
  console.log("OK chart stale tab");

  // 12. storage that throws: every saved key fails the same way
  e = await scenario("chart throwing storage", { storage: bad });
  eq(FocusChart.draws.length, 1, "chart drew");
  rangeBtn(e, "6M").fire("click", {}); await settle();
  eq(FocusChart.draws[FocusChart.draws.length - 1].range, "6M", "the choice works without storage");
  console.log("OK chart throwing storage");

  // the ticker header and the key figures, public mode
  e = await scenario("layout default", {});
  eq(e.ids["head-symbol"].textContent, "SPY", "head symbol"); eq(e.ids["head-name"].textContent, "SPY name", "head name");
  eq(e.ids["head-kind"].textContent, "Stock", "head kind");
  eq(e.ids["head-change"].textContent, Layout.signed(0.005, 2), "the signed last return"); eq(e.ids["head-change"].textContent, "+0.50%", "as text");
  eq(e.ids["head-change"].className, "chg pos", "a gain is marked");
  eq(e.ids["head-asof"].textContent.indexOf("as of "), 0, "as of"); eq(e.ids["head-asof"].textContent, "as of 2026-12-04", "the file's date");
  eq(e.ids["head-note"].textContent, Layout.PUBLIC_NOTE, "the public note"); eq(e.ids["head-note"].hidden, false, "note shown");
  eq(e.ids["head-price"].hidden, true, "no price in public mode");
  eq([e.ids["ticker-head"].hidden, e.ids["key-figures"].hidden], [false, false], "both shown");
  var cells = e.ids["key-figures"].children;
  eq(cells.length, 7, "seven figures"); eq(cells.map(function (c) { return c.className; }), ["card kcard", "card kcard", "card kcard", "card kcard", "card kcard", "card kcard", "card kcard"], "figure cards");
  eq(cells.map(function (c) { return c.children[0].textContent; }), Layout.KEY_LABELS, "figure labels");
  eq(cells.map(function (c) { return c.children[0].className; }), ["l", "l", "l", "l", "l", "l", "l"], "label class");
  eq(cells.map(function (c) { return c.children[1].textContent; }), ["+3.1%", "-5.0%", "+20.0%", "18.3%", "1.23", "-12.7%", "1.23%"], "figure texts");
  eq(cells.map(function (c) { return c.children[1].className; }), ["v pos", "v neg", "v pos", "v", "v", "v", "v"], "figure classes");
  eq(e.fetched.filter(function (u) { return u.indexOf("data/tickers/") === 0; }).length, 2, "no extra fetch for the layout");
  console.log("OK layout default");

  // the chips: symbol button with the company name, remove button by its label, the focused chip marked
  e = await scenario("layout chips", { saved: JSON.stringify({ tickers: ["SPY", "BBB"], panels: PANELS }) });
  eq(e.ids["chosen"].children.map(function (c) { return c.className; }), ["chip on", "chip"], "the focused chip is marked");
  eq(symBtns(e).map(function (b) { return [b.className, b.textContent, b.getAttribute("title"), b.type]; }),
     [["sym", "SPY", "SPY name", "button"], ["sym", "BBB", "BBB name", "button"]], "symbol buttons");
  eq([0, 1].map(function (i) { var b = rmBtn(e, i); return [b.className, b.textContent, b.getAttribute("aria-label")]; }),
     [["rm", "x", "Remove SPY"], ["rm", "x", "Remove BBB"]], "remove buttons");
  var drawsC = FocusChart.draws.length, fetchedC = e.fetched.length, panelsC = e.calls.compare.length;
  symBtns(e)[1].fire("click", {}); await settle();
  eq(e.ids["chosen"].children.map(function (c) { return c.className; }), ["chip", "chip on"], "the mark moved");
  eq(pressed(symBtns(e)), ["false", "true"], "pressed follows the focus");
  eq(e.ids["head-symbol"].textContent, "BBB", "the header follows"); eq(e.ids["head-change"].textContent, "-1.23%", "its change");
  eq(e.ids["head-change"].className, "chg neg", "a loss is marked");
  eq(e.ids["key-figures"].children.map(function (c) { return c.children[1].textContent; }), ["n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"], "the figures follow");
  eq(FocusChart.draws.length, drawsC + 1, "one more chart draw"); eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "BBB", "the chart follows");
  eq(e.fetched.length, fetchedC, "no fetch"); eq(e.calls.compare.length, panelsC + 1, "the active panel was not redrawn exactly once");
  eq(globalThis.__active === symBtns(e)[1], true, "the keyboard stays on the clicked chip");
  console.log("OK layout chips");

  // local mode: the last close shows and the public note goes
  e = await scenario("layout local", { mode: "local" });
  eq(e.ids["head-price"].textContent.indexOf("Last close "), 0, "last close"); eq(e.ids["head-price"].textContent, "Last close 123.46", "rounded to cents");
  eq(e.ids["head-price"].hidden, false, "price shown"); eq(e.ids["head-note"].hidden, true, "note hidden"); eq(e.ids["head-note"].textContent, "", "no note text");
  console.log("OK layout local");

  // a focused ticker with no file: no data, seven n/a, the chart's own line, the panels still drawn
  e = await scenario("layout not ok", { realChart: true, missing: ["AAA"], saved: JSON.stringify({ tickers: ["AAA", "SPY"], panels: PANELS }) });
  eq(e.ids["head-symbol"].textContent, "AAA", "head symbol"); eq(e.ids["head-asof"].textContent, "no data", "no data");
  eq(e.ids["head-change"].textContent, "n/a", "no change"); eq(e.ids["head-change"].className, "chg", "no colour");
  eq(e.ids["key-figures"].children.map(function (c) { return c.children[1].textContent; }), ["n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"], "seven n/a");
  eq(e.ids["focus-body"].textContent, "No data for AAA.", "the chart box holds its no-data line");
  eq(e.calls.compare.length, 1, "panels drawn"); eq(drawnPanels(e), ["compare"], "only the active panel drawn");
  console.log("OK layout not ok");

  // no ticker chosen: no header, no figures
  e = await scenario("layout none", { saved: JSON.stringify({ tickers: [], panels: PANELS }) });
  eq([e.ids["ticker-head"].hidden, e.ids["key-figures"].hidden], [true, true], "hidden with no ticker");
  eq(e.calls.compare.length, 1, "panels drawn");
  console.log("OK layout none");

  // the layout script missing, or failing: the chart and the panels are still drawn
  e = await scenario("layout missing", { noLayout: true });
  eq(FocusChart.draws.length, 1, "the chart is drawn"); eq(e.calls.compare.length, 1, "the panel is drawn"); eq(drawnPanels(e), ["compare"], "only the active panel drawn");
  eq([e.ids["ticker-head"].hidden, e.ids["key-figures"].hidden], [true, true], "no header and no figures without the script");
  eq(symBtns(e).length, 2, "the chips are there");
  eq(e.themeAtLoad, "dark", "dark without the script");
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "the switch still works");
  e = await scenario("layout header fails", { layoutThrows: "headerView" });
  eq(e.ids["ticker-head"].hidden, true, "a failing header is hidden"); eq(e.ids["key-figures"].hidden, false, "the figures are drawn");
  eq(FocusChart.draws.length, 1, "the chart is drawn"); eq(e.calls.compare.length, 1, "the panel is drawn");
  e = await scenario("layout figures fail", { layoutThrows: "keyFigures" });
  eq(e.ids["key-figures"].hidden, true, "failing figures are hidden"); eq(e.ids["ticker-head"].hidden, false, "the header is drawn");
  eq(FocusChart.draws.length, 1, "the chart is drawn"); eq(e.calls.compare.length, 1, "the panel is drawn");
  console.log("OK layout missing");

  // a value saved by version 1 (tickers and panels only) starts and draws
  e = await scenario("layout v1", { saved: JSON.stringify({ tickers: ["AAA", "BBB"], panels: ["risk"] }) });
  eq(FocusChart.draws.length, 1, "the chart drew"); eq(e.calls.risk.length, 1, "the panel drew");
  eq(e.ids["head-symbol"].textContent, "AAA", "the header drew"); eq(e.doc.documentElement.getAttribute("data-theme"), "dark", "the default theme");
  console.log("OK layout v1");

  // the panels button shows and hides the panel choices
  e = await scenario("layout settings", {});
  eq(e.ids["settings"].hidden, true, "closed at the start"); eq(e.ids["settings-button"].getAttribute("aria-expanded"), "false", "collapsed");
  e.ids["settings-button"].fire("click", {});
  eq(e.ids["settings"].hidden, false, "opened"); eq(e.ids["settings-button"].getAttribute("aria-expanded"), "true", "expanded");
  e.ids["settings-button"].fire("click", {});
  eq(e.ids["settings"].hidden, true, "closed again"); eq(e.ids["settings-button"].getAttribute("aria-expanded"), "false", "collapsed again");
  console.log("OK layout settings");

  // the theme: set while the script loads, from the saved choice, else the device, else dark
  e = await scenario("theme default", {});
  eq(e.themeAtLoad, "dark", "no saved theme and no matchMedia: dark, before the page is ready");
  eq(e.queries, [], "nothing asked of the device");
  eq(e.ids["theme-switch"].children.map(function (b) { return [b.id, b.textContent, b.tagName]; }),
     [["theme-dark", "Dark", "button"], ["theme-light", "Light", "button"]], "two buttons");
  eq(pressed(e.ids["theme-switch"].children), ["true", "false"], "dark pressed");
  eq("theme" in JSON.parse(e.storage.data), false, "a theme nobody chose is not saved");
  e = await scenario("theme light device", { prefersDark: false });
  eq(e.themeAtLoad, "light", "a light device"); eq(e.queries, ["(prefers-color-scheme: dark)"], "the question asked");
  eq(pressed(e.ids["theme-switch"].children), ["false", "true"], "light pressed");
  e = await scenario("theme dark device", { prefersDark: true });
  eq(e.themeAtLoad, "dark", "a dark device");
  e = await scenario("theme saved wins", { prefersDark: true, saved: JSON.stringify({ tickers: ["SPY"], panels: PANELS, theme: "light" }) });
  eq(e.themeAtLoad, "light", "the saved light theme beats a dark device"); eq(JSON.parse(e.storage.data).theme, "light", "and stays saved");
  e = await scenario("theme bad saved", { prefersDark: false, saved: JSON.stringify({ tickers: ["SPY"], panels: PANELS, theme: "blue" }) });
  eq(e.themeAtLoad, "light", "a bad saved value falls to the device");
  e = await scenario("theme media throws", { mediaThrows: true });
  eq(e.themeAtLoad, "dark", "a device question that fails gives dark");
  e = await scenario("theme click", {});
  var drawsT = FocusChart.draws.length, fetchedT = e.fetched.length, panelsT = e.calls.compare.length;
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "the attribute"); eq(pressed(e.ids["theme-switch"].children), ["false", "true"], "light pressed");
  eq(JSON.parse(e.storage.data).theme, "light", "saved"); eq(e.fetched.length, fetchedT, "no fetch");
  eq(FocusChart.draws.length, drawsT + 1, "the chart is drawn again"); eq(e.calls.compare.length, panelsT + 1, "and the panels");
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "SPY", "from the files already loaded");
  themeBtn(e, "dark").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "dark", "and back"); eq(JSON.parse(e.storage.data).theme, "dark", "saved again");
  e = await scenario("theme throwing storage", { storage: bad });
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "the click still switches without storage");
  eq(pressed(e.ids["theme-switch"].children), ["false", "true"], "and presses the button");
  console.log("OK theme");

  // the theme is saved only when it was chosen, and never over a saved value the page has not read yet
  var V1 = JSON.stringify({ tickers: ["AAA", "BBB"], panels: ["risk"] });
  e = await scenario("theme no index", { noIndex: true, saved: V1 });
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "the switch works when the data never arrives");
  eq(JSON.parse(e.storage.data), { tickers: ["AAA", "BBB"], panels: ["risk"], theme: "light" }, "only the theme was added to the saved value");
  e = await scenario("theme no index junk", { noIndex: true, saved: "not json {" });
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data), { theme: "light" }, "a junk saved value is replaced by the theme alone");
  e = await scenario("theme before setup", { saved: V1, afterBoot: function (env) {
    themeBtn(env, "light").fire("click", {});
    env.mid = JSON.parse(env.storage.data);
  } });
  eq(e.mid, { tickers: ["AAA", "BBB"], panels: ["risk"], theme: "light" }, "the click before setup wrote only the theme");
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "still light once the page has loaded");
  eq(chosen(e), ["AAA", "BBB"], "the saved tickers are the chosen ones"); eq(e.calls.risk.length, 1, "and the saved panel is drawn");
  eq(pressed(e.ids["theme-switch"].children), ["false", "true"], "light pressed");
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data).tickers, ["BBB"], "a later save keeps the tickers"); eq(JSON.parse(e.storage.data).panels, ["risk"], "and the panels");
  eq(JSON.parse(e.storage.data).theme, "light", "and the chosen theme");
  e = await scenario("theme not chosen", {});
  rmBtn(e, 0).fire("click", {}); await settle();
  eq("theme" in JSON.parse(e.storage.data), false, "no choice, no theme key after a save made for another reason");
  e = await scenario("theme not chosen dark device", { prefersDark: true });
  rmBtn(e, 0).fire("click", {}); await settle();
  eq("theme" in JSON.parse(e.storage.data), false, "a dark device is not a choice");
  e = await scenario("theme not chosen light device", { prefersDark: false });
  eq(e.themeAtLoad, "light", "the device decides");
  rmBtn(e, 0).fire("click", {}); await settle();
  eq("theme" in JSON.parse(e.storage.data), false, "a light device is not a choice either");
  e = await scenario("theme saved kept", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, theme: "light" }) });
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data).theme, "light", "a saved choice survives a save made for another reason");
  e = await scenario("theme saved kept no layout", { noLayout: true, saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, theme: "light" }) });
  eq(e.themeAtLoad, "light", "without the layout script the choice still applies");
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data).theme, "light", "and is still saved");
  e = await scenario("theme throwing storage early", { storage: bad, afterBoot: function (env) { themeBtn(env, "light").fire("click", {}); } });
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "a click before setup switches without storage");
  themeBtn(e, "dark").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "dark", "a click after setup switches without storage");
  eq(pressed(e.ids["theme-switch"].children), ["true", "false"], "and presses the button");
  console.log("OK theme saving");

  // ---- panels as tabs
  function withTab(tab, panels) { return JSON.stringify({ tickers: ["SPY", "QQQ"], panels: panels || PANELS, tab: tab }); }
  function tabRow(id, title) { return ["button", "button", "tab", "tab-" + id, title, "tab"]; }

  // one tab per enabled panel in the index's order, the first selected; only its section is shown and drawn
  e = await scenario("tabs default", {});
  eq(tabBtns(e).map(function (b) { return [b.tagName, b.type, b.className, b.id, b.textContent, b.getAttribute("role")]; }),
     [tabRow("compare", "COMPARE"), tabRow("risk", "RISK"), tabRow("dates", "DATES")], "one tab per panel, in the index's order");
  eq(tabMarks(e), ["true", "false", "false"], "the first is selected"); eq(e.ids["panel-tabs"].hidden, false, "the row is shown");
  eq(shownSections(e), [true, false, false], "only its section is shown"); eq(sectionRoles(e), ["tabpanel", null, null], "the shown section is the tab panel");
  eq(drawnPanels(e), ["compare"], "only it is drawn"); eq(e.calls.compare.length, 1, "once");
  eq(JSON.parse(e.storage.data).tab, "compare", "the active tab is saved");
  console.log("OK tabs default");

  // a click: that panel is shown and drawn from the files already loaded, nothing else is redrawn, the row stays
  e = await scenario("tabs click", {});
  var fetchedK = e.fetched.length, chartK = FocusChart.draws.length, second = tabBtns(e)[1];
  second.fire("click", {}); await settle();
  eq(e.calls.risk.length, 1, "the panel is drawn once"); eq(e.calls.risk[0].tickers, ["SPY", "QQQ"], "from the ticker files already loaded");
  eq(e.calls.risk[0].index.scorecard, { marker: "sc" }, "with the index the page loaded");
  eq(e.calls.compare.length, 1, "the first panel is not drawn again"); eq(drawnPanels(e), ["compare", "risk"], "no third panel");
  eq(shownSections(e), [false, true, false], "the first is hidden"); eq(sectionRoles(e), [null, "tabpanel", null], "the role moved");
  eq(tabMarks(e), ["false", "true", "false"], "aria-selected moved"); eq(JSON.parse(e.storage.data).tab, "risk", "saved");
  eq(e.fetched.length, fetchedK, "no fetch"); eq(FocusChart.draws.length, chartK, "the chart is not drawn again");
  eq(tabBtns(e)[1] === second, true, "the row was not rebuilt"); eq(globalThis.__active === second, true, "the keyboard stays on the clicked tab");
  second.fire("click", {}); await settle();
  eq(e.calls.risk.length, 1, "the active tab clicked again draws nothing");
  type(e, "AAA"); await settle();
  eq(e.calls.risk[e.calls.risk.length - 1].tickers, ["SPY", "QQQ", "AAA"], "a new ticker redraws the active panel");
  eq(e.calls.compare.length, 1, "and only that one"); eq(JSON.parse(e.storage.data).tab, "risk", "the tab is kept");
  console.log("OK tabs click");

  // a saved tab that names an enabled panel is shown; an unknown or switched-off one falls back to the first enabled
  e = await scenario("tabs saved", { saved: withTab("dates") });
  eq(shownSections(e), [false, false, true], "the saved tab is shown"); eq(tabMarks(e), ["false", "false", "true"], "and selected");
  eq(drawnPanels(e), ["dates"], "and drawn"); eq(JSON.parse(e.storage.data).tab, "dates", "and kept");
  e = await scenario("tabs saved unknown", { saved: withTab("nopanel") });
  eq(shownSections(e), [true, false, false], "an unknown tab falls back to the first"); eq(JSON.parse(e.storage.data).tab, "compare", "and the fallback is saved");
  e = await scenario("tabs saved off", { saved: withTab("compare", ["risk", "dates"]) });
  eq(tabIds(e), ["tab-risk", "tab-dates"], "only the enabled panels have tabs"); eq(shownSections(e), [false, true, false], "a switched-off tab falls back to the first enabled");
  eq(drawnPanels(e), ["risk"], "and that one is drawn"); eq(JSON.parse(e.storage.data).tab, "risk", "saved");
  e = await scenario("tabs saved junk", { saved: withTab(5) });
  eq(shownSections(e), [true, false, false], "a tab that is not a string falls back");
  console.log("OK tabs saved");

  // the settings: switching the active panel off shows the next; the row is rebuilt with one tab fewer
  e = await scenario("tabs settings", {});
  await tick(toggleBox(e, 0), false);
  eq(tabIds(e), ["tab-risk", "tab-dates"], "one tab fewer"); eq(tabMarks(e), ["true", "false"], "the next enabled panel's tab is selected");
  eq(shownSections(e), [false, true, false], "its section is shown"); eq(sectionRoles(e), [null, "tabpanel", null], "as the tab panel");
  eq(e.calls.risk.length, 1, "and drawn"); eq(e.calls.dates === undefined, true, "the other is not drawn");
  eq(JSON.parse(e.storage.data).tab, "risk", "saved"); eq(JSON.parse(e.storage.data).panels, ["risk", "dates"], "with the panels");
  await tick(toggleBox(e, 2), false);
  eq(tabIds(e), ["tab-risk"], "another panel off, another tab fewer"); eq(shownSections(e), [false, true, false], "the active panel stays");
  await tick(toggleBox(e, 0), true);
  eq(tabIds(e), ["tab-compare", "tab-risk"], "a panel switched on is back in the index's order"); eq(tabMarks(e), ["false", "true"], "the active tab stays");
  e = await scenario("tabs settings last", { saved: withTab("dates") });
  await tick(toggleBox(e, 2), false);
  eq(tabIds(e), ["tab-compare", "tab-risk"], "the last panel off"); eq(tabMarks(e), ["true", "false"], "the first enabled panel is active");
  eq(shownSections(e), [true, false, false], "and shown"); eq(e.calls.compare.length, 1, "and drawn");
  e = await scenario("tabs stale", {});
  var stale = tabBtns(e)[1];
  await tick(toggleBox(e, 1), false);
  stale.fire("click", {}); await settle();
  eq(shownSections(e), [true, false, false], "a click on a tab whose panel was switched off changes nothing");
  eq(JSON.parse(e.storage.data).tab, "compare", "the saved tab is still an enabled panel"); eq(e.calls.risk === undefined, true, "and nothing was drawn for it");
  console.log("OK tabs settings");

  // no panel enabled: no tabs, the row hidden, no section shown, the chart, the header and the figures still drawn
  e = await scenario("tabs none", {});
  await tick(toggleBox(e, 0), false); await tick(toggleBox(e, 1), false);
  var panelsN = JSON.stringify(Object.keys(e.calls).map(function (k) { return [k, e.calls[k].length]; })), chartN = FocusChart.draws.length;
  await tick(toggleBox(e, 2), false);
  eq(tabBtns(e).length, 0, "the row is empty"); eq(e.ids["panel-tabs"].hidden, true, "and hidden");
  eq(shownSections(e), [false, false, false], "no section is shown"); eq(sectionRoles(e), [null, null, null], "none is a tab panel");
  eq(JSON.stringify(Object.keys(e.calls).map(function (k) { return [k, e.calls[k].length]; })), panelsN, "no panel was drawn");
  eq(FocusChart.draws.length, chartN + 1, "the chart is drawn again"); eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "SPY", "for the focus");
  eq(e.ids["head-symbol"].textContent, "SPY", "the header is drawn"); eq([e.ids["ticker-head"].hidden, e.ids["key-figures"].hidden], [false, false], "with the figures");
  eq(JSON.parse(e.storage.data).tab, null, "the saved tab is null"); eq(JSON.parse(e.storage.data).panels, [], "with no panels");
  await tick(toggleBox(e, 1), true);
  eq(tabIds(e), ["tab-risk"], "a panel back on gets its tab"); eq(e.ids["panel-tabs"].hidden, false, "the row is shown again");
  eq(tabMarks(e), ["true"], "selected"); eq(shownSections(e), [false, true, false], "and its section shown"); eq(e.calls.risk.length >= 1, true, "and drawn");
  e = await scenario("tabs none saved", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: [] }) });
  eq(tabBtns(e).length, 0, "no tabs"); eq(e.ids["panel-tabs"].hidden, true, "the row is hidden"); eq(shownSections(e), [false, false, false], "no section shown");
  eq(Object.keys(e.calls), [], "no panel drawn"); eq(FocusChart.draws.length, 1, "the chart is drawn"); eq(JSON.parse(e.storage.data).tab, null, "tab saved as null");
  console.log("OK tabs none");

  // storage that throws: a click still switches
  e = await scenario("tabs throwing storage", { storage: bad });
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(shownSections(e), [false, true, false], "the click switches"); eq(tabMarks(e), ["false", "true", "false"], "and marks"); eq(e.calls.risk.length, 1, "and draws");
  console.log("OK tabs throwing storage");

  // the layout script missing, or failing: the first enabled panel is the active one
  e = await scenario("tabs no layout", { noLayout: true, saved: withTab("dates") });
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates"], "the tabs are there"); eq(tabMarks(e), ["true", "false", "false"], "the first is selected");
  eq(shownSections(e), [true, false, false], "its section is shown"); eq(drawnPanels(e), ["compare"], "and drawn");
  tabBtns(e)[2].fire("click", {}); await settle();
  eq(shownSections(e), [false, false, true], "a click still switches"); eq(e.calls.dates.length, 1, "and draws");
  e = await scenario("tabs layout fails", { layoutThrows: "activeTab", saved: withTab("risk") });
  eq(shownSections(e), [true, false, false], "a failing activeTab gives the first enabled panel"); eq(drawnPanels(e), ["compare"], "drawn");
  console.log("OK tabs no layout");

  // a click before the ticker files have arrived is remembered and shown, and drawn once the files arrive
  e = await scenario("tabs held", { hold: true });
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates"], "the tabs are there before the files"); eq(shownSections(e), [true, false, false], "only the active section is shown");
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(drawnPanels(e), [], "nothing is drawn before the files arrive"); eq(tabMarks(e), ["false", "true", "false"], "the mark moved");
  eq(shownSections(e), [false, true, false], "the section changed"); eq(JSON.parse(e.storage.data).tab, "risk", "saved");
  e.release(); await settle();
  eq(drawnPanels(e), ["risk"], "the clicked panel is drawn once the files arrive"); eq(e.calls.risk.length, 1, "once");
  eq(e.calls.risk[0].tickers, ["SPY", "QQQ"], "with the files");
  console.log("OK tabs held");

  // the drawing scripts get a fourth argument, { focus }: the focused ticker or null
  e = await scenario("view default", {});
  eq(e.calls.compare[0].argc, 4, "four arguments"); eq(e.calls.compare[0].view, { focus: "SPY" }, "the view holds the focused ticker");
  e = await scenario("view saved focus", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, focus: "QQQ" }) });
  eq(e.calls.compare[0].view, { focus: "QQQ" }, "the saved focus");
  e = await scenario("view none", { saved: JSON.stringify({ tickers: [], panels: PANELS }) });
  eq(e.calls.compare[0].tickers, [], "no tickers"); eq(e.calls.compare[0].view, { focus: null }, "no ticker, no focus: null");

  // a change of focus draws the active panel again from the files already loaded, with the new focus
  e = await scenario("view change", {});
  var fetchedV = e.fetched.length;
  symBtns(e)[1].fire("click", {}); await settle();
  eq(e.calls.compare.length, 2, "the active panel is drawn again");
  eq(e.calls.compare[1].tickers, ["SPY", "QQQ"], "from the files already loaded"); eq(e.calls.compare[1].view, { focus: "QQQ" }, "with the new focus");
  eq(e.fetched.length, fetchedV, "no fetch"); eq(drawnPanels(e), ["compare"], "no other panel is drawn");
  eq(JSON.parse(e.storage.data).focus, "QQQ", "the focus is saved");
  symBtns(e)[1].fire("click", {}); await settle();
  eq(e.calls.compare.length, 2, "the focused chip clicked again changes nothing");
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(e.calls.risk.length, 1, "a tab drawn after the change"); eq(e.calls.risk[0].view, { focus: "QQQ" }, "takes the focus as it is");
  symBtns(e)[0].fire("click", {}); await settle();
  eq(e.calls.risk.length, 2, "the panel of the open tab is the one drawn again"); eq(e.calls.risk[1].view, { focus: "SPY" }, "with the new focus");
  eq(e.calls.compare.length, 2, "and the hidden one is not");
  e = await scenario("view remove focus", { saved: JSON.stringify({ tickers: ["SPY", "QQQ"], panels: PANELS, focus: "QQQ" }) });
  rmBtn(e, 1).fire("click", {}); await settle();
  eq(e.calls.compare[e.calls.compare.length - 1].view, { focus: "SPY" }, "removing the focused ticker moves the focus, and the panel is drawn with it");
  e = await scenario("view held", { hold: true });
  symBtns(e)[1].fire("click", {}); await settle();
  eq(drawnPanels(e), [], "a change of focus before the files arrive draws no panel");
  e.release(); await settle();
  eq(e.calls.compare.length, 1, "drawn once the files arrive"); eq(e.calls.compare[0].view, { focus: "QQQ" }, "with the focus chosen meanwhile");
  e = await scenario("view throwing panel", { throwIn: "compare" });
  symBtns(e)[1].fire("click", {}); await settle();
  eq(e.ids["chosen"].children.length, 2, "a panel that fails on a change of focus does not stop the page");
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "QQQ", "the chart is still drawn for the new focus");
  console.log("OK view");

  // the active tab is brought into view in the tab row, never the page: after the tabs are built, and after a tab is chosen
  var BOXES = { "tab-compare": [0, 100], "tab-risk": [100, 100], "tab-dates": [200, 100] };
  function rowLeft(env) { return env.ids["panel-tabs"].scrollLeft; }
  e = await scenario("tab scroll saved", { tabBoxes: BOXES, strip: { client: 100, scroll: 500, left: 0 }, scrollTo: true, saved: withTab("dates") });
  eq(rowLeft(e), 200, "a saved tab far to the right is centred in the row after the load"); eq(e.windowScrolls, [], "the window is not scrolled");
  e = await scenario("tab scroll in view", { tabBoxes: BOXES, strip: { client: 100, scroll: 500, left: 0 }, scrollTo: true });
  eq(rowLeft(e), 0, "the first tab is in view: nothing moves");
  e = await scenario("tab scroll row measured from its parent", { tabBoxes: BOXES, tabParent: true, strip: { client: 100, scroll: 500, left: 0 }, saved: withTab("dates") });
  eq(rowLeft(e), 200, "a tab measured from another offset parent than the row is taken relative to the row");
  e = await scenario("tab scroll row is the offset parent", { tabBoxes: BOXES, rowParent: true, strip: { client: 100, scroll: 500, left: 0 }, saved: withTab("dates") });
  eq(e.ids["panel-tabs"].offsetLeft, 20, "the row sits 20 from its own parent");
  eq(tabBtns(e)[2].offsetParent === e.ids["panel-tabs"], true, "the tab's offset parent is the row");
  eq(rowLeft(e), 200, "the tab's offsetLeft already counts from the row: nothing is subtracted (200 + 50 - 100 / 2 = 200, not 180)");
  e = await scenario("tab scroll click", { tabBoxes: BOXES, strip: { client: 150, scroll: 500, left: 0 }, scrollTo: true });
  tabBtns(e)[2].fire("click", {}); await settle();
  eq(rowLeft(e), 175, "a tab chosen off to the right is centred");
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(rowLeft(e), 75, "a tab chosen off to the left is centred");
  tabBtns(e)[0].fire("click", {}); await settle();
  eq(rowLeft(e), 0, "the first tab: the left end"); eq(e.windowScrolls, [], "the window is not scrolled");
  e = await scenario("tab scroll roomy row", { tabBoxes: BOXES, strip: { client: 300, scroll: 300, left: 0 }, scrollTo: true });
  tabBtns(e)[1].fire("click", {}); await settle();
  eq(rowLeft(e), 0, "every tab fits: the row stays where it is");
  e = await scenario("tab scroll held", { hold: true, tabBoxes: BOXES, strip: { client: 150, scroll: 500, left: 0 } });
  tabBtns(e)[2].fire("click", {}); await settle();
  eq(rowLeft(e), 175, "a tab chosen before the files arrive is brought into view too");
  e = await scenario("tab scroll no layout", { noLayout: true, tabBoxes: BOXES, strip: { client: 100, scroll: 500, left: 0 }, saved: withTab("dates") });
  eq(rowLeft(e), 0, "without the layout script the row stays"); eq(drawnPanels(e), ["compare"], "and the page still draws");
  tabBtns(e)[2].fire("click", {}); await settle();
  eq(e.calls.dates.length, 1, "a click still switches");
  e = await scenario("tab scroll fails", { layoutThrows: "tabScroll", tabBoxes: BOXES, strip: { client: 100, scroll: 500, left: 0 }, saved: withTab("dates") });
  eq(rowLeft(e), 0, "a failing tabScroll leaves the row"); eq(drawnPanels(e), ["dates"], "and the page still draws");
  e = await scenario("tab scroll unmeasured", { strip: { client: 100, scroll: 500, left: 7 }, saved: withTab("dates") });
  eq(drawnPanels(e), ["dates"], "a row that cannot be measured does not stop the page");
  eq(rowLeft(e), 7, "and its scrollLeft is where it was");
  console.log("OK tab scroll");

  // install: the public page registers sw.js once, the local page never, and a failed registration changes nothing
  var regs = [];
  var goodSw = { register: function (u) { regs.push(u); return Promise.resolve({}); } };
  e = await scenario("install public", { sw: goodSw });
  eq(regs, ["sw.js"], "registered once, by a relative address"); eq(e.calls.compare.length, 1, "and the page drew");
  regs.length = 0;
  e = await scenario("install local", { sw: goodSw, mode: "local" });
  eq(regs, [], "never in local mode"); eq(e.calls.compare.length, 1, "and the page drew");
  e = await scenario("install no worker support", {});
  eq(e.calls.compare.length, 1, "a browser without service workers still draws");
  e = await scenario("install rejected", { sw: { register: function (u) { regs.push(u); return Promise.reject(new Error("refused")); } } });
  eq(regs, ["sw.js"], "tried once"); eq(e.calls.compare.length, 1, "a rejected registration still draws"); eq(chosen(e), ["SPY", "QQQ"], "with the chosen tickers");
  regs.length = 0;
  e = await scenario("install throws", { sw: { register: function (u) { regs.push(u); throw new Error("sync failure"); } } });
  eq(regs, ["sw.js"], "tried once"); eq(e.calls.compare.length, 1, "a registration that throws still draws");
  console.log("OK install");

  // a page opened from this machine leaves no worker behind
  var loopback = ["localhost", "127.0.0.1", "[::1]", "app.localhost"];
  for (var lb = 0; lb < loopback.length; lb++) {
    regs.length = 0;
    e = await scenario("install loopback " + loopback[lb], { sw: goodSw, hostname: loopback[lb] });
    eq(regs, [], "never from " + loopback[lb]); eq(e.calls.compare.length, 1, "and the page drew from " + loopback[lb]);
  }
  var outside = ["example.test", "notlocalhost.example", "192.0.2.7"];
  for (var ob = 0; ob < outside.length; ob++) {
    regs.length = 0;
    e = await scenario("install outside " + outside[ob], { sw: goodSw, hostname: outside[ob] });
    eq(regs, ["sw.js"], "registered once from " + outside[ob]);
  }
  regs.length = 0;
  e = await scenario("install odd host", { sw: goodSw, hostname: 5 });
  eq(regs, ["sw.js"], "a host name that is not text does not stop the registration");
  regs.length = 0;
  e = await scenario("install loopback local mode", { sw: goodSw, hostname: "localhost", mode: "local" });
  eq(regs, [], "and local mode still never registers");
  console.log("OK install loopback");

  // when the index cannot be loaded the empty cards go; the top bar and the message stay
  e = await scenario("failed load", { noIndex: true });
  eq(e.ids["message"].textContent, "The data could not be loaded. Try again later.", "the message");
  ["ticker-head", "focus-card", "key-figures", "panel-tabs"].forEach(function (id) { eq(e.ids[id].hidden, true, id + " hidden"); });
  eq(e.sections.map(function (s) { return s.hidden; }), [true, true, true], "every panel section hidden");
  eq([e.ids["theme-switch"].hidden, e.ids["message"].hidden, e.ids["settings-button"].hidden], [false, false, false], "the top bar stays");
  eq(e.ids["theme-switch"].children.length, 2, "with its two buttons");
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(e.doc.documentElement.getAttribute("data-theme"), "light", "the theme switch still switches");
  eq(Object.keys(e.calls), [], "no panel was drawn");
  e = await scenario("good load", {});
  eq(e.ids["message"].textContent, "", "a good load says nothing");
  eq([e.ids["focus-card"].hidden, e.ids["panel-tabs"].hidden, e.ids["key-figures"].hidden], [false, false, false], "and keeps its cards");
  eq(e.sections.map(function (s) { return s.hidden; }), [false, true, true], "and shows the active panel");
  console.log("OK failed load");
  // A stale file from the other mode or ticker cannot be displayed under the current label.
  for (const pair of [["public", "local"], ["local", "public"]]) {
    e = await scenario("wrong index", { mode: pair[0], indexMode: pair[1] });
    eq(e.fetched, ["data/index.json"], "stop before loading data for a different mode");
    eq(e.ids["panel-tabs"].hidden, true, "hide mismatched build");
    eq(e.ids["message"].textContent, "The data could not be loaded. Try again later.", "wrong mode");
    e = await scenario("wrong mode", { mode: pair[0], replaceSPY: { mode: pair[1], price: 42 } });
    eq(e.ids["head-asof"].textContent, "no data", "wrong mode rejected");
    eq(e.ids["head-price"].textContent, "", "no stale price");
  }
  for (const replacement of [{ ticker: "QQQ" }, { mode: null }]) {
    e = await scenario("wrong ticker file", { replaceSPY: replacement });
    eq(e.ids["head-symbol"].textContent, "SPY", "requested ticker stays selected");
    eq(e.ids["head-asof"].textContent, "no data", "wrong file rejected");
    symBtns(e)[1].fire("click", {}); await settle();
    eq(e.ids["head-symbol"].textContent, "QQQ", "other tickers still work");
  }
  console.log("OK file consistency");

  // ---- the radar panel: its file, the bell, and panels the saved value has never seen
  var RADAR_PANELS = PANELS.concat(["radar"]);
  function rsaved(o) { return JSON.stringify(Object.assign({ tickers: ["SPY", "QQQ"] }, o)); }
  function bell(env) {
    return [env.ids["radar-bell"].hidden, env.ids["radar-count"].hidden, env.ids["radar-count"].textContent, env.ids["radar-bell"].getAttribute("aria-label")];
  }
  function bellHidden(env) { return [env.ids["radar-bell"].hidden, env.ids["radar-count"].hidden]; }
  var COUNT4 = [false, false, "4", "Radar: 4 for your tickers"];

  // the file is fetched beside the others and attached as index.radar; the bell counts from the ticker files
  e = await scenario("radar load", { radar: true, saved: rsaved({ panels: RADAR_PANELS, tab: "radar" }) });
  eq(e.fetched.filter(function (u) { return u === "data/radar.json"; }).length, 1, "the radar file is fetched once, by a relative address");
  eq(e.calls.radar.length, 1, "the radar panel is drawn"); eq(e.calls.radar[0].tickers, ["SPY", "QQQ"], "with the chosen items");
  eq(e.calls.radar[0].index.radar, { marker: "rd" }, "index.radar reaches the panel function");
  eq(e.calls.radar[0].index.scorecard, { marker: "sc" }, "beside the scorecard"); eq(e.calls.radar[0].index.calendar, { marker: "cal" }, "and the calendar");
  eq(bell(e), COUNT4, "two conditions and a move outside 95% for SPY, one condition for QQQ");
  eq(e.ids["radar-count"].hidden, false, "the badge is shown");
  e = await scenario("radar file missing", { radar: true, noRadarFile: true, saved: rsaved({ panels: RADAR_PANELS, tab: "radar" }) });
  eq(e.fetched.indexOf("data/radar.json") >= 0, true, "it was asked for"); eq(e.calls.radar[0].index.radar, null, "an unfetchable file gives null");
  eq(e.calls.compare === undefined, true, "only the open tab is drawn"); eq(bell(e), COUNT4, "the bell still counts from the ticker files");
  eq(e.calls.radar[0].index.scorecard, { marker: "sc" }, "and the rest of the index is whole");
  e = await scenario("radar file and scorecard missing", { radar: true, noRadarFile: true, noScorecard: true });
  eq(e.calls.compare[0].index.radar, null, "null"); eq(e.calls.compare[0].index.scorecard, null, "each file fails on its own"); eq(e.calls.compare[0].index.calendar, { marker: "cal" }, "the calendar is kept");
  console.log("OK radar load");

  // the bell: shown when the index lists a radar panel, its badge follows each draw
  e = await scenario("radar fresh", { radar: true });
  eq(bell(e), COUNT4, "shown with the count after the first draw"); eq(drawnPanels(e), ["compare"], "the first tab is the open one");
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates", "tab-radar"], "with no saved value every panel is on");
  eq(Object.keys(JSON.parse(e.storage.data)), ["tickers", "panels", "focus", "range", "compare", "markers", "brackets", "tab", "known"], "known is saved after the tab");
  eq(JSON.parse(e.storage.data).known, RADAR_PANELS, "every panel of the index"); eq(JSON.parse(e.storage.data).panels, RADAR_PANELS, "all on");
  e = await scenario("radar nothing to count", { radar: true, saved: rsaved({ tickers: ["AAA"], panels: RADAR_PANELS }) });
  eq(bell(e), [false, true, "", "Radar"], "a draw with nothing to count hides the badge and drops the number from the label");
  e = await scenario("radar draws follow", { radar: true });
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(bell(e), [false, false, "1", "Radar: 1 for your tickers"], "removing SPY leaves QQQ's one line");
  rmBtn(e, 0).fire("click", {}); await settle();
  eq(bell(e), [false, true, "", "Radar"], "no ticker, nothing to count");
  type(e, "SPY"); await settle();
  eq(bell(e), [false, false, "3", "Radar: 3 for your tickers"], "adding SPY brings its three lines");
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(bell(e), [false, false, "3", "Radar: 3 for your tickers"], "a theme switch draws again and the count stays");
  e = await scenario("radar failed item", { radar: true, missing: ["SPY"] });
  eq(bell(e), [false, false, "1", "Radar: 1 for your tickers"], "a ticker whose file did not load counts nothing");
  e = await scenario("radar stale item", { radar: true, staleAs: { SPY: "2026-12-03" } });
  eq(bell(e), [false, false, "1", "Radar: 1 for your tickers"], "a ticker with an older last session counts nothing");
  e = await scenario("radar stale other item", { radar: true, staleAs: { QQQ: "2026-12-03" } });
  eq(bell(e), [false, false, "3", "Radar: 3 for your tickers"], "and only that one is left out");
  e = await scenario("radar stale all", { radar: true, staleAs: { SPY: "2026-12-03", QQQ: "2026-12-02" } });
  eq(bell(e), [false, true, "", "Radar"], "all stale: nothing to count");
  e = await scenario("radar bell absent", {});
  eq(bellHidden(e), [true, true], "an index without a radar panel leaves the bell hidden"); eq(e.calls.compare.length, 1, "and the page draws");
  e = await scenario("radar bell no layout", { radar: true, noLayout: true });
  eq(bellHidden(e), [true, true], "without Layout the bell stays hidden"); eq(e.calls.compare.length, 1, "and the page draws");
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates", "tab-radar"], "the radar tab is still there");
  e = await scenario("radar bell layout fails", { radar: true, layoutThrows: "radarCount" });
  eq(bellHidden(e), [true, true], "a count that fails leaves the bell hidden"); eq(e.calls.compare.length, 1, "and the page draws"); eq(FocusChart.draws.length, 1, "chart too");
  e = await scenario("radar bell failed load", { radar: true, noIndex: true });
  eq(bellHidden(e), [true, true], "no index, no bell");
  console.log("OK radar bell");

  // a click on the bell: switch the panel on if it is off (in the index's order), open it, save, draw it, no fetch
  var OFF = rsaved({ panels: ["compare", "dates"], known: ["compare", "radar", "risk", "dates"] });
  e = await scenario("radar click off", { radar: true, radarAt: 1, scroll: true, saved: OFF });
  eq(tabIds(e), ["tab-compare", "tab-dates"], "radar is off in the saved value"); eq(bell(e), COUNT4, "the bell is there with its count");
  var fetchedR = e.fetched.length, chartR = FocusChart.draws.length;
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(tabIds(e), ["tab-compare", "tab-radar", "tab-dates"], "its tab is back, in the index's order");
  eq(tabMarks(e), ["false", "true", "false"], "and selected");
  eq(shownSections(e), [false, true, false, false], "its section is shown"); eq(sectionRoles(e), [null, "tabpanel", null, null], "as the tab panel");
  eq(e.calls.radar.length, 1, "drawn once"); eq(e.calls.radar[0].tickers, ["SPY", "QQQ"], "from the files already loaded");
  eq(e.calls.radar[0].index.radar, { marker: "rd" }, "with the radar file the page loaded");
  eq(JSON.parse(e.storage.data).tab, "radar", "the tab is saved"); eq(JSON.parse(e.storage.data).panels, ["compare", "radar", "dates"], "and the panels, in the index's order");
  eq(JSON.parse(e.storage.data).known, ["compare", "radar", "risk", "dates"], "known stays whole");
  eq(e.fetched.length, fetchedR, "no fetch"); eq(FocusChart.draws.length, chartR, "the chart is not drawn again");
  eq(e.scrolls.length, 1, "scrolled once"); eq(e.scrolls[0][0], "radar", "to the radar section");
  eq(e.ids["panel-toggles"].children.map(function (l) { return l.children.filter(function (c) { return c.type === "checkbox"; })[0].checked; }),
     [true, true, false, true], "the Panels menu ticks it too");
  eq(bell(e), COUNT4, "and the count is the same");
  e = await scenario("radar click on", { radar: true, scroll: true });
  var fetchedO = e.fetched.length;
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(tabMarks(e), ["false", "false", "false", "true"], "a panel that is on but not open is opened"); eq(drawnPanels(e), ["compare", "radar"], "and drawn");
  eq(JSON.parse(e.storage.data).tab, "radar", "saved"); eq(e.fetched.length, fetchedO, "no fetch"); eq(e.scrolls.length, 1, "scrolled");
  e = await scenario("radar click open", { radar: true, scroll: true, saved: rsaved({ panels: RADAR_PANELS, tab: "radar" }) });
  var fetchedP = e.fetched.length, writesP = e.storage.writes.length, drawsP = e.calls.radar.length, valueP = e.storage.data;
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.fetched.length, fetchedP, "no fetch"); eq(e.storage.writes.length, writesP, "nothing saved again"); eq(e.storage.data, valueP, "the saved value is the same");
  eq(e.calls.radar.length, drawsP, "nothing redrawn"); eq(tabMarks(e), ["false", "false", "false", "true"], "the same tab");
  e = await scenario("radar click no scroll function", { radar: true, saved: OFF, radarAt: 1 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(shownSections(e), [false, true, false, false], "a section with no scrollIntoView still opens");
  // with a measurable tab row and top bar the window scrolls to the tab row, 8 px below the bar, and the section is not scrolled
  function vertical(call) { return typeof call[0] === "object" && call[0] !== null ? call[0].top : call[1]; }
  e = await scenario("radar click scrollTo", { radar: true, scroll: true, scrollTo: true, tabsTop: 900, barHeight: 57, pageOffset: 100 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.windowScrolls.length, 1, "scrollTo is called once"); eq(vertical(e.windowScrolls[0]), 900 + 100 - 57 - 8, "to the tab row, below the bar");
  eq(e.windowScrolls[0].length === 1 && e.windowScrolls[0][0].behavior === undefined, true, "with no behavior option");
  eq(e.scrolls.length, 0, "scrollIntoView is not called"); eq(tabMarks(e), ["false", "false", "false", "true"], "and the tab is open");
  e = await scenario("radar click scrollTo negative", { radar: true, scroll: true, scrollTo: true, tabsTop: 10, barHeight: 57, pageOffset: 0 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.windowScrolls.length, 1, "called once"); eq(vertical(e.windowScrolls[0]), 0, "never above the top of the page");
  e = await scenario("radar click scrollTo no offset", { radar: true, scroll: true, scrollTo: true, tabsTop: 300, barHeight: 50 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(vertical(e.windowScrolls[0]), 242, "a page without an offset counts it as zero");
  e = await scenario("radar click scrollTo no bar", { radar: true, scroll: true, scrollTo: true, tabsTop: 900, pageOffset: 100 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.windowScrolls.length, 0, "no top bar to measure: no scrollTo"); eq(e.scrolls.length, 1, "the section is scrolled into view instead");
  e = await scenario("radar click scrollTo no tab row box", { radar: true, scroll: true, scrollTo: true, barHeight: 57, pageOffset: 100 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.windowScrolls.length, 0, "a tab row that cannot be measured: no scrollTo"); eq(e.scrolls.length, 1, "the section is scrolled into view instead");
  e = await scenario("radar click measured but no scrollTo", { radar: true, scroll: true, tabsTop: 900, barHeight: 57, pageOffset: 100 });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(e.windowScrolls.length, 0, "no scrollTo function"); eq(e.scrolls.length, 1, "the section is scrolled into view instead");
  eq(tabMarks(e), ["false", "false", "false", "true"], "and the tab is open");
  e = await scenario("radar click throwing storage", { radar: true, storage: bad });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(shownSections(e), [false, false, false, true], "the click opens the panel without storage"); eq(e.calls.radar.length, 1, "and draws");
  e = await scenario("radar click held", { radar: true, hold: true });
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(drawnPanels(e), [], "before the files arrive nothing is drawn"); eq(shownSections(e), [false, false, false, true], "but the panel is shown");
  e.release(); await settle();
  eq(drawnPanels(e), ["radar"], "and drawn once the files arrive"); eq(e.calls.radar[0].index.radar, { marker: "rd" }, "with the radar file");
  console.log("OK radar click");

  // panels the saved value has never seen start switched on; one switched off on purpose stays off
  e = await scenario("radar saved without known", { radar: true, saved: rsaved({ panels: ["compare", "risk"] }) });
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-radar"], "radar is on, the two named panels are on, the old one left out is off");
  eq(JSON.parse(e.storage.data).panels, ["compare", "risk", "radar"], "saved so"); eq(JSON.parse(e.storage.data).known, RADAR_PANELS, "with known");
  e = await scenario("radar saved with known", { radar: true, saved: rsaved({ panels: ["compare"], known: ["compare", "risk", "radar"] }) });
  eq(tabIds(e), ["tab-compare", "tab-dates"], "radar and risk are off, a panel known lacks is on");
  eq(JSON.parse(e.storage.data).panels, ["compare", "dates"], "saved so"); eq(JSON.parse(e.storage.data).known, RADAR_PANELS, "known lists every panel of the index");
  e = await scenario("radar saved known junk", { radar: true, saved: rsaved({ panels: ["compare"], known: "radar" }) });
  eq(tabIds(e), ["tab-compare", "tab-radar"], "a known that is not a list counts as none");
  e = await scenario("radar saved no panels list", { radar: true, saved: rsaved({ known: ["compare"] }) });
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates", "tab-radar"], "no panels list at all: every panel on, as before");
  e = await scenario("radar saved old ids", { radar: true, saved: rsaved({ panels: [] }) });
  eq(tabIds(e), ["tab-radar"], "an empty old list leaves only the panel it has never seen");
  e = await scenario("radar saved unlisted", { saved: rsaved({ panels: ["compare"], known: ["compare"] }) });
  eq(JSON.parse(e.storage.data).known, PANELS, "an index without radar saves its own panels as known"); eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates"], "and a known that lacks the others turns them on");
  e = await scenario("radar switched off", { radar: true });
  await tick(toggleBox(e, 3), false);
  var offValue = e.storage.data;
  eq(JSON.parse(offValue).panels, PANELS, "the toggle drops radar from panels"); eq(JSON.parse(offValue).known, RADAR_PANELS, "and known still holds it");
  e = await scenario("radar stays off", { radar: true, saved: offValue });
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates"], "a panel switched off on purpose stays off"); eq(bellHidden(e)[0], false, "the bell is still there");
  e.ids["radar-bell"].fire("click", {}); await settle();
  eq(tabIds(e), ["tab-compare", "tab-risk", "tab-dates", "tab-radar"], "and the bell brings it back"); eq(JSON.parse(e.storage.data).panels, RADAR_PANELS, "saved");
  e = await scenario("radar theme only", { radar: true, noIndex: true, saved: V1 });
  themeBtn(e, "light").fire("click", {}); await settle();
  eq(JSON.parse(e.storage.data), { tickers: ["AAA", "BBB"], panels: ["risk"], theme: "light" }, "a theme saved before setup adds no known");
  console.log("OK radar saved");
  console.log("DONE");
})().catch(function (err) { console.error("FAIL " + (err && err.stack || err)); process.exit(1); });
"""


@needs_node
def test_app_js_behaviour_against_a_fake_dom(tmp_path):
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(APP), str(LAYOUT), str(FOCUS)],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    for name in ("default", "unknown", "junk", "throwing storage", "throwing panel", "five",
                 "picker", "dot", "missing", "local", "chart default", "chart local", "chart saved",
                 "chart controls", "chart switches", "chart remove", "chart failure", "chart not ok",
                 "chart stale tab", "chart throwing storage", "layout default", "layout chips",
                 "layout local", "layout not ok", "layout none", "layout missing", "layout v1",
                 "layout settings", "theme", "theme saving", "tabs default", "tabs click", "tabs saved",
                 "tabs settings", "tabs none", "tabs throwing storage", "tabs no layout", "tabs held",
                 "view", "tab scroll", "install", "install loopback", "failed load", "radar load", "radar bell", "radar click",
                 "radar saved", "file consistency"):
        assert f"OK {name}" in r.stdout, r.stdout
    assert "DONE" in r.stdout


def test_app_and_focus_chart_agree_on_ids():
    app = APP.read_text(encoding="utf-8")
    chart = (REPO / "site" / "static" / "focus_chart.js").read_text(encoding="utf-8")
    ranges = re.search(r"var RANGE_IDS = \[(.*?)\];", app, re.S).group(1)
    sessions = re.search(r"var SESSIONS = \{(.*?)\};", chart, re.S).group(1)
    assert re.findall(r'"([^"]+)"', ranges) == re.findall(r'"([^"]+)"\s*:', sessions)
    assert re.findall(r'"([^"]+)"', ranges) == ["1M", "3M", "6M", "1Y", "3Y", "5Y"]
    markers = re.search(r"var MARKERS = \[(.*?)\];", app, re.S).group(1)
    ids = re.findall(r'\[\s*"([A-Z_]+)"\s*,\s*"[^"]*"\s*\]', markers)
    labels = re.search(r"var KIND_LABELS = \{(.*?)\};", chart, re.S).group(1)
    kinds = re.findall(r"(\w+)\s*:", labels)
    assert ids == ["EARNINGS", "EX_DIVIDEND", "SPLIT", "FOMC", "CPI", "NFP"]
    assert all(i in kinds for i in ids)


# ---- a complete public site for looking at in a browser --------------------------------

def write_fixture_site(path) -> Path:
    """Write a complete public-mode site into `path` with fake fetchers and a fixed clock.

    Made-up tickers: SPY, QQQ (the same prices as SPY, so their correlation is 1.00), AAA and BBB
    (BBB's returns are the negation of AAA's, so their correlation is -1.00) and ETF1. The forecast
    log goes under a temporary copy of config/, never into the repository. Returns the path.
    """
    path = Path(path)
    work = Path(tempfile.mkdtemp(prefix="stockdash_fixture_"))
    root, cache = make_root(work), make_cache(work)
    write_json(cache / "fundamentals" / "AAA.json", history_record())
    # AAA's 21-session rows on the grid that starts 2026-06-01, every 21st session of FULL's
    # index whose 21st following session is on or before the last close, so the page has brackets
    idx = FULL["SPY"].index
    i, last = idx.get_loc(pd.Timestamp("2026-06-01")), idx.get_loc(pd.Timestamp(FRI))
    rows = []
    while i + 21 <= last:
        rows.append(log_row(idx[i].date().isoformat()))
        i += 21
    append_csv_rows(month_file(root, "log", "2026-06"), LOG_COLUMNS, rows)
    fake = Fake(world(etf_len=120))
    code = build("public", path, cache, root, SeqClock(SAT), fetchers=fake.fetchers(),
                 env=BLOCK_ENV)
    if code != 0:
        raise RuntimeError(f"fixture build returned {code}")
    return path


def test_fixture_site_is_complete(tmp_path):
    log_before = _forecast_bytes(REPO)                  # empty until the first nightly run commits a log
    out = write_fixture_site(tmp_path / "out")
    assert (out / "index.html").is_file() and (out / "data" / "tickers" / "BBB.json").is_file()
    a = load(out / "data" / "tickers" / "AAA.json")["returns"]
    b = load(out / "data" / "tickers" / "BBB.json")["returns"]
    assert np.corrcoef(a, b)[0, 1] == pytest.approx(-1.0, abs=1e-3)
    s = load(out / "data" / "tickers" / "SPY.json")["returns"]
    q = load(out / "data" / "tickers" / "QQQ.json")["returns"]
    assert s == q
    chart = load(out / "data" / "tickers" / "AAA.json")["chart"]
    # 2026-06-01 is session 0 of the grid; sessions 0, 21, ..., 105 each have a 21st following
    # session on or before 2026-12-04 (session 134), session 126 does not: six brackets
    assert len(chart["brackets"]) == 6 and chart["brackets"][0]["date"] == "2026-06-01"
    assert chart["typical_earnings_move"]["count"] == 8
    assert _forecast_bytes(REPO) == log_before


# ---- the guard on escaped forms --------------------------------------------------------

def one_page_file(tmp_path, name, text):
    out, root = tmp_path / "out", tmp_path / "root"
    out.mkdir(exist_ok=True)
    for old in out.iterdir():
        old.unlink()
    (out / name).write_text(text, encoding="utf-8")
    return out, root


@pytest.mark.parametrize("name,text", [
    ("index.html", "<p>up &uarr; now</p>"),
    ("index.html", "<p>down &darr;</p>"),
    ("index.html", "<p>&uArr; &dArr; &utrif; &dtrif;</p>"),
    ("index.html", "<p>&#8593;</p>"),
    ("index.html", "<p>&#x25B2;</p>"),
    ("index.html", "<p>&#x2b07;</p>"),
    ("index.html", "<p>b&#117;y now</p>"),
    ("index.html", "<p>s&#x65;ll</p>"),
    ("app.js", 'el.textContent = "\\u25b2";'),
    ("app.js", 'el.textContent = "\\u25B2";'),
    ("app.js", 'el.textContent = "\\u2191 up";'),
    ("app.js", 'el.textContent = "\\u{2193}";'),
    ("app.js", 'var s = "se\\u006cl";'),
    ("style.css", 'a::after { content: "\\2191"; }'),
    ("style.css", 'a::after { content: "\\25B2 "; }'),
    ("style.css", 'a::after { content: "\\002b06"; }'),
])
def test_guard_escaped_forms_in_page_files(tmp_path, name, text):
    out, root = one_page_file(tmp_path, name, text)
    msgs = check_public_output(out, root, set(), {})
    assert len(msgs) == 1 and name in msgs[0], (text, msgs)


def test_guard_escape_look_alikes_are_not_flagged(tmp_path):
    for name, text in (("index.html", "<p>a &amp; b &lt; c &copy; 2026</p>"),
                       ("app.js", 'var a = "\\u00e9"; var re = /^[A-Z0-9.\\-]{1,10}$/;'),
                       ("style.css", 'a::after { content: "\\2200 \\e9"; margin: 0 2191px; }')):
        out, root = one_page_file(tmp_path, name, text)
        assert check_public_output(out, root, set(), {}) == [], (name, text)


# ---- one ticker failing does not stop the build ----------------------------------------

def test_a_ticker_that_fails_is_listed_failed_and_the_rest_build(tmp_path, monkeypatch):
    real = build_mod.make_forecast
    bad_close = last_close("AAA")

    def picky(closes):
        if float(closes.iloc[-1]) == bad_close:
            raise RuntimeError("secret-path-private-folder")
        return real(closes)

    monkeypatch.setattr(build_mod, "make_forecast", picky)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    aaa = load(out / "data" / "tickers" / "AAA.json")
    assert aaa["ok"] is False and all(v is None for v in aaa["panels"].values())
    assert load(out / "data" / "tickers" / "BBB.json")["ok"] is True
    index = load(out / "data" / "index.json")
    assert "ticker AAA failed: RuntimeError" in index["warnings"]
    assert next(t for t in index["tickers"] if t["ticker"] == "AAA")["ok"] is False
    log = read_log(root)
    assert "AAA" not in set(log["ticker"]) and "BBB" in set(log["ticker"])
    assert whole_word_in_files("secret-path-private-folder", out) == []


def test_a_block_that_cannot_be_serialised_fails_only_its_ticker(tmp_path, monkeypatch):
    def weird(ctx):
        return {"x": {1, 2}} if ctx.ticker == "BBB" else {"x": 1}

    panels = [dataclasses.replace(p, compute=weird) if p.id == "compare" else p
              for p in load_panels()]
    monkeypatch.setattr(build_mod, "load_panels", lambda *a, **k: panels)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    assert load(out / "data" / "tickers" / "BBB.json")["ok"] is False
    assert load(out / "data" / "tickers" / "AAA.json")["panels"]["compare"] == {"x": 1}
    assert "ticker BBB failed: TypeError" in load(out / "data" / "index.json")["warnings"]
    assert "BBB" not in set(read_log(root)["ticker"])


def test_scorecard_failure_still_builds(tmp_path, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("secret-path-private-folder")

    monkeypatch.setattr(build_mod, "build_scorecard", broken)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    sc = load(out / "data" / "scorecard.json")
    assert sc["horizons"] == {}
    assert "scorecard failed: RuntimeError" in load(out / "data" / "index.json")["warnings"]
    assert (out / "index.html").is_file()
    assert whole_word_in_files("secret-path-private-folder", out) == []


def test_calendar_failure_still_builds(tmp_path, monkeypatch):
    def broken(*a, **k):
        raise ValueError("secret-path-private-folder")

    monkeypatch.setattr(build_mod, "market_events", broken)
    code, out, root, _ = go(tmp_path)
    assert code == 0
    cal = load(out / "data" / "calendar.json")
    assert cal["events"] == [] and "as_of" in cal
    assert "calendar failed: ValueError" in load(out / "data" / "index.json")["warnings"]
    assert whole_word_in_files("secret-path-private-folder", out) == []


# ---- staging and swap ------------------------------------------------------------------

def test_clean_build_leaves_no_staging_folder(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("out")) == ["out"]


def test_guard_violation_leaves_the_previous_out_untouched(tmp_path, monkeypatch):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    before = {p.relative_to(out).as_posix(): p.read_bytes() for p in all_files(out)}
    monkeypatch.setattr(build_mod, "check_public_output", lambda *a, **k: ["x.json: a problem"])
    code, _, _, _ = go(tmp_path, root=root, cache=tmp_path / "cache", out=out,
                       clock=SeqClock(datetime(2026, 12, 6, 9, 0, tzinfo=NY)))
    assert code == 1
    after = {p.relative_to(out).as_posix(): p.read_bytes() for p in all_files(out)}
    assert after == before
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("out")) == ["out"]


def test_an_exception_leaves_the_previous_out_and_no_staging_folder(tmp_path, monkeypatch):
    code, out, root, _ = go(tmp_path)
    before = (out / "index.html").read_bytes()

    def broken(*a, **k):
        raise RuntimeError("page failed")

    monkeypatch.setattr(build_mod, "render_page", broken)
    with pytest.raises(RuntimeError):
        go(tmp_path, root=root, cache=tmp_path / "cache", out=out)
    assert (out / "index.html").read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("out")) == ["out"]


def test_a_stale_staging_folder_is_cleared_first(tmp_path):
    (tmp_path / "out.staging" / "data").mkdir(parents=True)
    (tmp_path / "out.staging" / "data" / "left.json").write_text("{}", encoding="utf-8")
    code, out, _, _ = go(tmp_path)
    assert code == 0 and not (tmp_path / "out.staging").exists()
    assert not (out / "data" / "left.json").exists()


def test_out_folder_that_would_hold_the_sources_is_refused(tmp_path):
    root = make_root(tmp_path)
    for bad in (root, REPO, REPO / "site", REPO / "site" / "static", tmp_path):
        with pytest.raises(ValueError):
            build("public", bad, tmp_path / "cache", root, SeqClock(SAT),
                  fetchers=Fake(world()).fetchers(), env=BLOCK_ENV)
    assert (root / "config" / "universe.csv").is_file()


# ---- the radar file ----------------------------------------------------------------------

RADAR_AS_OF = date(2026, 12, 4)
RADAR_EMPTY = {"as_of": None, "tickers": 0, "outside68": 0, "outside95": 0, "moves": [],
               "conditions": [], "earnings": [], "ex_dividends": []}


def radar_block(z=None, conditions=(), earnings=None, ex_dividend=None):
    move = None
    if z is not None:
        outside = 95 if abs(z) >= 1.96 else 68 if abs(z) >= 0.87 else 0
        move = {"ret": round(z / 100, 6), "z": z, "outside": outside}
    return {"move": move, "prev": None, "rise": None, "extreme": None,
            "earnings": None if earnings is None else {"date": earnings, "weekdays": 1,
                                                       "typical": None},
            "ex_dividend": ex_dividend, "short_top_tenth": False, "conditions": list(conditions)}


def radar_file(block, ok=True):
    return {"ticker": "X", "ok": ok, "as_of": "2026-12-04",
            "panels": ({"compare": {}, "radar": block} if block is not None else {"compare": {}})
            if ok else None}


def test_radar_constants():
    assert build_mod.RADAR_MOVES_MAX == 50 and build_mod.RADAR_COMING_DAYS == 14


def test_radar_payload_counts_and_moves():
    from build import radar_payload
    payloads = {"AAA": radar_file(radar_block(2.5)), "BBB": radar_file(radar_block(-1.2)),
                "CCC": radar_file(radar_block(0.3)), "DDD": radar_file(radar_block(), ok=True),
                "EEE": radar_file(None), "FFF": radar_file(None, ok=False)}
    out = radar_payload(RADAR_AS_OF, payloads)
    assert list(out) == list(RADAR_EMPTY)
    assert out["as_of"] == "2026-12-04"
    assert (out["tickers"], out["outside68"], out["outside95"]) == (3, 2, 1)
    assert out["moves"] == [{"ticker": "AAA", "ret": 0.025, "z": 2.5}]
    assert out["conditions"] == [] and out["earnings"] == [] and out["ex_dividends"] == []
    json.dumps(out, allow_nan=False)


def test_radar_payload_a_file_that_is_not_ok_or_has_no_block_adds_nothing():
    from build import radar_payload
    loud = radar_block(3.0, conditions=["HIGH_52W"], earnings="2026-12-08", ex_dividend="2026-12-09")
    payloads = {"AAA": dict(radar_file(loud), ok=False), "BBB": radar_file(None),
                "CCC": dict(radar_file(None), panels={"radar": None}),
                "DDD": {"ok": True}, "EEE": {"ok": True, "panels": "junk"}}
    assert radar_payload(RADAR_AS_OF, payloads) == dict(RADAR_EMPTY, as_of="2026-12-04")


def test_radar_payload_moves_sorted_capped_and_signed():
    from build import radar_payload
    payloads = {f"T{i:02d}": radar_file(radar_block(round(2.0 + i / 100, 2))) for i in range(60)}
    payloads["NEG"] = radar_file(radar_block(-9.0))
    payloads["TIE"] = radar_file(radar_block(2.59))          # ties T59, which sorts after it
    out = radar_payload(RADAR_AS_OF, payloads)
    assert out["tickers"] == 62 and out["outside95"] == 62 and out["outside68"] == 62
    assert len(out["moves"]) == build_mod.RADAR_MOVES_MAX == 50
    assert out["moves"][0] == {"ticker": "NEG", "ret": -0.09, "z": -9.0}
    assert [m["ticker"] for m in out["moves"][1:3]] == ["T59", "TIE"]
    zs = [abs(m["z"]) for m in out["moves"]]
    assert zs == sorted(zs, reverse=True)
    assert out["moves"][-1]["ticker"] == "T12"               # 62 in all, the 12 smallest are cut


def test_radar_payload_conditions_follow_kind_order_then_ticker():
    from build import radar_payload
    from core.metrics import radar as radar_math
    payloads = {"BBB": radar_file(radar_block(conditions=["HIGH_52W", "EARNINGS_SOON"])),
                "AAA": radar_file(radar_block(conditions=["OUTSIDE_TWICE", "HIGH_52W"])),
                "CCC": radar_file(radar_block(conditions=["LOW_52W"])),
                "DDD": radar_file(radar_block(conditions=["CROWDED_SHORT_RISING", "NOT_A_KIND"]))}
    out = radar_payload(RADAR_AS_OF, payloads)
    assert out["conditions"] == [
        {"ticker": "BBB", "kind": "EARNINGS_SOON"}, {"ticker": "AAA", "kind": "HIGH_52W"},
        {"ticker": "BBB", "kind": "HIGH_52W"}, {"ticker": "CCC", "kind": "LOW_52W"},
        {"ticker": "AAA", "kind": "OUTSIDE_TWICE"}, {"ticker": "DDD", "kind": "CROWDED_SHORT_RISING"}]
    assert [c["kind"] for c in out["conditions"]] == sorted(
        (c["kind"] for c in out["conditions"]), key=radar_math.KINDS.index)
    assert out["tickers"] == 0                          # no move in any block: still listed


def test_radar_payload_coming_dates_window():
    from build import radar_payload
    payloads = {"AAA": radar_file(radar_block(earnings="2026-12-18", ex_dividend="2026-12-18")),
                "BBB": radar_file(radar_block(earnings="2026-12-19", ex_dividend="2026-12-19")),
                "CCC": radar_file(radar_block(earnings="2026-12-04", ex_dividend="2026-12-04")),
                "DDD": radar_file(radar_block(earnings="2026-12-07", ex_dividend="2026-12-05")),
                "EEE": radar_file(radar_block(earnings="2026-12-07", ex_dividend="2026-12-05")),
                "FFF": radar_file(radar_block(earnings="2026-12-03", ex_dividend="not a date")),
                "GGG": radar_file(radar_block(earnings="2026-12-05"))}
    out = radar_payload(RADAR_AS_OF, payloads)
    assert out["earnings"] == [{"ticker": "GGG", "date": "2026-12-05"},
                               {"ticker": "DDD", "date": "2026-12-07"},
                               {"ticker": "EEE", "date": "2026-12-07"},
                               {"ticker": "AAA", "date": "2026-12-18"}]
    assert out["ex_dividends"] == [{"ticker": "DDD", "date": "2026-12-05"},
                                   {"ticker": "EEE", "date": "2026-12-05"},
                                   {"ticker": "AAA", "date": "2026-12-18"}]


def test_radar_payload_without_as_of_or_payloads_is_the_empty_shape():
    from build import radar_payload
    assert radar_payload(None, {}) == RADAR_EMPTY
    assert radar_payload(RADAR_AS_OF, {}) == dict(RADAR_EMPTY, as_of="2026-12-04")
    loud = {"AAA": radar_file(radar_block(3.0, conditions=["HIGH_52W"], earnings="2026-12-07"))}
    assert radar_payload(None, loud) == RADAR_EMPTY            # nothing to measure dates against
    json.dumps(radar_payload(None, {}), allow_nan=False)


def test_radar_payload_drops_numbers_that_are_not_finite():
    from build import radar_payload
    bad = radar_block(2.5)
    bad["move"]["z"] = float("nan")
    inf = radar_block(2.5)
    inf["move"]["ret"] = float("inf")
    out = radar_payload(RADAR_AS_OF, {"AAA": radar_file(bad), "BBB": radar_file(inf)})
    assert out["moves"] == [] and out["tickers"] == 0
    json.dumps(out, allow_nan=False)


def stale_radar_file(as_of="2026-12-03"):
    loud = radar_block(3.0, conditions=["HIGH_52W", "OUTSIDE_TWICE"], earnings="2026-12-08",
                       ex_dividend="2026-12-09")
    return dict(radar_file(loud), as_of=as_of)


def test_radar_payload_uses_only_tickers_as_fresh_as_the_build():
    from build import radar_payload
    fresh = {"AAA": radar_file(radar_block(2.5, conditions=["LOW_52W"], earnings="2026-12-07",
                                           ex_dividend="2026-12-08")),
             "BBB": radar_file(radar_block(-1.2, earnings="2026-12-09")),
             "CCC": radar_file(radar_block(0.3))}
    base = radar_payload(RADAR_AS_OF, fresh)
    assert (base["tickers"], base["outside68"], base["outside95"]) == (3, 2, 1)
    assert [m["ticker"] for m in base["moves"]] == ["AAA"]
    assert len(base["earnings"]) == 2 and len(base["ex_dividends"]) == 1
    out = radar_payload(RADAR_AS_OF, {**fresh, "STALE": stale_radar_file()})
    assert out == base
    assert "STALE" not in json.dumps(out)


def test_radar_payload_a_missing_or_empty_as_of_adds_nothing():
    from build import radar_payload
    for bad in (None, "", "junk", 20261204):
        assert radar_payload(RADAR_AS_OF, {"AAA": stale_radar_file(as_of=bad)}) == \
            dict(RADAR_EMPTY, as_of="2026-12-04")
    nokey = stale_radar_file()
    del nokey["as_of"]
    assert radar_payload(RADAR_AS_OF, {"AAA": nokey}) == dict(RADAR_EMPTY, as_of="2026-12-04")


def test_radar_payload_with_every_ticker_stale_is_the_empty_shape():
    from build import radar_payload
    stale = {t: stale_radar_file() for t in ("AAA", "BBB", "CCC")}
    out = radar_payload(RADAR_AS_OF, stale)
    assert out == dict(RADAR_EMPTY, as_of="2026-12-04") and list(out) == list(RADAR_EMPTY)
    # a file dated after the build's last session is not fresh either
    assert radar_payload(RADAR_AS_OF, {"AAA": stale_radar_file(as_of="2026-12-07")}) == out


def test_a_lagging_ticker_is_not_in_the_radar_file_but_keeps_its_block(tmp_path):
    code, out, root, _ = go(tmp_path)
    assert code == 0
    first = load(out / "data" / "radar.json")
    assert first["as_of"] == "2026-12-04" and first["tickers"] >= 4
    monday = datetime(2026, 12, 7, 20, 0, tzinfo=NY)
    code, _, _, _ = go(tmp_path, clock=SeqClock(monday), fake=Fake(world(date(2026, 12, 7)),
                                                                  fail={"AAA"}),
                       root=root, cache=tmp_path / "cache", out=out)
    assert code == 0
    aaa = load(out / "data" / "tickers" / "AAA.json")
    assert aaa["as_of"] == "2026-12-04" and aaa["panels"]["radar"]["move"] is not None
    radar = load(out / "data" / "radar.json")
    assert radar["as_of"] == "2026-12-07"
    fresh = [t for t, _m in radar_expected(out) if t != "AAA"]
    assert "AAA" in [t for t, _m in radar_expected(out)] and len(fresh) >= 3
    assert radar["tickers"] == len(fresh)
    for key in ("moves", "conditions", "earnings", "ex_dividends"):
        assert "AAA" not in [row["ticker"] for row in radar[key]], key


def radar_expected(out):
    """What the radar file must say about the ticker files of a finished build."""
    moved = []
    for f in sorted((out / "data" / "tickers").glob("*.json")):
        item = load(f)
        block = (item["panels"] or {}).get("radar") if item["ok"] else None
        if block and block["move"] is not None:
            moved.append((item["ticker"], block["move"]))
    return moved


def test_public_build_writes_the_radar_file(site):
    out = site["out"]
    radar = load(out / "data" / "radar.json")
    assert list(radar) == list(RADAR_EMPTY)
    assert radar["as_of"] == "2026-12-04"
    for t in ("SPY", "QQQ", "AAA", "BBB", "ETF1"):
        block = load(out / "data" / "tickers" / f"{t}.json")["panels"]["radar"]
        assert isinstance(block, dict) and "local" not in block and "price" not in block
    moved = radar_expected(out)
    assert radar["tickers"] == len(moved) >= 4
    assert radar["outside68"] == sum(1 for _, m in moved if m["outside"] in (68, 95))
    assert radar["outside95"] == sum(1 for _, m in moved if m["outside"] == 95)
    assert [m["ticker"] for m in radar["moves"]] == [
        t for t, m in sorted(((t, m) for t, m in moved if m["outside"] == 95),
                             key=lambda p: (-abs(p[1]["z"]), p[0]))][:50]
    assert "ZZBLK" not in json.dumps(radar)


def test_radar_file_is_checked_with_the_other_public_files(copy_of_site):
    out, root = copy_of_site
    assert check_public_output(out, root, BLOCKED, LEVELS) == []
    plant(out / "data" / "radar.json", note="see ZZBLK today")
    assert check_public_output(out, root, BLOCKED, LEVELS) == [BLOCKED_NAMED_MESSAGE]
    plant(out / "data" / "radar.json", note="Sell now")
    one_message(out, root, "radar.json")


def test_local_build_writes_the_radar_file_too(tmp_path):
    code, out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    radar = load(out / "data" / "radar.json")
    assert list(radar) == list(RADAR_EMPTY) and radar["tickers"] == len(radar_expected(out)) >= 4
    block = load(out / "data" / "tickers" / "AAA.json")["panels"]["radar"]
    assert block["move"] is not None and not {"local", "price"} & set(block)


# ---- the payloads that build and local mode share ----------------------------------------

def test_index_payload_shape_and_order():
    from build import index_payload
    started = datetime(2026, 12, 5, 12, 0, tzinfo=NY)
    rows = [{"ticker": "AAA", "name": "Alpha Co", "kind": "stock"},
            {"ticker": "BBB", "name": "Beta Co", "kind": "stock"}]
    panels = load_panels()
    idx = index_payload(started, FRI, "public", panels, rows, ["a warning"],
                        {"AAA": {"as_of": "2026-12-04", "ok": True}, "BBB": {"as_of": None, "ok": False}})
    assert list(idx) == ["schema", "built_at", "as_of", "mode", "model_version", "panels",
                         "tickers", "warnings"]
    assert idx["built_at"] == "2026-12-05T17:00:00Z" and idx["as_of"] == "2026-12-04"
    assert idx["tickers"] == [
        {"ticker": "AAA", "name": "Alpha Co", "kind": "stock", "as_of": "2026-12-04", "ok": True},
        {"ticker": "BBB", "name": "Beta Co", "kind": "stock", "as_of": None, "ok": False}]
    assert [p["id"] for p in idx["panels"]] == PANEL_IDS and idx["warnings"] == ["a warning"]
    bare = index_payload(started, None, "local", panels, rows, [])
    assert bare["as_of"] is None
    assert all(t["as_of"] is None and t["ok"] is True for t in bare["tickers"])


def test_calendar_payload_success_and_failure(tmp_path):
    from build import calendar_payload
    today = date(2026, 12, 7)
    warnings = []
    cal = calendar_payload(REPO, today, warnings, last_session=date(2026, 12, 4))
    assert list(cal) == ["as_of", "events", "holidays", "past", "sessions_ahead"]
    assert cal["as_of"] == "2026-12-07"
    assert isinstance(cal["events"], list) and cal["events"] and warnings == []
    assert cal["sessions_ahead"][0] == "2026-12-07" and len(cal["sessions_ahead"]) == 21
    assert "2026-12-25" in cal["holidays"] and "2026-12-25" not in cal["sessions_ahead"]
    assert cal["past"] and all(e["kind"] == "FOMC" and e["date"] < "2026-12-07" for e in cal["past"])
    assert calendar_payload(REPO, today, [])["sessions_ahead"][0] == "2026-12-08"   # no last_session: after today
    root = make_root(tmp_path)
    (root / "config" / "calendar.csv").write_text("not,a,calendar\n", encoding="utf-8")
    warnings = []
    assert calendar_payload(root, today, warnings) == {
        "as_of": "2026-12-07", "events": [], "holidays": [], "past": [], "sessions_ahead": []}
    assert warnings == ["calendar failed: ValueError"]
    # a calendar that ends soon gives the public horizon note
    (root / "config" / "calendar.csv").write_text(
        "date,kind,label,source\n2026-12-20,CPI,Release,https://example.org/x\n", encoding="utf-8")
    warnings = []
    cal = calendar_payload(root, today, warnings)
    assert warnings == ["Calendar dates are listed through 2026-12-20; later dates are not shown yet."]


def test_empty_scorecard_shape():
    from build import empty_scorecard
    assert empty_scorecard(FRI, None) == {"rule": "dm-1", "as_of": "2026-12-04",
                                          "first_forecast_date": None, "horizons": {},
                                          "ungraded_matured": 0}
    assert empty_scorecard(FRI, date(2026, 6, 1), 4)["first_forecast_date"] == "2026-06-01"


# ---- the funds file: data/crypto.json ---------------------------------------------------

CRYPTO_AS_OF = date(2026, 12, 4)
CRYPTO_KEYS = ["ticker", "name", "holds", "move", "ret_1m", "ret_3m", "ret_12m", "vol_1y",
               "max_drawdown", "lo68", "hi68"]
MADE_UP_FUNDS = [("ETF1", "bitcoin"), ("ETF2", "ether")]


def fund_file(ticker="ETF1", as_of="2026-12-04", ok=True, **blocks):
    """A ticker file as the build writes it, with the blocks the funds file reads; a keyword
    replaces one block (compare, radar or bands)."""
    panels = {
        "compare": {"ret_1m": 0.011, "ret_3m": 0.033, "ret_12m": 0.123, "vol_1y": 0.456,
                    "beta": 1.2, "max_drawdown": -0.21, "local": {"price": 12.5}},
        "radar": {"move": {"z": 1.1, "ret": 0.0123, "outside": 0}},
        "bands": {"5": {"sigma": 0.02, "lo68": -0.04, "hi68": 0.05, "lo95": -0.08, "hi95": 0.09,
                        "fallback": 0},
                  "21": {"sigma": 0.04, "lo68": -0.1, "hi68": 0.11, "lo95": -0.2, "hi95": 0.21,
                         "fallback": 0}, "note": "a note"}}
    panels.update(blocks)
    return {"ticker": ticker, "name": ticker + " Fund", "ok": ok, "as_of": as_of, "mode": "local",
            "price": 12.5, "panels": panels}


def row_for(ticker="ETF1", holds="bitcoin", **over):
    row = {"ticker": ticker, "name": ticker + " Fund", "holds": holds, "move": 0.0123,
           "ret_1m": 0.011, "ret_3m": 0.033, "ret_12m": 0.123, "vol_1y": 0.456,
           "max_drawdown": -0.21, "lo68": -0.04, "hi68": 0.05}
    row.update(over)
    return row


def test_crypto_payload_takes_each_field_from_its_block():
    from build import crypto_payload
    out = crypto_payload(CRYPTO_AS_OF, {"ETF1": fund_file()}, MADE_UP_FUNDS)
    assert list(out) == ["as_of", "proxy", "funds"]
    assert out["as_of"] == "2026-12-04" and out["proxy"] == "IBIT"
    assert out["funds"] == [row_for()] and list(out["funds"][0]) == CRYPTO_KEYS
    # the five-session range, not the 21-session one; the move is the radar's, not a return of compare
    other = fund_file(bands={"5": {"lo68": -0.01, "hi68": 0.02}, "21": {"lo68": -0.5, "hi68": 0.6}})
    row = crypto_payload(CRYPTO_AS_OF, {"ETF1": other}, MADE_UP_FUNDS)["funds"][0]
    assert (row["lo68"], row["hi68"]) == (-0.01, 0.02)


def test_crypto_payload_follows_the_order_of_funds_and_holds_comes_from_funds():
    from build import crypto_payload
    files = {"ETF2": fund_file("ETF2"), "ETF1": fund_file("ETF1")}          # the other order
    out = crypto_payload(CRYPTO_AS_OF, files, MADE_UP_FUNDS)
    assert [(r["ticker"], r["holds"]) for r in out["funds"]] == [("ETF1", "bitcoin"),
                                                                 ("ETF2", "ether")]
    out = crypto_payload(CRYPTO_AS_OF, files, [("ETF2", "solana"), ("ETF1", "ether")])
    assert [(r["ticker"], r["holds"]) for r in out["funds"]] == [("ETF2", "solana"),
                                                                 ("ETF1", "ether")]


def test_crypto_payload_leaves_out_a_fund_that_is_missing_failed_or_stale():
    from build import crypto_payload
    files = {"ETF1": fund_file("ETF1"), "OLD": fund_file("OLD", as_of="2026-12-03"),
             "BAD": fund_file("BAD", ok=False), "NEWER": fund_file("NEWER", as_of="2026-12-07")}
    funds = [("GONE", "bitcoin"), ("OLD", "bitcoin"), ("ETF1", "bitcoin"), ("BAD", "ether"),
             ("NEWER", "ether")]
    out = crypto_payload(CRYPTO_AS_OF, files, funds)
    assert [r["ticker"] for r in out["funds"]] == ["ETF1"]
    assert "OLD" not in json.dumps(out) and "BAD" not in json.dumps(out)
    for junk in (None, "x", 5, [], {"ok": True}, {"ok": "yes", "as_of": "2026-12-04"}):
        assert crypto_payload(CRYPTO_AS_OF, {"ETF1": junk}, MADE_UP_FUNDS)["funds"] == []


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), -float("inf"), "0.1", True, [], {}])
def test_crypto_payload_gives_none_for_a_value_that_is_not_a_finite_number(bad):
    from build import crypto_payload
    file = fund_file(compare={"ret_1m": bad, "ret_3m": bad, "ret_12m": bad, "vol_1y": bad,
                              "max_drawdown": bad},
                     radar={"move": {"ret": bad}},
                     bands={"5": {"lo68": bad, "hi68": bad}})
    row = crypto_payload(CRYPTO_AS_OF, {"ETF1": file}, MADE_UP_FUNDS)["funds"][0]
    assert row == row_for(move=None, ret_1m=None, ret_3m=None, ret_12m=None, vol_1y=None,
                          max_drawdown=None, lo68=None, hi68=None)


def test_crypto_payload_gives_none_for_a_block_that_is_missing():
    from build import crypto_payload
    nothing = row_for(move=None, ret_1m=None, ret_3m=None, ret_12m=None, vol_1y=None,
                      max_drawdown=None, lo68=None, hi68=None)
    for blocks in ({"compare": None, "radar": None, "bands": None},
                   {"compare": "x", "radar": [], "bands": 3},
                   {"radar": {"move": None}, "bands": {"5": None}, "compare": {}},
                   {"radar": {}, "bands": {}, "compare": {}}):
        out = crypto_payload(CRYPTO_AS_OF, {"ETF1": fund_file(**blocks)}, MADE_UP_FUNDS)
        assert out["funds"] == [nothing], blocks
    file = fund_file()
    file["panels"] = None
    assert crypto_payload(CRYPTO_AS_OF, {"ETF1": file}, MADE_UP_FUNDS)["funds"] == [nothing]
    del file["panels"]
    assert crypto_payload(CRYPTO_AS_OF, {"ETF1": file}, MADE_UP_FUNDS)["funds"] == [nothing]
    # one missing block leaves the others whole
    row = crypto_payload(CRYPTO_AS_OF, {"ETF1": fund_file(bands=None)}, MADE_UP_FUNDS)["funds"][0]
    assert row == row_for(lo68=None, hi68=None)


def test_crypto_payload_has_no_local_or_price_key_and_no_nan():
    from build import crypto_payload
    local_file = fund_file(compare={"ret_1m": float("nan"), "local": {"price": 12.5}, "price": 9.0})
    out = crypto_payload(CRYPTO_AS_OF, {"ETF1": local_file}, MADE_UP_FUNDS)
    assert not {"local", "price"} & set(_key_names(out))
    assert "12.5" not in json.dumps(out) and "9.0" not in json.dumps(out)
    json.dumps(out, allow_nan=False)
    assert out["funds"][0]["ret_1m"] is None


def test_crypto_payload_with_no_as_of_or_no_files_is_the_empty_shape():
    from build import crypto_payload
    empty = {"as_of": None, "proxy": "IBIT", "funds": []}
    assert crypto_payload(None, {"ETF1": fund_file()}, MADE_UP_FUNDS) == empty
    assert crypto_payload(CRYPTO_AS_OF, {}, MADE_UP_FUNDS) == dict(empty, as_of="2026-12-04")
    assert crypto_payload(CRYPTO_AS_OF, {"ETF1": fund_file()}, []) == dict(empty, as_of="2026-12-04")


def test_crypto_payload_lists_the_six_funds_by_default():
    from build import crypto_payload
    from panels import CRYPTO_FUNDS, CRYPTO_PROXY
    names = [t for t, _coin in CRYPTO_FUNDS]
    assert names == ["IBIT", "FBTC", "GBTC", "ETHA", "ETHE", "BSOL"] and CRYPTO_PROXY == "IBIT"
    files = {t: fund_file(t) for t in names + ["ETF1"]}
    out = crypto_payload(CRYPTO_AS_OF, files)
    assert [(r["ticker"], r["holds"]) for r in out["funds"]] == list(CRYPTO_FUNDS)


def test_public_build_writes_the_funds_file_for_the_funds_it_built(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "CRYPTO_FUNDS",
                        [("ETF1", "bitcoin"), ("QQQ", "ether"), ("ZZBLK", "solana"),
                         ("NOPE", "solana")])
    code, out, root, _ = go(tmp_path)
    assert code == 0                                          # the public-output check passed
    assert check_public_output(out, root, BLOCKED, LEVELS) == []
    file = load(out / "data" / "crypto.json")
    assert list(file) == ["as_of", "proxy", "funds"]
    assert file["as_of"] == "2026-12-04" and file["proxy"] == "IBIT"
    assert [(r["ticker"], r["holds"]) for r in file["funds"]] == [("ETF1", "bitcoin"),
                                                                ("QQQ", "ether")]
    for row in file["funds"]:
        item = load(out / "data" / "tickers" / f"{row['ticker']}.json")
        assert list(row) == CRYPTO_KEYS and row["name"] == item["name"]
        block = item["panels"]["compare"]
        for key in ("ret_1m", "ret_3m", "ret_12m", "vol_1y", "max_drawdown"):
            assert row[key] == block[key], key
        assert row["move"] == item["panels"]["radar"]["move"]["ret"]
        five = item["panels"]["bands"]["5"] if item["panels"]["bands"] else None
        assert (row["lo68"], row["hi68"]) == ((five["lo68"], five["hi68"]) if five else (None, None))
    etf1, qqq = file["funds"]
    assert etf1["ret_12m"] is None                             # 30 sessions: no yearly return
    assert isinstance(qqq["ret_12m"], float) and isinstance(qqq["move"], float)
    assert not {"local", "price"} & set(_key_names(file))
    assert "ZZBLK" not in json.dumps(file) and "NOPE" not in json.dumps(file)


def test_public_build_without_any_built_fund_writes_the_empty_list(site):
    assert load(site["out"] / "data" / "crypto.json") == {"as_of": "2026-12-04", "proxy": "IBIT",
                                                         "funds": []}


def test_local_build_writes_the_funds_file_too(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "CRYPTO_FUNDS", [("AAA", "bitcoin")])
    code, out, _, _ = go(tmp_path, mode="local")
    assert code == 0
    file = load(out / "data" / "crypto.json")
    assert [r["ticker"] for r in file["funds"]] == ["AAA"]
    assert not {"local", "price"} & set(_key_names(file))


def test_the_funds_file_is_written_without_the_bitcoin_measure(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "CRYPTO_FUNDS", [("AAA", "bitcoin"), ("BBB", "ether")])
    # a blocked measure is tried in local mode only: the public check also reads the proxy's name in
    # every ticker's crypto block as a blocked name, so a public build refuses (pinned by
    # test_a_public_build_is_refused_when_a_measure_is_on_the_blocked_list, below)
    cases = [("cannot be loaded", Fake(crypto_world(), fail={"IBIT"}), BLOCK_ENV, "public"),
             ("is not in the world at all", Fake(world()), BLOCK_ENV, "public"),
             ("is on the blocked list", Fake(crypto_world()), {"STOCKDASH_BLOCKED": "zzblk,ibit"},
              "local")]
    for label, fake, env, mode in cases:
        base = tmp_path / label.replace(" ", "_")
        base.mkdir()
        code, out, _, fake = go(base, mode=mode, fake=fake, env=env)
        assert code == 0, label
        assert ("IBIT" not in fake.calls) == (mode == "local"), label     # a blocked name is not fetched
        for name in ("AAA", "BBB"):
            item = load(out / "data" / "tickers" / f"{name}.json")
            assert item["ok"] is True, label
            assert item["panels"]["crypto"]["reason"] == "bitcoin measure unavailable", label
        file = load(out / "data" / "crypto.json")
        assert [r["ticker"] for r in file["funds"]] == ["AAA", "BBB"], label
        assert file["as_of"] == "2026-12-04" and file["proxy"] == "IBIT", label


@pytest.mark.parametrize("measure", [build_mod.CRYPTO_PROXY, build_mod.RATES_PROXY])
def test_a_public_build_is_refused_when_a_measure_is_on_the_blocked_list(tmp_path, capsys, measure):
    # the measure is named by every ticker file (the proxy field of its block), by its own panel's
    # caption in index.html and, for the bitcoin measure, by data/crypto.json: the output check finds
    # the name, prints one line without a file name, the build returns 1 and the earlier output
    # folder is left exactly as it was
    code, out, root, _ = go(tmp_path, fake=Fake(crypto_world()))
    assert code == 0
    before = {p.relative_to(out).as_posix(): p.read_bytes() for p in all_files(out)}
    ticker_files = sorted(p for p in before if p.startswith("data/tickers/"))
    assert ticker_files and "data/crypto.json" in before
    capsys.readouterr()
    env = {"STOCKDASH_BLOCKED": "zzblk," + measure.lower()}
    code, _, _, fake = go(tmp_path, fake=Fake(crypto_world()), out=out, root=root,
                          cache=tmp_path / "cache", env=env)
    printed = capsys.readouterr().out
    assert code == 1
    assert "public-output check failed" in printed
    assert [line.strip() for line in printed.splitlines()].count(BLOCKED_NAMED_MESSAGE) == 1
    assert measure not in fake.calls                       # a blocked name is never fetched
    after = {p.relative_to(out).as_posix(): p.read_bytes() for p in all_files(out)}
    assert after == before
    assert not (tmp_path / "out.staging").exists()
    assert measure not in printed                          # the messages name files, never the text found


def test_a_fund_that_failed_is_left_out_of_the_funds_file(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "CRYPTO_FUNDS", [("AAA", "bitcoin"), ("BBB", "ether")])
    code, out, _, _ = go(tmp_path, fake=Fake(world(), fail={"AAA"}))
    assert code == 0
    assert load(out / "data" / "tickers" / "AAA.json")["ok"] is False
    file = load(out / "data" / "crypto.json")
    assert [r["ticker"] for r in file["funds"]] == ["BBB"]


def test_a_stale_fund_is_left_out_of_the_funds_file_but_keeps_its_own_file(tmp_path, monkeypatch):
    monkeypatch.setattr(build_mod, "CRYPTO_FUNDS", [("AAA", "bitcoin"), ("BBB", "ether")])
    code, out, root, _ = go(tmp_path)
    assert code == 0
    assert [r["ticker"] for r in load(out / "data" / "crypto.json")["funds"]] == ["AAA", "BBB"]
    monday = datetime(2026, 12, 7, 20, 0, tzinfo=NY)
    code, _, _, _ = go(tmp_path, clock=SeqClock(monday),
                       fake=Fake(world(date(2026, 12, 7)), fail={"AAA"}),
                       root=root, cache=tmp_path / "cache", out=out)
    assert code == 0
    aaa = load(out / "data" / "tickers" / "AAA.json")
    assert aaa["as_of"] == "2026-12-04" and aaa["panels"]["compare"]["ret_1m"] is not None
    file = load(out / "data" / "crypto.json")
    assert file["as_of"] == "2026-12-07"
    assert [r["ticker"] for r in file["funds"]] == ["BBB"]
    assert "AAA" not in json.dumps(file)


def test_the_funds_file_is_checked_with_the_other_public_files(copy_of_site):
    out, root = copy_of_site
    assert check_public_output(out, root, BLOCKED, LEVELS) == []
    plant(out / "data" / "crypto.json", note="see ZZBLK today")
    assert check_public_output(out, root, BLOCKED, LEVELS) == [BLOCKED_NAMED_MESSAGE]
    plant(out / "data" / "crypto.json", note="Sell now")
    one_message(out, root, "crypto.json")
    plant(out / "data" / "crypto.json", note="fine", price=12.5)
    one_message(out, root, "crypto.json")
