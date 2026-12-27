"""Tests for local mode: the loopback-only server that serves any ticker on request.

Offline: fake price fetchers, a fake fundamentals fetcher, a fixed clock, a temporary copy of
config/ as the root and a temporary cache folder. Only the in-process test client is used; no
server is started and nothing is written into the repository.
"""

import json
import re
import shutil
import textwrap
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import build as build_mod
import weekly
from build import Fetchers
from core.data.cache import write_json
from core.data import fundamentals as fnd
from core.data.fundamentals import fundamentals_path, load_fundamentals
from local import server
from local.server import HOST, PORT, PRIVATE_ENV, create_app, load_private
from panels import PANEL_IDS

REPO = Path(__file__).resolve().parent.parent
NY = ZoneInfo("America/New_York")
BASE = "http://127.0.0.1:8791"
TUE = datetime(2026, 12, 8, 11, 0, tzinfo=NY)       # a bar dated this day is not final at 11:00
MON = pd.Timestamp("2026-12-07")                    # the last completed session at TUE
UNIVERSE = ("ticker,name,kind\nSPY,Fund One,etf\nQQQ,Fund Two,etf\nAAA,Alpha Co,stock\n"
            "ETF1,Fund Three,etf\nZZBLK,Blocked Co,stock\n")
ROUTES = ["/", "/static/app.js", "/data/index.json", "/data/tickers/zzqq.json",
          "/data/scorecard.json", "/data/calendar.json"]
DEMO = '''
    from panels import Panel
    PANEL = Panel(id="{pid}", title="Demo", order=90, needs=(),
                  compute=lambda ctx: {{"x": 1}},
                  template='<section data-panel="{pid}" class="panel"></section>')
'''


# ---- made-up world ---------------------------------------------------------------------

def _series(seed, idx):
    r = np.random.default_rng(seed).normal(0.0003, 0.01, len(idx))
    return pd.Series(100.0 * np.cumprod(1.0 + r), index=idx, name="close")


def _world():
    idx = pd.bdate_range("2025-01-01", "2026-12-08")        # includes a bar dated TUE itself
    return {name: _series(seed, idx) for seed, name in
            enumerate(["SPY", "QQQ", "AAA", "ZZQQ", "ZZBLK", "ETF1", "ZZETF", "ZZ-B"], start=21)}


WORLD = _world()
# the same world with a made-up Treasury fund (the rates proxy); only the tests about it use this
WORLD_RATES = {**WORLD, "IEF": _series(31, WORLD["SPY"].index)}
# and with a made-up bitcoin fund (the bitcoin measure); only the tests about it use this
WORLD_CRYPTO = {**WORLD, "IBIT": _series(32, WORLD["SPY"].index)}


def _si_rows():
    def row(sym, dtc):
        return dict(symbol=sym, name="Some Co", market="NYSE", short=2_000_000, adv=2_000_000,
                    dtc=float(dtc), change=0.0, settlement="2026-11-13")
    return [row(f"S{i}", i) for i in range(1, 101)]


def _dval(per_share):
    return dict(per_share=per_share, growth=0.05, discount=0.09, fcf_base=100.0, shares=10.0,
                shares_source="info", normalized=False)


def record(ticker, kind="stock"):
    """A made-up fundamentals record, shaped like the weekly job's."""
    extra = {"dividends_12m": 2.0, "expense_ratio_pct": None, "total_assets": None,
             "next_earnings": "2026-12-20", "ex_dividend": "2026-12-12", "last_split": None,
             "ex_dividends": [], "splits": [], "earnings_dates": []}
    if kind == "etf":
        return {"ticker": ticker, "kind": "etf", "fetched": "2026-12-04", "errors": {},
                "extra": extra}
    return {"ticker": ticker, "kind": "stock", "fetched": "2026-12-04", "fund_ticker": ticker,
            "fx": 1.0, "fin_ccy": "USD", "base": _dval(100.0), "bull": _dval(150.0),
            "bear": _dval(50.0),
            "meta": {"method": "standard", "confidence": "high", "candidate_ok": True,
                     "reason": "made up"},
            "roic": {"roic": 0.12, "wacc": 0.09, "creates_value": True},
            "piotroski": [7, 9, {}], "leverage": {"de": 0.5, "coverage": 9.0, "flags": []},
            "errors": {}, "extra": extra}


def old_record(ticker, kind="stock"):
    """A record cached before the history lists existed: record() without those three keys."""
    rec = record(ticker, kind)
    for key in ("ex_dividends", "splits", "earnings_dates"):
        del rec["extra"][key]
    return rec


class Rec:
    """Fake fetchers that record every call. `fail_first` names tickers whose first price fetch
    fails; `fund_seq` is a list of what the next fundamentals fetches return (an exception is
    raised); `si_extra` adds short-interest rows."""

    def __init__(self, fail=(), fund_raises=False, fund_record=None, fail_first=(),
                 fund_seq=None, si_extra=(), world=None):
        self.world = WORLD if world is None else world
        self.fail, self.fund_raises, self.fund_record = set(fail), fund_raises, fund_record
        self.fail_first, self.fund_seq, self.si_extra = set(fail_first), fund_seq, list(si_extra)
        self.closes_calls: list[str] = []
        self.fund_calls: list[tuple[str, str]] = []

    def closes(self, ticker):
        self.closes_calls.append(ticker)
        if ticker in self.fail or ticker not in self.world:
            raise RuntimeError("no data for " + ticker)
        if ticker in self.fail_first and self.closes_calls.count(ticker) == 1:
            raise RuntimeError("transient failure for " + ticker)
        return self.world[ticker].copy()

    def short_interest(self, today):
        return _si_rows() + self.si_extra, date(2026, 11, 13)

    def fund(self, ticker, kind):
        self.fund_calls.append((ticker, kind))
        if self.fund_seq is not None:
            item = self.fund_seq[min(len(self.fund_calls), len(self.fund_seq)) - 1]
            if isinstance(item, Exception):
                raise item
            return item
        if self.fund_raises:
            raise RuntimeError("fundamentals down")
        return self.fund_record if self.fund_record is not None else record(ticker, kind)

    def fetchers(self):
        return Fetchers(closes=self.closes, short_interest=self.short_interest)


class Clock:
    """A clock the test can advance."""

    def __init__(self, t=TUE):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


def error_only_record(ticker):
    """What a source outage gives: no data, only errors."""
    return {"ticker": ticker, "kind": "stock", "fetched": "2026-12-08", "fund_ticker": ticker,
            "fx": None, "fin_ccy": None, "base": None, "bull": None, "bear": None, "meta": None,
            "roic": None, "piotroski": None, "leverage": None, "errors": {"info": "Timeout"},
            "extra": dict.fromkeys(["dividends_12m", "expense_ratio_pct", "total_assets",
                                    "next_earnings", "ex_dividend", "last_split"])}


def make_root(base: Path) -> Path:
    root = base / "root"
    shutil.copytree(REPO / "config", root / "config")
    (root / "config" / "universe.csv").write_text(UNIVERSE, encoding="utf-8")
    return root


def make_private(base: Path, blocked=("zzblk",), panel_id="private_demo", settings=None) -> Path:
    d = base / "private"
    (d / "panels").mkdir(parents=True)
    text = settings if settings is not None else json.dumps({"blocked": list(blocked)})
    (d / "settings.json").write_text(text, encoding="utf-8")
    if panel_id:
        (d / "panels" / "demo.py").write_text(textwrap.dedent(DEMO.format(pid=panel_id)),
                                              encoding="utf-8")
    return d


class Env:
    def __init__(self, base: Path, private=None, rec=None, root=None, clock=lambda: TUE,
                 **kwargs):
        self.base = base
        self.rec = rec or Rec()
        self.root = root or make_root(base)
        self.cache = base / "cache"
        self.app = create_app(self.cache, private, self.rec.fetchers(), clock, root=self.root,
                              fetch_fund=self.rec.fund, **kwargs)
        self.client = TestClient(self.app, base_url=BASE)

    def files(self, folder: Path) -> list[str]:
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) \
            if folder.is_dir() else []


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path, make_private(tmp_path))


@pytest.fixture
def client(env):
    return env.client


def ticker(client, t):
    return client.get(f"/data/tickers/{t}.json")


# ---- tickers ----------------------------------------------------------------------------

def test_any_ticker_shows_price(client):
    r = ticker(client, "zzqq")                          # not in the universe, lower case
    assert r.status_code == 200
    body = r.json()
    assert body["ticker"] == "ZZQQ" and body["name"] == "ZZQQ" and body["kind"] == "stock"
    assert body["mode"] == "local" and body["ok"] is True and "price" in body


def test_price_is_the_last_completed_close(client):
    assert WORLD["ZZQQ"].index[-1] == pd.Timestamp("2026-12-08")      # the fake has today's bar
    body = ticker(client, "ZZQQ").json()
    assert body["price"] == float(WORLD["ZZQQ"].loc[MON])
    assert body["price"] != float(WORLD["ZZQQ"].iloc[-1])
    assert body["as_of"] == "2026-12-07"
    assert body["return_dates"][-1] == "2026-12-07"


def test_price_cache_holds_completed_sessions_only(env):
    ticker(env.client, "ZZQQ")
    cached = pd.read_csv(env.cache / "ZZQQ.csv")
    assert cached["date"].iloc[-1] == "2026-12-07"


def test_after_the_close_today_counts(tmp_path):
    late = Env(tmp_path, clock=lambda: datetime(2026, 12, 8, 17, 0, tzinfo=NY))
    body = ticker(late.client, "ZZQQ").json()
    assert body["as_of"] == "2026-12-08"
    assert body["price"] == float(WORLD["ZZQQ"].iloc[-1])


COIN = _series(33, pd.date_range("2025-01-01", "2026-12-31"))       # a bar for every day
RUNNING = 1.0                                       # the price of a coin's day that is not over


class CoinRec(Rec):
    """Rec with a made-up coin, ZZC-USD (and ZZC-EUR). A coin's day ends at midnight UTC, so its
    last bar is the one of the clock's UTC day and is still moving."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    def closes(self, ticker):
        if not ticker.startswith("ZZC-"):
            return super().closes(ticker)
        self.closes_calls.append(ticker)
        s = COIN.loc[:pd.Timestamp(self.clock().astimezone(ZoneInfo("UTC")).date())].copy()
        s.iloc[-1] = RUNNING
        return s


@pytest.mark.parametrize("clock,as_of", [
    (datetime(2026, 12, 8, 11, 0, tzinfo=NY), "2026-12-07"),
    (datetime(2026, 12, 8, 17, 0, tzinfo=NY), "2026-12-07"),        # the exchange is closed
    (datetime(2026, 12, 8, 18, 59, tzinfo=NY), "2026-12-07"),
    (datetime(2026, 12, 8, 19, 0, tzinfo=NY), "2026-12-08"),        # midnight UTC in winter
    (datetime(2026, 12, 8, 23, 59, tzinfo=NY), "2026-12-08"),
    (datetime(2026, 7, 7, 19, 59, tzinfo=NY), "2026-07-06"),
    (datetime(2026, 7, 7, 20, 0, tzinfo=NY), "2026-07-07"),         # and in summer
], ids=lambda x: x if isinstance(x, str) else f"{x:%b-%H%M}")
def test_a_coins_day_counts_once_it_is_over(tmp_path, clock, as_of):
    e = Env(tmp_path, rec=CoinRec(lambda: clock), clock=lambda: clock)
    body = ticker(e.client, "ZZC-USD").json()
    assert (body["as_of"], body["price"]) == (as_of, float(COIN.loc[as_of]))
    assert body["return_dates"][-1] == as_of
    assert pd.read_csv(e.cache / "ZZC-USD.csv")["date"].iloc[-1] == as_of


@pytest.mark.parametrize("coin", ["ZZC-USD", "ZZC-EUR"])
def test_a_coin_opened_before_its_day_is_over_is_loaded_again_after_it(tmp_path, coin):
    clock = Clock(datetime(2026, 12, 8, 17, 0, tzinfo=NY))
    e = Env(tmp_path, rec=CoinRec(clock), clock=clock)
    before = ticker(e.client, coin).json()
    clock.advance(2 * 3600)
    after = ticker(e.client, coin).json()
    assert RUNNING not in (before["price"], after["price"])
    assert (before["as_of"], after["as_of"]) == ("2026-12-07", "2026-12-08")


def test_a_share_class_is_not_taken_for_a_coin(tmp_path):
    late = Env(tmp_path, clock=lambda: datetime(2026, 12, 8, 17, 0, tzinfo=NY))
    body = ticker(late.client, "zz.b").json()
    assert body["as_of"] == "2026-12-08"
    assert body["price"] == float(WORLD["ZZ-B"].iloc[-1])


def test_panel_blocks_carry_price_levels_locally(client):
    body = ticker(client, "AAA").json()
    assert body["panels"]["compare"]["local"]["price"] == body["price"]


@pytest.mark.parametrize("bad", ["A;B", "A" * 40, "BRK.B.C", "A%20B", "%24%24", "A,B"])
def test_junk_400(client, bad):
    r = ticker(client, bad)
    assert r.status_code == 400
    assert r.json() == {"detail": "invalid ticker"}


def test_unreachable_prices_give_a_failed_payload_not_a_500(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"ZZQQ"}))
    r = ticker(e.client, "zzqq")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False and body["as_of"] is None and body["price"] is None
    assert body["ticker"] == "ZZQQ" and body["returns"] == []
    assert all(v is None for v in body["panels"].values())
    assert set(body["panels"]) == {p["id"] for p in e.client.get("/data/index.json").json()["panels"]}


def test_etf_kind_from_the_universe_and_from_the_etf_list(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "ETFS", [("ZZETF", "Made up fund")])
    e = Env(tmp_path)
    assert ticker(e.client, "etf1").json()["kind"] == "etf"          # in the universe as an ETF
    body = ticker(e.client, "zzetf").json()                         # only in the ETF list
    assert body["kind"] == "etf" and body["name"] == "ZZETF"
    assert ("ZZETF", "etf") in e.rec.fund_calls


# ---- blocked tickers ---------------------------------------------------------------------

def test_blocked_404_from_settings_json(env):
    r = ticker(env.client, "zzblk")
    assert r.status_code == 404 and r.json() == {"detail": "not available"}
    assert ticker(env.client, "ZZBLK").status_code == 404


def test_blocked_404_from_the_repo_file(tmp_path):
    root = make_root(tmp_path)
    (root / "config" / "blocked_tickers.txt").write_text("# none\nzzqq\n", encoding="utf-8")
    e = Env(tmp_path, root=root)
    r = ticker(e.client, "ZZQQ")
    assert r.status_code == 404 and r.json() == {"detail": "not available"}


def test_blocked_404_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKDASH_BLOCKED", "zzqq")
    e = Env(tmp_path)
    assert ticker(e.client, "zzqq").status_code == 404


def test_junk_and_blocked_never_reach_a_fetcher_or_the_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKDASH_BLOCKED", "zzenv")
    e = Env(tmp_path, make_private(tmp_path))
    for t in ["A;B", "A" * 40, "BRK.B.C", "zzblk", "ZZENV", "zzenv"]:
        ticker(e.client, t)
    assert e.rec.closes_calls == [] and e.rec.fund_calls == []
    assert e.files(e.cache) == []


def test_blocked_is_not_listed_in_the_index(client):
    listed = {t["ticker"] for t in client.get("/data/index.json").json()["tickers"]}
    assert "ZZBLK" not in listed and {"SPY", "QQQ", "AAA", "ETF1"} <= listed


def test_blocked_settings_are_canonicalised(tmp_path):
    d = make_private(tmp_path, blocked=(" zzqq ", "BRK.B"))
    blocked, _ = load_private(d, REPO)
    assert blocked == {"ZZQQ", "BRK-B"}


# ---- fundamentals fetched once -----------------------------------------------------------

def test_fundamentals_are_fetched_once_and_cached(env):
    first = ticker(env.client, "zzqq").json()
    assert env.rec.fund_calls == [("ZZQQ", "stock")]
    cached = fundamentals_path("ZZQQ", env.cache)
    assert cached.is_file()
    assert json.loads(cached.read_text(encoding="utf-8"))["ticker"] == "ZZQQ"
    second = ticker(env.client, "ZZQQ").json()
    assert env.rec.fund_calls == [("ZZQQ", "stock")]
    assert first["panels"]["fair_value"] is not None
    assert second["panels"]["fair_value"] == first["panels"]["fair_value"]


def test_cached_fundamentals_are_not_fetched_at_all(env):
    write_json(fundamentals_path("AAA", env.cache), record("AAA"))
    ticker(env.client, "AAA")
    assert env.rec.fund_calls == []


def test_old_local_record_is_refreshed_once(tmp_path):
    e = Env(tmp_path)
    write_json(fundamentals_path("AAA", e.cache), old_record("AAA"))
    ticker(e.client, "AAA")
    ticker(e.client, "AAA")
    assert e.rec.fund_calls == [("AAA", "stock")]
    assert fnd.has_history(load_fundamentals("AAA", e.cache))


def test_a_failed_refresh_keeps_the_old_file_and_still_serves(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_raises=True))
    path = fundamentals_path("AAA", e.cache)
    write_json(path, old_record("AAA"))
    before = path.read_bytes()
    body = ticker(e.client, "AAA").json()
    assert body["ok"] is True and body["panels"]["fair_value"] is not None
    assert path.read_bytes() == before
    ticker(e.client, "AAA")
    assert e.rec.fund_calls == [("AAA", "stock")]            # held for RETRY_AFTER


def test_local_refresh_carries_cached_history(tmp_path):
    fetched = record("AAA")
    fetched["extra"]["earnings_dates"] = None
    fetched["errors"] = {"earnings_dates": "x"}
    e = Env(tmp_path, rec=Rec(fund_record=fetched))
    cached = old_record("AAA")
    cached["extra"]["earnings_dates"] = ["2026-10-29"]       # still lacks "splits"
    write_json(fundamentals_path("AAA", e.cache), cached)
    ticker(e.client, "AAA")
    got = load_fundamentals("AAA", e.cache)
    assert got["extra"]["earnings_dates"] == ["2026-10-29"] and got["extra"]["splits"] == []
    assert got["errors"] == {"earnings_dates": "x"}


def dated(fetched, kind="stock", **extra):
    """record() of the day `fetched`, with the closes that a fetch sees."""
    rec = record("AAA", kind) | {"fetched": fetched, "price_marks": {"closes": {"2026-11-27": 100.0}, "splits": {}}}
    rec["extra"].update(extra)
    return rec


NEW = "2026-12-08"


def refreshed(tmp_path, old, **rec):
    """(the server, its record of AAA after two views) for a cached record `old`."""
    e = Env(tmp_path, rec=Rec(**rec))
    write_json(fundamentals_path("AAA", e.cache), old)
    for _ in range(2):
        body = ticker(e.client, "AAA").json()
        assert body["ok"] is True and body["panels"]["fair_value"] is not None
    return e, load_fundamentals("AAA", e.cache)


@pytest.mark.parametrize("fetched, asked", [
    ("2026-12-01", 1), ("2026-12-02", 0), ("2026-12-09", 0), ("2026-12-10", 1), ("2099-01-01", 1),
    ("last week", 1), (None, 1), (20261201, 1)])
def test_a_record_is_asked_for_again_after_a_week(tmp_path, fetched, asked):
    e, got = refreshed(tmp_path, dated(fetched), fund_record=dated(NEW, dividends_12m=3.0))
    assert e.rec.fund_calls == [("AAA", "stock")] * asked
    assert got["fetched"] == (NEW if asked else fetched)
    assert e.rec.closes_calls.count("AAA") == 1                 # no second price request


def test_a_refreshed_record_is_the_one_shown(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_record=dated(NEW, dividends_12m=4.0)))
    write_json(fundamentals_path("AAA", e.cache), dated("2026-11-01"))
    body = ticker(e.client, "AAA").json()
    assert body["panels"]["compare"]["yield"] == pytest.approx(4.0 / float(WORLD["AAA"].loc[MON]))


@pytest.mark.parametrize("change", [
    {"errors": {"dividends": "x"}}, {"price_marks": None}, {"base": None, "errors": {"dcf": "x"}},
    {"base": None}, {"ticker": "BBB"}, {"extra": {"dividends_12m": None}}, {"extra": {"shares": None}},
    {"extra": {"next_earnings": None}}, {"extra": {"ex_dividend": None}}, {"extra": {"shares": 100.0}}],
    ids=["a-new-failure", "no-closes", "no-fair-value", "no-fair-value-and-no-error", "another-ticker", "no-dividends", "no-share-count",
         "no-coming-report", "no-coming-ex-dividend-day", "half-way-through-a-split"])
def test_a_refresh_that_loses_something_leaves_the_old_record(tmp_path, change):
    old, new = dated("2026-11-01", shares=10.0), dated(NEW, shares=10.0)
    new["price_marks"]["splits"] = {"2026-12-04": 10.0}
    new = new | change | {"extra": new["extra"] | change.get("extra", {})}
    e, got = refreshed(tmp_path, old, fund_record=new)
    assert got == old and e.rec.fund_calls == [("AAA", "stock")]


def test_a_company_that_no_longer_has_a_fair_value_is_shown_so(tmp_path):
    """The free cash flow has turned negative: an answer, not a failure."""
    new = dated(NEW) | {"base": "negative_fcf", "bull": None, "bear": None, "roic": None}
    assert refreshed(tmp_path, dated("2026-11-01"), fund_record=new)[1] == new


def test_dates_that_have_passed_may_go_and_an_old_failure_may_stay(tmp_path):
    old = dated("2026-11-01", next_earnings="2026-11-20", ex_dividend="2026-11-12")
    old["errors"] = {"earnings_dates": "x"}
    new = dated(NEW, next_earnings=None, ex_dividend=None) | {"errors": {"earnings_dates": "y"}}
    assert refreshed(tmp_path, old, fund_record=new)[1] == new


def test_a_refused_or_failed_refresh_is_tried_again_the_next_day_only(tmp_path):
    clock = Clock()
    e = Env(tmp_path, clock=clock, rec=Rec(fund_seq=[RuntimeError("down"), dated(NEW, dividends_12m=None),
                                                     dated(NEW, dividends_12m=3.0)]))
    write_json(fundamentals_path("AAA", e.cache), dated("2026-11-01"))
    for hours, calls in ((0, 1), (1, 1), (24, 2), (1, 2), (24, 3), (24, 3)):
        clock.advance(hours * 3600)
        assert ticker(e.client, "AAA").json()["ok"] is True
        assert len(e.rec.fund_calls) == calls
    assert load_fundamentals("AAA", e.cache)["extra"]["dividends_12m"] == 3.0


def test_a_record_that_cannot_be_written_does_not_fail_the_ticker(tmp_path, monkeypatch):
    def refuse(path, obj):
        raise PermissionError("made-up refusal")

    old = dated("2026-11-01")
    write_json(fundamentals_path("AAA", tmp_path / "cache"), old)
    e = Env(tmp_path, rec=Rec(fund_record=dated(NEW)))
    monkeypatch.setattr(server, "write_json", refuse)
    for t in ("AAA", "ZZQQ"):                                   # with an old record and without one
        assert ticker(e.client, t).json()["ok"] is True
    assert load_fundamentals("AAA", e.cache) == old


def test_a_fund_is_asked_for_again_too(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_record=dated(NEW, "etf", dividends_12m=3.0) | {"ticker": "ETF1"}))
    write_json(fundamentals_path("ETF1", e.cache), dated("2026-11-01", "etf") | {"ticker": "ETF1"})
    ticker(e.client, "ETF1")
    assert load_fundamentals("ETF1", e.cache)["extra"]["dividends_12m"] == 3.0


def test_an_all_failed_etf_record_with_empty_history_lists_is_not_cached(tmp_path):
    bad = record("ETF1", "etf")
    bad["errors"] = {"info": "x"}
    bad["extra"] = {k: None for k in bad["extra"]}
    bad["extra"].update(ex_dividends=[], splits=[], earnings_dates=[])
    e = Env(tmp_path, rec=Rec(fund_record=bad))
    body = ticker(e.client, "ETF1").json()
    assert body["ok"] is True
    assert e.files(e.cache / "fundamentals") == []


def test_a_refresh_that_loses_the_dcf_is_rejected(tmp_path):
    lost = record("AAA")
    lost["base"], lost["errors"] = None, {"dcf": "x"}
    e = Env(tmp_path, rec=Rec(fund_record=lost))
    path = fundamentals_path("AAA", e.cache)
    write_json(path, old_record("AAA"))
    before = path.read_bytes()
    assert ticker(e.client, "AAA").status_code == 200
    assert path.read_bytes() == before


def test_a_refresh_that_fails_the_weekly_check_is_rejected(tmp_path):
    lost = record("AAA")
    lost["roic"], lost["errors"] = None, {"roic": "x"}       # base kept, but roic lost
    e = Env(tmp_path, rec=Rec(fund_record=lost))
    path = fundamentals_path("AAA", e.cache)
    write_json(path, old_record("AAA"))
    before = path.read_bytes()
    ticker(e.client, "AAA")
    assert path.read_bytes() == before


def test_a_failing_fundamentals_fetch_gives_a_null_block_and_no_cache_file(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_raises=True))
    r = ticker(e.client, "zzqq")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["panels"]["fair_value"] is None
    assert not fundamentals_path("ZZQQ", e.cache).exists()
    assert e.files(e.cache / "fundamentals") == []


def test_a_record_for_another_ticker_is_not_cached(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_record=record("AAA")))
    assert ticker(e.client, "zzqq").status_code == 200
    assert e.files(e.cache / "fundamentals") == []


class FundPage:
    """The price library's object for a made-up fund: four dividends in the last year, empty
    statements and no earnings dates."""
    info = {"quoteType": "ETF", "totalAssets": 5e9, "netExpenseRatio": 0.1}
    cashflow = financials = balance_sheet = pd.DataFrame()
    calendar = {}
    splits = pd.Series(dtype=float, index=pd.DatetimeIndex([]))

    def __init__(self, symbol):
        days = [pd.Timestamp(date.today() - timedelta(days=n)) for n in (300, 210, 120, 30)]
        self.dividends = pd.Series([0.5] * 4, index=pd.DatetimeIndex(days))

    def get_earnings_dates(self, limit):
        return None


class NoAnswerPage(FundPage):
    """The same fund when the source answers a request for statements with an empty list instead of
    a list of empty rows: the library then hands on tables without date columns, as it does when a
    request failed."""
    cashflow = financials = balance_sheet = pd.DataFrame()


class UnreadPage(FundPage):
    """The same, but the information page could not be read: the library gives an empty one."""
    info = {}


def page_env(tmp_path, page, **kwargs):
    """An Env whose fundamentals are the project's own fetch from the made-up `page`."""
    rec = Rec()

    def fund(t, kind):
        rec.fund_calls.append((t, kind))
        return fnd.fetch_fundamentals(t, kind, ticker_factory=page) | {"fetched": "2026-12-08"}

    rec.fund = fund
    return Env(tmp_path, rec=rec, **kwargs)


def test_a_listed_fund_shows_its_yield(tmp_path):
    body = ticker(page_env(tmp_path, FundPage).client, "ETF1").json()
    assert body["kind"] == "etf"
    assert body["panels"]["compare"]["yield"] == pytest.approx(2.0 / body["price"])


@pytest.mark.parametrize("page", [FundPage, NoAnswerPage])
def test_a_fund_outside_the_list_shows_its_yield_and_is_fetched_once(tmp_path, page):
    clock = Clock()
    e = page_env(tmp_path, page, clock=clock)
    body = ticker(e.client, "ZZQQ").json()
    assert body["panels"]["compare"]["yield"] == pytest.approx(2.0 / body["price"])
    assert len(load_fundamentals("ZZQQ", e.cache)["extra"]["ex_dividends"]) == 4
    clock.advance(61)
    ticker(e.client, "ZZQQ")
    assert e.rec.fund_calls == [("ZZQQ", "stock")]


def test_a_record_the_weekly_job_saved_for_a_fund_outside_the_list_is_shown(tmp_path):
    e = page_env(tmp_path, FundPage)
    code = weekly.main(["--cache", str(e.cache), "--tickers", "ZZQQ",
                        "--universe", str(e.root / "config" / "universe.csv")],
                       fetch=e.rec.fund, refresh=lambda *a, **k: True, sleep=lambda s: None, env={})
    assert code == 0
    body = ticker(e.client, "ZZQQ").json()
    assert body["panels"]["compare"]["yield"] == pytest.approx(2.0 / body["price"])
    assert e.rec.fund_calls == [("ZZQQ", "stock")]            # the weekly job's own fetch


def test_a_stock_with_no_answer_for_its_statements_is_not_cached(tmp_path):
    class Page(NoAnswerPage):
        info = {"quoteType": "EQUITY"}

    e = page_env(tmp_path, Page)
    assert ticker(e.client, "ZZQQ").json()["ok"] is True
    assert e.files(e.cache / "fundamentals") == []


def test_no_statements_and_no_earnings_dates_from_an_unread_page_are_not_cached(tmp_path):
    """Nothing says that this is a fund, so it may be a stock whose requests failed: caching it
    would leave the stock without its fair value for good."""
    clock = Clock()
    e = page_env(tmp_path, UnreadPage, clock=clock)
    assert ticker(e.client, "ZZQQ").json()["ok"] is True
    assert e.files(e.cache / "fundamentals") == []
    clock.advance(61)
    ticker(e.client, "ZZQQ")
    assert len(e.rec.fund_calls) == 2


# ---- the host and the headers ------------------------------------------------------------

@pytest.mark.parametrize("host", ["localhost:8791", "127.0.0.1:8791", "localhost", "127.0.0.1:1"])
def test_loopback_hosts_are_served(env, host):
    assert env.client.get("/data/calendar.json", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8791", "127.0.0.1.evil.example",
                                  "0.0.0.0:8791", "192.168.1.5:8791"])
def test_other_hosts_get_400(env, host):
    r = env.client.get("/data/tickers/zzqq.json", headers={"host": host})
    assert r.status_code == 400
    assert env.rec.closes_calls == []


def test_no_cors_headers(env):
    for path in ROUTES + ["/nope", "/static/nope.js"]:
        r = env.client.get(path, headers={"origin": "http://evil.example"})
        assert not [h for h in r.headers if h.lower().startswith("access-control-")], path
    r = env.client.options("/data/index.json", headers={
        "origin": "http://evil.example", "access-control-request-method": "GET"})
    assert not [h for h in r.headers if h.lower().startswith("access-control-")]


# ---- static files ------------------------------------------------------------------------

def test_static_js_and_css(client):
    js = client.get("/static/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert js.content == (REPO / "site" / "static" / "app.js").read_bytes()
    css = client.get("/static/style.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")


def test_static_layout_script(client):
    js = client.get("/static/layout.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert js.content == (REPO / "site" / "static" / "layout.js").read_bytes()


def test_local_page_cannot_be_installed(client):
    page = client.get("/").text
    for word in ('rel="manifest"', "theme-color", "apple-touch-icon", 'rel="icon"'):
        assert word not in page, word
    for path in ("/sw.js", "/manifest.webmanifest", "/static/icons/icon-192.png",
                 "/static/icons/apple-touch-icon.png", "/icons/icon-512.png"):
        assert client.get(path, follow_redirects=False).status_code == 404, path


@pytest.mark.parametrize("path", ["/static/..%2Fbuild.py", "/static/%2e%2e/build.py",
                                  "/static/app.js.map", "/static/nope.js", "/static/style.css/",
                                  "/static/", "/static", "/static/..%5Cbuild.py", "/static/..%5C..%5Cbuild.py",
                                  "/static/..%5C..%5Cpanels%5C__init__.py",
                                  "/static/app.js%00.txt", "/static/templates/index.html.j2",
                                  "/static/.hidden.js", "/static/a%20b.js"])
def test_static_refuses_everything_else(client, path):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 404
    assert b"import" not in r.content and b"def " not in r.content


# ---- only GET ----------------------------------------------------------------------------

def test_only_get(env):
    assert all(r.methods <= {"GET", "HEAD"} for r in env.app.routes if hasattr(r, "methods"))
    for path in ROUTES:
        for method in ("post", "put", "delete", "patch"):
            r = getattr(env.client, method)(path)
            assert r.status_code == 405, (method, path)
    assert env.rec.closes_calls == [] and env.files(env.cache) == []


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_interactive_docs_are_off(client, path):
    assert client.get(path).status_code == 404


# ---- the page and the data files ---------------------------------------------------------

def test_private_panel_on_page(env):
    page = env.client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert 'data-panel="private_demo"' in page.text
    assert 'data-mode="local"' in page.text
    for pid in PANEL_IDS:
        assert f'data-panel="{pid}"' in page.text
    assert page.text == build_mod.render_page(
        build_mod.load_panels([env.base / "private" / "panels"]), "local")


def test_page_without_a_private_folder_has_only_the_public_panels(tmp_path):
    e = Env(tmp_path, None)
    assert "private_" not in e.client.get("/").text


def test_index_has_the_builds_keys_and_lists_private_panels(env):
    idx = env.client.get("/data/index.json").json()
    assert idx["mode"] == "local" and idx["schema"] == 1
    assert idx["as_of"] == "2026-12-07"
    assert [p["id"] for p in idx["panels"]] == PANEL_IDS + ["private_demo"]
    assert all(t["ok"] is True and t["as_of"] is None for t in idx["tickers"])
    shaped = build_mod.index_payload(TUE, None, "local", [], [{"ticker": "X", "name": "X", "kind": "stock"}], [])
    assert list(idx) == list(shaped) and set(idx["tickers"][0]) == set(shaped["tickers"][0])
    assert env.rec.closes_calls == ["SPY", "IEF", "IBIT"]   # no price fetch for any listed ticker


def test_a_stale_benchmark_is_named_in_the_local_index(tmp_path):
    first = Env(tmp_path)
    assert first.client.get("/data/index.json").json()["as_of"] == "2026-12-07"   # caches SPY
    assert (tmp_path / "cache" / "SPY.csv").is_file()
    second = Env(tmp_path, rec=Rec(fail={"SPY"}), root=first.root)
    idx = second.client.get("/data/index.json").json()
    assert idx["warnings"].count(build_mod.BENCHMARK_STALE_WARNING) == 1
    assert ticker(second.client, "AAA").json()["ok"] is True


def test_local_payload_and_index_match_the_build(tmp_path):
    """The server and the build use the same functions, so one ticker's file and the index keys
    cannot drift apart."""
    e = Env(tmp_path)
    write_json(fundamentals_path("AAA", e.cache), record("AAA"))
    served = ticker(e.client, "AAA").json()
    idx = e.client.get("/data/index.json").json()

    out, cache = tmp_path / "out", tmp_path / "build_cache"
    write_json(fundamentals_path("AAA", cache), record("AAA"))
    code = build_mod.build("local", out, cache, e.root, lambda: TUE, fetchers=Rec().fetchers(),
                           tickers=["AAA"], env={})
    assert code == 0
    built = json.loads((out / "data" / "tickers" / "AAA.json").read_text(encoding="utf-8"))
    assert served == built
    assert set(served["chart"]) == {"cone", "brackets", "events", "typical_earnings_move"}
    built_idx = json.loads((out / "data" / "index.json").read_text(encoding="utf-8"))
    assert set(idx) == set(built_idx)
    assert {k: idx[k] for k in ("as_of", "mode", "model_version", "schema", "panels")} == \
        {k: built_idx[k] for k in ("as_of", "mode", "model_version", "schema", "panels")}


def test_scorecard_and_calendar_on_a_root_without_a_log(env):
    card = env.client.get("/data/scorecard.json")
    assert card.status_code == 200
    body = card.json()
    assert body["first_forecast_date"] is None and body["as_of"] == "2026-12-07"
    assert body["ungraded_matured"] == 0
    assert set(body["horizons"]) == {"5", "21"} and body["horizons"]["5"]["n_dates"] == 0
    cal = env.client.get("/data/calendar.json")
    assert cal.status_code == 200
    today = date(2026, 12, 8)
    assert set(cal.json()) == set(build_mod.calendar_payload(env.root, today, []))
    assert cal.json()["as_of"] == "2026-12-08"
    assert isinstance(cal.json()["events"], list)
    assert cal.json()["sessions_ahead"][0] == "2026-12-08"


RADAR_EMPTY = {"as_of": "2026-12-07", "tickers": 0, "outside68": 0, "outside95": 0, "moves": [],
               "conditions": [], "earnings": [], "ex_dividends": []}


def all_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from all_keys(v)


def test_radar_file_is_the_empty_shape_for_the_sessions_as_of(env):
    assert env.client.get("/data/index.json").status_code == 200      # the session is prepared
    before = (list(env.rec.closes_calls), list(env.rec.fund_calls), env.files(env.cache))
    r = env.client.get("/data/radar.json")
    assert r.status_code == 200
    assert r.json() == RADAR_EMPTY and list(r.json()) == list(RADAR_EMPTY)
    assert r.json() == build_mod.radar_payload(date(2026, 12, 7), {})
    assert (env.rec.closes_calls, env.rec.fund_calls, env.files(env.cache)) == before


def test_radar_file_makes_no_ticker_fetch_on_a_fresh_session(tmp_path):
    e = Env(tmp_path)
    assert e.client.get("/data/radar.json").json() == RADAR_EMPTY
    assert set(e.rec.closes_calls) <= {"SPY", "IEF", "IBIT"} and e.rec.fund_calls == []


def test_radar_file_without_spy_has_no_as_of(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"SPY"}))
    r = e.client.get("/data/radar.json")
    assert r.status_code == 200 and r.json() == dict(RADAR_EMPTY, as_of=None)


def test_radar_file_answers_only_get_and_sends_no_cors_headers(env):
    for method in ("post", "put", "delete", "patch"):
        assert getattr(env.client, method)("/data/radar.json").status_code == 405
    r = env.client.get("/data/radar.json", headers={"origin": "http://evil.example"})
    assert not [h for h in r.headers if h.lower().startswith("access-control-")]


def test_market_file_is_the_empty_table_and_makes_no_ticker_fetch(tmp_path):
    e = Env(tmp_path)
    r = e.client.get("/data/market.json")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"as_of": "2026-12-07", "left_out": [], "fields": list(build_mod.MARKET_FIELDS),
                        "rows": [], "local": {"price": [], "value": []}}
    assert set(e.rec.closes_calls) <= {"SPY", "IEF", "IBIT"} and e.rec.fund_calls == []
    for method in ("post", "put", "delete", "patch"):
        assert getattr(e.client, method)("/data/market.json").status_code == 405
    down = Env(tmp_path / "down", rec=Rec(fail={"SPY"}))
    r = down.client.get("/data/market.json")
    assert r.status_code == 200 and r.json()["as_of"] is None and r.json()["rows"] == []


def test_a_ticker_file_has_a_radar_block_without_a_price_level(client):
    body = ticker(client, "AAA").json()
    block = body["panels"]["radar"]
    assert block["move"] is not None and block["move"]["outside"] in (0, 68, 95)
    assert not {"local", "price"} & set(all_keys(block))
    json.dumps(block, allow_nan=False)


def test_a_ticker_file_has_a_rates_block_without_a_price_level(tmp_path):
    e = Env(tmp_path, rec=Rec(world=WORLD_RATES))
    block = ticker(e.client, "AAA").json()["panels"]["rates"]
    assert block["role"] == "ticker" and block["proxy"] == "IEF" and block["reason"] == ""
    assert block["fit"] is not None and isinstance(block["fit"]["beta_market"], float)
    assert not {"local", "price"} & set(all_keys(block))
    json.dumps(block, allow_nan=False)


def test_the_rates_proxy_is_fetched_once_per_session_not_once_per_ticker(tmp_path):
    e = Env(tmp_path, rec=Rec(world=WORLD_RATES))
    for t in ("AAA", "QQQ", "ZZQQ", "ETF1"):
        assert ticker(e.client, t).json()["panels"]["rates"]["fit"] is not None, t
    assert e.client.get("/data/index.json").status_code == 200
    assert e.client.get("/data/radar.json").status_code == 200
    assert e.rec.closes_calls.count("IEF") == 1 and e.rec.closes_calls.count("SPY") == 1
    assert ticker(e.client, "IEF").json()["panels"]["rates"]["role"] == "proxy"
    assert e.rec.closes_calls.count("IEF") == 1               # asking for the fund itself adds none


def test_without_the_rates_proxy_a_ticker_file_still_answers(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"IEF"}, world=WORLD_RATES))
    body = ticker(e.client, "AAA").json()
    assert body["ok"] is True
    assert body["panels"]["rates"]["fit"] is None
    assert body["panels"]["rates"]["reason"] == "rates measure unavailable"


def test_a_ticker_file_has_a_crypto_block_without_a_price_level(tmp_path):
    e = Env(tmp_path, rec=Rec(world=WORLD_CRYPTO))
    block = ticker(e.client, "AAA").json()["panels"]["crypto"]
    assert block["role"] == "ticker" and block["proxy"] == "IBIT" and block["reason"] == ""
    assert block["fit"] is not None and isinstance(block["fit"]["beta_market"], float)
    assert not {"local", "price"} & set(all_keys(block))
    json.dumps(block, allow_nan=False)


def test_the_bitcoin_measure_is_fetched_once_per_session_not_once_per_ticker(tmp_path):
    e = Env(tmp_path, rec=Rec(world=WORLD_CRYPTO))
    for t in ("AAA", "QQQ", "ZZQQ", "ETF1"):
        assert ticker(e.client, t).json()["panels"]["crypto"]["fit"] is not None, t
    assert e.client.get("/data/index.json").status_code == 200
    assert e.client.get("/data/radar.json").status_code == 200
    assert e.rec.closes_calls.count("IBIT") == 1 and e.rec.closes_calls.count("SPY") == 1
    assert ticker(e.client, "IBIT").json()["panels"]["crypto"]["role"] == "proxy"
    assert e.rec.closes_calls.count("IBIT") == 1              # asking for the fund itself adds none


def test_without_the_bitcoin_measure_a_ticker_file_still_answers(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"IBIT"}, world=WORLD_CRYPTO))
    body = ticker(e.client, "AAA").json()
    assert body["ok"] is True
    assert body["panels"]["crypto"]["fit"] is None
    assert body["panels"]["crypto"]["reason"] == "bitcoin measure unavailable"


LOG_COLUMNS = ["date", "ticker", "horizon", "sigma", "lo68", "hi68", "lo95", "hi95", "base_sigma",
               "base_lo68", "base_hi68", "base_lo95", "base_hi95", "fallback", "model_version"]


def log_line(*fields):
    return ",".join(fields) + "\n"


def test_the_scorecard_counts_matured_rows_without_a_grade_and_writes_no_grade(tmp_path):
    root = make_root(tmp_path)
    log = root / "forecasts" / "log"
    log.mkdir(parents=True)
    band = ("0.01", "-0.01", "0.01", "-0.02", "0.02") * 2 + ("0", "har-1")
    text = (log_line(*LOG_COLUMNS) + log_line("2026-11-30", "AAA", "5", *band)
            + log_line("2026-12-04", "AAA", "21", *band))
    (log / "2026-11.csv").write_text(text, encoding="utf-8", newline="")
    before = snapshot(root / "forecasts")
    e = Env(tmp_path, root=root)
    body = e.client.get("/data/scorecard.json").json()
    assert body["ungraded_matured"] == 1            # the 5-session row is past its outcome date
    assert snapshot(root / "forecasts") == before   # and local mode never writes a grade
    assert not (root / "forecasts" / "grades").exists()


def test_a_broken_calendar_file_gives_the_empty_shape(tmp_path):
    root = make_root(tmp_path)
    (root / "config" / "calendar.csv").write_text("not,a,calendar\n1,2,3\n", encoding="utf-8")
    e = Env(tmp_path, root=root)
    r = e.client.get("/data/calendar.json")
    assert r.status_code == 200
    assert r.json() == build_mod.calendar_payload(root, date(2026, 12, 8), [])
    assert r.json()["events"] == []
    warnings = e.client.get("/data/index.json").json()["warnings"]
    assert any("calendar failed" in w for w in warnings)


def test_without_spy_everything_still_answers(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"SPY"}))
    card = e.client.get("/data/scorecard.json")
    assert card.status_code == 200
    assert card.json() == build_mod.empty_scorecard(date(2026, 12, 8), None)
    body = ticker(e.client, "AAA")
    assert body.status_code == 200 and body.json()["ok"] is False
    idx = e.client.get("/data/index.json")
    assert idx.status_code == 200 and idx.json()["as_of"] is None
    assert any("SPY" in w for w in idx.json()["warnings"])


# ---- nothing is written to the forecast log ----------------------------------------------

def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()} if folder.is_dir() else {}


def hit_everything(client):
    for path in ROUTES + ["/data/tickers/aaa.json", "/data/tickers/zzblk.json",
                          "/data/tickers/A;B.json", "/static/style.css"]:
        client.get(path)
    client.post("/data/tickers/zzqq.json")


def test_no_log_written_when_there_is_none(env):
    hit_everything(env.client)
    assert not (env.root / "forecasts").exists()


def test_an_existing_log_is_left_byte_identical(tmp_path):
    root = make_root(tmp_path)
    log = root / "forecasts" / "log"
    log.mkdir(parents=True)
    (log / "2026-12.csv").write_bytes(b"date,ticker\r\n2026-12-04,AAA\r\n")
    before = snapshot(root / "forecasts")
    e = Env(tmp_path, root=root)
    hit_everything(e.client)
    assert snapshot(root / "forecasts") == before
    assert e.files(root / "forecasts") == ["log/2026-12.csv"]


def test_the_server_source_never_names_a_log_writer():
    src = Path(server.__file__).read_text(encoding="utf-8")
    for word in ("append_forecasts", "grade_matured", "append_csv_rows", "write_text(", "open("):
        assert word not in src, word


# ---- the private folder ------------------------------------------------------------------

def test_load_private_none():
    assert load_private(None, REPO) == (set(), [])


def test_private_dir_inside_repo_refused():
    with pytest.raises(ValueError):
        load_private(REPO / "private_stuff", REPO)
    with pytest.raises(ValueError):
        load_private(REPO / "tests", REPO)


def test_private_dir_that_is_the_repo_or_contains_it_refused():
    with pytest.raises(ValueError):
        load_private(REPO, REPO)
    with pytest.raises(ValueError):
        load_private(REPO.parent, REPO)
    with pytest.raises(ValueError):
        load_private(REPO / "tests" / ".." , REPO)          # resolved before comparing


def test_private_dir_refusal_applies_to_create_app_root_too(tmp_path):
    root = make_root(tmp_path)
    inside = root / "private"
    (inside / "panels").mkdir(parents=True)
    with pytest.raises(ValueError):
        create_app(tmp_path / "cache", inside, Rec().fetchers(), lambda: TUE, root=root,
                   fetch_fund=Rec().fund)
    with pytest.raises(ValueError):
        create_app(tmp_path / "cache", tmp_path, Rec().fetchers(), lambda: TUE, root=root,
                   fetch_fund=Rec().fund)


@pytest.fixture
def cased_repo(tmp_path):
    """A repository in Code/, on a disk where code/ is the same folder (a Mac's usual disk)."""
    repo = tmp_path / "Code" / "repo"
    (repo / "mine").mkdir(parents=True)
    if not (tmp_path / "code").exists():
        pytest.skip("this disk tells upper and lower case apart")
    return repo


@pytest.mark.parametrize("private, repo", [
    ("code/repo/mine", "Code/repo"), ("code/repo", "Code/repo"), ("code", "Code/repo"),
    ("Code/repo/mine", "code/repo")])
def test_private_dir_refused_when_a_path_is_typed_in_another_letter_case(
        cased_repo, tmp_path, private, repo):
    with pytest.raises(ValueError, match="outside the repository"):
        load_private(tmp_path / private, tmp_path / repo)


def test_letter_case_leaves_the_other_private_dirs_as_they_were(cased_repo, tmp_path):
    with pytest.raises(ValueError, match="outside the repository"):
        load_private(cased_repo / "mine", cased_repo)
    beside = make_private(tmp_path / "Code")
    for typed in (beside, tmp_path / "code" / "private"):
        blocked, panels = load_private(typed, cased_repo)
        assert blocked == {"ZZBLK"} and [p.id for p in panels] == ["private_demo"]


def test_private_dir_that_does_not_exist_refused(tmp_path):
    with pytest.raises(ValueError, match="private"):
        load_private(tmp_path / "nowhere", REPO)


@pytest.mark.parametrize("text", ["{not json", "[]", '{"blocked": "zzblk"}', '{"blocked": [1]}',
                                  '{"blocked": ["A;B"]}', ""])
def test_malformed_settings_raise_naming_the_file(tmp_path, text):
    d = make_private(tmp_path, settings=text)
    with pytest.raises(ValueError, match="settings.json"):
        load_private(d, REPO)
    with pytest.raises(ValueError, match="settings.json"):
        Env(tmp_path, d)


def test_a_bad_blocked_entry_error_does_not_carry_the_entry_text(tmp_path):
    d = make_private(tmp_path, settings='{"blocked": ["ZZSECRET;x"]}')
    with pytest.raises(ValueError) as e:
        load_private(d, REPO)
    assert "ZZSECRET" not in str(e.value) and "ZZSECRET" not in repr(e.value.args)
    assert e.value.__cause__ is None and e.value.__suppress_context__ is True


def test_a_missing_settings_file_means_nothing_blocked(tmp_path):
    d = make_private(tmp_path)
    (d / "settings.json").unlink()
    assert load_private(d, REPO)[0] == set()


def test_load_private_returns_only_private_panels(tmp_path):
    blocked, panels = load_private(make_private(tmp_path), REPO)
    assert blocked == {"ZZBLK"} and [p.id for p in panels] == ["private_demo"]


def test_private_panel_in_the_index_and_in_the_ticker_file(env):
    idx = env.client.get("/data/index.json").json()
    assert "private_demo" in [p["id"] for p in idx["panels"]]
    assert ticker(env.client, "aaa").json()["panels"]["private_demo"] == {"x": 1}


def test_private_panel_with_the_wrong_prefix_raises_at_start_up(tmp_path):
    d = make_private(tmp_path, panel_id="demo")
    with pytest.raises(ValueError, match="demo.py"):
        load_private(d, REPO)
    with pytest.raises(ValueError, match="demo.py"):
        Env(tmp_path, d)


# ---- main --------------------------------------------------------------------------------

def test_loopback_only(monkeypatch):
    seen = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    monkeypatch.delenv(PRIVATE_ENV, raising=False)
    server.main()
    assert seen["host"] == "127.0.0.1" == HOST and seen["port"] == 8791 == PORT
    assert set(seen) == {"app", "host", "port"}
    assert PRIVATE_ENV == "STOCKDASH_PRIVATE"


def test_main_reads_the_private_folder_from_the_environment(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(server, "create_app", lambda cache, private, *a, **k: calls.append(
        (cache, private)) or "app")
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: None)
    monkeypatch.setenv(PRIVATE_ENV, str(tmp_path))
    server.main()
    monkeypatch.delenv(PRIVATE_ENV)
    server.main()
    assert calls == [(REPO / "cache", tmp_path), (REPO / "cache", None)]


def test_the_source_cannot_bind_beyond_loopback():
    src = Path(server.__file__).read_text(encoding="utf-8")
    assert "0.0.0.0" not in src and "::" not in src
    assert re.findall(r"\bhost\s*=\s*([^,)\s]+)", src) == ["HOST"]
    assert "CORSMiddleware" not in src and "Access-Control" not in src
    assert HOST == "127.0.0.1"


# ---- static containment, retries, cross-site, odd files -----------------------------------

def static_env(tmp_path):
    """An app whose static folder is a temporary one: two good files, decoys the name pattern
    must refuse, and a file one level above it that a traversal would reach."""
    static = tmp_path / "site_static"
    static.mkdir()
    (static / "ok.js").write_bytes(b"// ok\n")
    (static / "ok.css").write_bytes(b"/* ok */\n")
    for decoy in ("x.map", "a b.js", ".hidden.js"):
        (static / decoy).write_text("DECOY\n", encoding="utf-8")
    (tmp_path / "secret.js").write_text("SECRET\n", encoding="utf-8")
    return Env(tmp_path, static_dir=static)


def test_static_serves_the_two_good_files_from_the_given_folder(tmp_path):
    e = static_env(tmp_path)
    js, css = e.client.get("/static/ok.js"), e.client.get("/static/ok.css")
    assert js.status_code == 200 and js.text == "// ok\n" and "javascript" in js.headers["content-type"]
    assert css.status_code == 200 and css.text == "/* ok */\n"


@pytest.mark.parametrize("path", ["/static/x.map", "/static/a%20b.js", "/static/.hidden.js"])
def test_static_decoys_that_exist_are_refused_by_the_name_pattern(tmp_path, path):
    r = static_env(tmp_path).client.get(path)
    assert r.status_code == 404 and "DECOY" not in r.text


@pytest.mark.parametrize("path", ["/static/..%5Csecret.js", "/static/..%5C..%5Cbuild.py",
                                  "/static/..%5C..%5Cpanels%5C__init__.py",
                                  "/static/%2e%2e%5Csecret.js", "/static/ok.js%00.css",
                                  "/static/..%2Fsecret.js", "/static/%2e%2e/secret.js"])
def test_static_traversal_is_refused(tmp_path, path):
    r = static_env(tmp_path).client.get(path)
    assert r.status_code == 404
    assert "SECRET" not in r.text and "import" not in r.text


def test_static_containment_check_alone_refuses_a_loose_name(tmp_path, monkeypatch):
    """Even if the name pattern let a backslash name through, the containment check refuses it."""
    monkeypatch.setattr(server, "_STATIC_NAME", re.compile(r"[^/]+\.(js)"))
    e = static_env(tmp_path)
    assert e.client.get("/static/..%5Csecret.js").status_code == 404
    assert e.client.get("/static/ok.js").status_code == 200


def test_a_failed_price_fetch_is_not_pinned(tmp_path):
    clock = Clock()
    e = Env(tmp_path, rec=Rec(fail_first={"ZZQQ"}), clock=clock)
    first = ticker(e.client, "zzqq")
    assert first.status_code == 200 and first.json()["ok"] is False
    assert e.rec.closes_calls.count("ZZQQ") == 1
    assert not (e.cache / "ZZQQ.csv").exists()
    clock.advance(10)
    assert ticker(e.client, "zzqq").json()["ok"] is False
    assert e.rec.closes_calls.count("ZZQQ") == 1                  # held back for 60 seconds
    clock.advance(51)                                              # 61 seconds after the first
    again = ticker(e.client, "zzqq").json()
    assert e.rec.closes_calls.count("ZZQQ") == 2
    assert again["ok"] is True and "price" in again and again["price"] is not None
    assert (e.cache / "ZZQQ.csv").is_file()
    assert ticker(e.client, "zzqq").json()["ok"] is True
    assert e.rec.closes_calls.count("ZZQQ") == 2                  # now memoised


@pytest.mark.parametrize("bad", ["error_only", "raises"])
def test_a_failed_fundamentals_fetch_is_not_pinned(tmp_path, bad):
    first = error_only_record("ZZQQ") if bad == "error_only" else RuntimeError("down")
    clock = Clock()
    rec = Rec(fund_seq=[first, record("ZZQQ")])
    e = Env(tmp_path, rec=rec, clock=clock)
    body = ticker(e.client, "zzqq").json()
    assert body["ok"] is True and body["panels"]["fair_value"] is None
    assert not fundamentals_path("ZZQQ", e.cache).exists()
    assert len(rec.fund_calls) == 1
    clock.advance(10)
    assert ticker(e.client, "zzqq").json()["panels"]["fair_value"] is None
    assert len(rec.fund_calls) == 1
    clock.advance(51)
    body = ticker(e.client, "zzqq").json()
    assert len(rec.fund_calls) == 2
    assert body["panels"]["fair_value"] is not None
    assert fundamentals_path("ZZQQ", e.cache).is_file()
    ticker(e.client, "zzqq")
    assert len(rec.fund_calls) == 2


def test_a_stock_record_with_no_data_and_errors_is_not_cached(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_record=error_only_record("ZZQQ")))
    assert ticker(e.client, "zzqq").json()["panels"]["fair_value"] is None
    assert e.files(e.cache / "fundamentals") == []


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/data/index.json",
                                  "/data/tickers/zzqq.json"])
@pytest.mark.parametrize("site", ["cross-site", "same-site", "bogus", ""])
def test_cross_site_requests_are_refused(env, path, site):
    r = env.client.get(path, headers={"sec-fetch-site": site})
    assert r.status_code == 403 and r.json() == {"detail": "cross-site request refused"}
    assert env.rec.closes_calls == [] and env.rec.fund_calls == []
    assert env.files(env.cache) == []


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_same_origin_and_direct_requests_are_served(env, site):
    for path in ("/", "/static/app.js", "/data/index.json", "/data/tickers/zzqq.json"):
        assert env.client.get(path, headers={"sec-fetch-site": site}).status_code == 200


def test_cross_site_refused_on_other_routes_too(env):
    for path in ("/data/scorecard.json", "/data/calendar.json", "/nope"):
        assert env.client.get(path, headers={"sec-fetch-site": "cross-site"}).status_code == 403


@pytest.mark.parametrize("content", [b"ticker,name,kind\n\xff\xfe,\x80\x81,etf\n",
                                     b"nothing,useful\n1,2\n", b"\xef\xbb\xbf", b""])
def test_a_malformed_universe_file_gives_an_empty_list_not_a_500(tmp_path, content):
    root = make_root(tmp_path)
    (root / "config" / "universe.csv").write_bytes(content)
    e = Env(tmp_path, root=root)
    idx = e.client.get("/data/index.json")
    assert idx.status_code == 200 and idx.json()["tickers"] == []
    body = ticker(e.client, "aaa")
    assert body.status_code == 200 and body.json()["ok"] is True
    assert body.json()["name"] == "AAA" and body.json()["kind"] == "stock"


def test_a_failed_ticker_prints_the_exception_type_only(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("secret text C:/some/where")
    monkeypatch.setattr(server, "ticker_payload", boom)
    e = Env(tmp_path)
    r = ticker(e.client, "zzqq")
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "secret" not in r.text
    err = capsys.readouterr().err
    assert err.strip().splitlines()[-1] == "ticker ZZQQ failed: RuntimeError"
    assert err.isascii() and "secret" not in err


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/data/index.json",
                                  "/data/scorecard.json", "/data/calendar.json",
                                  "/data/tickers/zzqq.json", "/no/such/path"])
def test_foreign_host_is_refused_on_every_route(env, path):
    r = env.client.get(path, headers={"host": "evil.example"})
    assert r.status_code == 400
    assert env.rec.closes_calls == [] and env.files(env.cache) == []


def test_spellings_of_one_ticker_give_one_payload_and_one_cache_file(tmp_path):
    e = Env(tmp_path)
    bodies = [ticker(e.client, s).json() for s in ("%20ZZ-B%20", "zz.b", "ZZ-B")]
    assert bodies[0]["ticker"] == "ZZ-B" and bodies[0]["ok"] is True
    assert bodies[0] == bodies[1] == bodies[2]
    assert sorted(p.name for p in e.cache.glob("*.csv")) == ["SPY.csv", "ZZ-B.csv"]
    assert e.rec.closes_calls.count("ZZ-B") == 1


def test_a_blocked_tickers_short_interest_row_reaches_no_response(tmp_path):
    row = dict(symbol="ZZBLK", name="Blocked Co", market="NYSE", short=2_000_000, adv=2_000_000,
               dtc=77.0, change=0.0, settlement="2026-11-13")
    e = Env(tmp_path, make_private(tmp_path), rec=Rec(si_extra=[row]))
    for path in ROUTES + ["/data/tickers/aaa.json", "/data/tickers/qqq.json"]:
        r = e.client.get(path)
        assert r.status_code == 200 and "ZZBLK" not in r.text, path
    # the cached source file stays whole; only responses are filtered
    assert "ZZBLK" in (e.cache / "short_interest.json").read_text(encoding="utf-8")
    assert ticker(e.client, "zzblk").status_code == 404


# ---- a slow fetch holds up only its own ticker -------------------------------------------

class Gate:
    """Makes the price fetch or the fundamentals fetch of the named tickers wait until `open`
    is set. Build it before Env, so that the app receives the wrapped functions."""

    def __init__(self, rec, closes=(), fund=()):
        self.entered, self.open = threading.Event(), threading.Event()
        inner_closes, inner_fund = rec.closes, rec.fund

        def closes_(t):
            if t in closes:
                self.entered.set()
                assert self.open.wait(10)
            return inner_closes(t)

        def fund_(t, kind):
            if t in fund:
                self.entered.set()
                assert self.open.wait(10)
            return inner_fund(t, kind)

        rec.closes, rec.fund = closes_, fund_


def get_in_thread(app, path):
    """GET path on a client of its own, in a thread: (thread, box); box["r"] is the response."""
    box = {}

    def run():
        box["r"] = TestClient(app, base_url=BASE).get(path)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th, box


def test_a_slow_price_fetch_does_not_hold_up_anything_else(tmp_path):
    rec = Rec()
    gate = Gate(rec, closes={"ZZQQ"})
    env = Env(tmp_path, rec=rec)
    assert env.client.get("/data/index.json").status_code == 200    # the shared inputs are ready
    slow, slow_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
    try:
        assert gate.entered.wait(10)
        for path in ("/data/tickers/AAA.json", "/data/index.json", "/data/scorecard.json",
                     "/data/calendar.json"):
            th, box = get_in_thread(env.app, path)
            th.join(10)
            assert not th.is_alive(), path + " waited for the slow ticker"
            assert box["r"].status_code == 200, path
        assert env.client.get("/data/tickers/AAA.json").json()["ok"] is True
    finally:
        gate.open.set()
    slow.join(10)
    assert not slow.is_alive() and slow_box["r"].json()["ok"] is True


def test_a_slow_fundamentals_fetch_does_not_hold_up_another_ticker(tmp_path):
    rec = Rec()
    gate = Gate(rec, fund={"AAA"})
    env = Env(tmp_path, rec=rec)
    env.client.get("/data/index.json")
    slow, slow_box = get_in_thread(env.app, "/data/tickers/AAA.json")
    try:
        assert gate.entered.wait(10)
        fast, fast_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
        fast.join(10)
        assert not fast.is_alive() and fast_box["r"].json()["ok"] is True
    finally:
        gate.open.set()
    slow.join(10)
    assert not slow.is_alive() and slow_box["r"].json()["ok"] is True


def test_two_requests_for_one_ticker_make_one_fetch(tmp_path):
    rec = Rec()
    gate = Gate(rec, closes={"ZZQQ"})
    env = Env(tmp_path, rec=rec)
    env.client.get("/data/index.json")
    a, a_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
    try:
        assert gate.entered.wait(10)
        b, b_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
        b.join(0.5)
        assert b.is_alive()                                          # the second waits its turn
    finally:
        gate.open.set()
    a.join(10)
    b.join(10)
    assert not a.is_alive() and not b.is_alive()
    assert a_box["r"].json()["ok"] is True and b_box["r"].json() == a_box["r"].json()
    assert rec.closes_calls.count("ZZQQ") == 1
    assert [c for c in rec.fund_calls if c[0] == "ZZQQ"] == [("ZZQQ", "stock")]


def test_a_failed_fetch_frees_the_waiting_request_and_is_not_repeated(tmp_path):
    rec = Rec(fail={"ZZQQ"})
    gate = Gate(rec, closes={"ZZQQ"})
    env = Env(tmp_path, rec=rec)
    env.client.get("/data/index.json")
    a, a_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
    try:
        assert gate.entered.wait(10)
        b, b_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
        b.join(0.5)
    finally:
        gate.open.set()
    a.join(10)
    b.join(10)
    assert not a.is_alive() and not b.is_alive()
    assert a_box["r"].status_code == 200 and a_box["r"].json()["ok"] is False
    assert b_box["r"].status_code == 200 and b_box["r"].json()["ok"] is False
    assert rec.closes_calls.count("ZZQQ") == 1                       # the second met the retry hold


def test_a_slow_request_survives_new_shared_inputs(tmp_path):
    clock = Clock(datetime(2026, 12, 8, 16, 29, tzinfo=NY))
    rec = Rec()
    gate = Gate(rec, closes={"ZZQQ"})
    env = Env(tmp_path, rec=rec, clock=clock)
    env.client.get("/data/index.json")
    slow, slow_box = get_in_thread(env.app, "/data/tickers/ZZQQ.json")
    try:
        assert gate.entered.wait(10)
        clock.advance(120)                                           # past 16:30: a new session key
        assert env.client.get("/data/index.json").status_code == 200
    finally:
        gate.open.set()
    slow.join(10)
    assert not slow.is_alive()
    assert slow_box["r"].status_code == 200 and slow_box["r"].json()["ok"] is True


# ---- the funds file: /data/crypto.json ---------------------------------------------------

FUNDS = [("ETF1", "bitcoin"), ("QQQ", "ether")]
CRYPTO_EMPTY = {"as_of": "2026-12-07", "proxy": "IBIT", "funds": []}


def crypto(client):
    return client.get("/data/crypto.json")


def test_funds_file_has_the_shape_of_the_builds_for_the_same_world(tmp_path):
    e = Env(tmp_path, crypto_funds=FUNDS)
    r = crypto(e.client)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    files = {t: ticker(e.client, t).json() for t, _coin in FUNDS}
    want = build_mod.crypto_payload(date(2026, 12, 7), files, FUNDS)
    assert [row["ticker"] for row in want["funds"]] == ["ETF1", "QQQ"]
    assert r.json() == want and list(r.json()) == ["as_of", "proxy", "funds"]
    assert [row["holds"] for row in r.json()["funds"]] == ["bitcoin", "ether"]
    assert not {"local", "price"} & set(all_keys(r.json()))
    json.dumps(r.json(), allow_nan=False)
    # the local ticker files carry price levels; the funds file reads none of them
    assert "local" in files["QQQ"]["panels"]["compare"] and "price" in files["QQQ"]


def test_funds_file_without_funds_in_the_world_is_the_empty_shape(tmp_path):
    e = Env(tmp_path)                                  # the six real funds; the made-up world has none
    r = crypto(e.client)
    assert r.status_code == 200 and r.json() == CRYPTO_EMPTY
    assert list(r.json()) == ["as_of", "proxy", "funds"]


def test_funds_are_built_once_per_session(tmp_path):
    e = Env(tmp_path, crypto_funds=FUNDS)
    first = crypto(e.client).json()
    assert len(first["funds"]) == 2
    seen = (list(e.rec.closes_calls), list(e.rec.fund_calls), e.files(e.cache))
    assert crypto(e.client).json() == first
    assert ticker(e.client, "ETF1").status_code == 200 and ticker(e.client, "QQQ").status_code == 200
    assert (e.rec.closes_calls, e.rec.fund_calls, e.files(e.cache)) == seen
    assert e.rec.closes_calls.count("ETF1") == 1 and e.rec.closes_calls.count("QQQ") == 1
    assert [c for c in e.rec.fund_calls if c[0] == "ETF1"] == [("ETF1", "etf")]


def test_a_fund_asked_for_before_is_not_fetched_again(tmp_path):
    e = Env(tmp_path, crypto_funds=FUNDS)
    ticker(e.client, "ETF1")
    before = (e.rec.closes_calls.count("ETF1"), e.rec.fund_calls.count(("ETF1", "etf")))
    assert [r["ticker"] for r in crypto(e.client).json()["funds"]] == ["ETF1", "QQQ"]
    assert (e.rec.closes_calls.count("ETF1"), e.rec.fund_calls.count(("ETF1", "etf"))) == before


def test_a_new_session_builds_the_funds_again(tmp_path):
    clock = Clock()
    e = Env(tmp_path, crypto_funds=FUNDS, clock=clock)
    assert crypto(e.client).json()["as_of"] == "2026-12-07"
    clock.t = datetime(2026, 12, 8, 17, 0, tzinfo=NY)             # after the close: new shared inputs
    r = crypto(e.client).json()
    assert r["as_of"] == "2026-12-08" and [row["ticker"] for row in r["funds"]] == ["ETF1", "QQQ"]


def test_a_blocked_fund_is_left_out_and_never_fetched(tmp_path):
    e = Env(tmp_path, make_private(tmp_path),
            crypto_funds=[("ZZBLK", "bitcoin"), ("ETF1", "ether"), ("QQQ", "solana")])
    r = crypto(e.client)
    assert r.status_code == 200
    assert [(row["ticker"], row["holds"]) for row in r.json()["funds"]] == [("ETF1", "ether"),
                                                                           ("QQQ", "solana")]
    assert "ZZBLK" not in e.rec.closes_calls and "ZZBLK" not in json.dumps(r.json())
    assert not any("ZZBLK" in name for name in e.files(e.cache))


def test_a_fund_that_fails_or_has_no_data_is_left_out(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"ETF1"}),
            crypto_funds=[("ETF1", "bitcoin"), ("ZZNONE", "ether"), ("QQQ", "solana")])
    r = crypto(e.client)
    assert r.status_code == 200
    assert [row["ticker"] for row in r.json()["funds"]] == ["QQQ"]
    assert "ETF1" not in json.dumps(r.json()) and "ZZNONE" not in json.dumps(r.json())


def test_a_fund_whose_fundamentals_fail_is_still_listed(tmp_path):
    e = Env(tmp_path, rec=Rec(fund_raises=True), crypto_funds=FUNDS)
    assert [row["ticker"] for row in crypto(e.client).json()["funds"]] == ["ETF1", "QQQ"]


def test_a_failed_fund_is_not_fetched_again_within_the_retry_hold(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"ETF1"}), crypto_funds=FUNDS)
    crypto(e.client)
    crypto(e.client)
    assert e.rec.closes_calls.count("ETF1") == 1


def test_funds_file_without_spy_has_no_as_of_and_no_funds(tmp_path):
    e = Env(tmp_path, rec=Rec(fail={"SPY"}), crypto_funds=FUNDS)
    r = crypto(e.client)
    assert r.status_code == 200 and r.json() == dict(CRYPTO_EMPTY, as_of=None)
    assert "ETF1" not in e.rec.closes_calls and "QQQ" not in e.rec.closes_calls


def test_an_unexpected_error_gives_the_empty_shape_with_status_200(tmp_path, monkeypatch):
    e = Env(tmp_path, crypto_funds=FUNDS)

    def broken(*_args, **_kwargs):
        raise RuntimeError("made up")

    monkeypatch.setattr(server, "crypto_payload", broken)
    r = crypto(e.client)
    assert r.status_code == 200 and r.json() == CRYPTO_EMPTY
    monkeypatch.undo()
    monkeypatch.setattr(server, "ticker_payload", broken)          # the funds fail one by one
    r = crypto(Env(tmp_path / "again", crypto_funds=FUNDS).client)
    assert r.status_code == 200 and r.json() == CRYPTO_EMPTY


def test_the_funds_route_never_raises_to_the_client_and_prints_only_the_exception_type(
        tmp_path, monkeypatch, capsys):
    e = Env(tmp_path, crypto_funds=FUNDS)
    capsys.readouterr()

    def broken(*_args, **_kwargs):
        raise RuntimeError("the secret detail C:/private/place")

    monkeypatch.setattr(server, "crypto_payload", broken)
    r = e.client.get("/data/crypto.json")
    assert r.status_code == 200 and r.json() == CRYPTO_EMPTY
    assert "secret" not in r.text and "private" not in r.text
    seen = capsys.readouterr()
    printed = seen.out + seen.err
    assert "RuntimeError" in printed
    assert "secret" not in printed and "private" not in printed and "C:/" not in printed


def test_funds_file_answers_only_get_and_sends_no_cors_headers(env):
    for method in ("post", "put", "delete", "patch"):
        assert getattr(env.client, method)("/data/crypto.json").status_code == 405
    r = env.client.get("/data/crypto.json", headers={"origin": "http://evil.example"})
    assert not [h for h in r.headers if h.lower().startswith("access-control-")]
    assert env.client.get("/data/crypto.json",
                          headers={"sec-fetch-site": "cross-site"}).status_code == 403


def test_a_slow_fund_does_not_hold_up_anything_else(tmp_path):
    rec = Rec()
    gate = Gate(rec, closes={"ETF1"})
    env = Env(tmp_path, rec=rec, crypto_funds=FUNDS)
    assert env.client.get("/data/index.json").status_code == 200    # the shared inputs are ready
    slow, slow_box = get_in_thread(env.app, "/data/crypto.json")
    try:
        assert gate.entered.wait(10)
        for path in ("/data/tickers/AAA.json", "/data/index.json", "/data/scorecard.json",
                     "/data/calendar.json", "/data/radar.json", "/data/tickers/QQQ.json"):
            th, box = get_in_thread(env.app, path)
            th.join(10)
            assert not th.is_alive(), path + " waited for the slow fund"
            assert box["r"].status_code == 200, path
    finally:
        gate.open.set()
    slow.join(10)
    assert not slow.is_alive()
    assert [row["ticker"] for row in slow_box["r"].json()["funds"]] == ["ETF1", "QQQ"]


def test_a_fund_asked_for_twice_at_once_makes_one_fetch(tmp_path):
    rec = Rec()
    gate = Gate(rec, closes={"ETF1"})
    env = Env(tmp_path, rec=rec, crypto_funds=FUNDS)
    env.client.get("/data/index.json")
    a, a_box = get_in_thread(env.app, "/data/crypto.json")
    try:
        assert gate.entered.wait(10)
        b, b_box = get_in_thread(env.app, "/data/tickers/ETF1.json")  # the ticker route waits its turn
        b.join(0.5)
        assert b.is_alive()
    finally:
        gate.open.set()
    a.join(10)
    b.join(10)
    assert not a.is_alive() and not b.is_alive()
    assert b_box["r"].json()["ok"] is True and len(a_box["r"].json()["funds"]) == 2
    assert rec.closes_calls.count("ETF1") == 1
