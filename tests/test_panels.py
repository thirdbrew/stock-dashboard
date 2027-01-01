"""Tests for panels: the registry, each panel's compute block, and the browser-side templates.

Offline; made-up data only. The node tests run when `node` is on PATH: one checks syntax, one
runs every panel function against a tiny fake DOM.
"""

import json
import math
import re
import shutil
import subprocess
import textwrap
from datetime import date, datetime
from pathlib import Path
from statistics import median

import numpy as np
import pandas as pd
import pytest

import test_build as tb
from core.forecast.bands import make_forecast
from core.forecast.grader import GRADE_COLUMNS
from core.forecast.scorecard import build_scorecard
from js_harness import FAKE_CHART_JS, FAKE_DOM_JS, write_common
from panels import COMMON_JS, PANEL_IDS, Panel, TickerContext, load_panels

AS_OF = date(2026, 12, 4)
NOTE = ("Ranges assume zero drift and a normal distribution of log returns; they are not a "
        "forecast of direction.")
WARNING = "Warning: top tenth by days to cover."
STUDIES_NOTE = ("Published studies find that heavily shorted stocks have, on average, lagged the "
                "market. That is a finding about groups of stocks, not about any one stock.")
TITLES = {"compare": "Compare", "radar": "Radar", "fair_value": "Fair value",
          "trend": "Trend and steadiness",
          "risk": "Risk", "rates": "Rates", "crypto": "Crypto", "bands": "Forecast bands",
          "scorecard": "Scorecard",
          "dates": "Dates", "positioning": "Positioning"}
NODE = shutil.which("node")


# ---- made-up inputs --------------------------------------------------------------------

def series(n, seed=1, last=None):
    """n business-day closes ending on AS_OF; scaled so the final close is `last` when given."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp(AS_OF), periods=n)
    vals = 100.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n))) if n else np.array([], dtype=float)
    s = pd.Series(vals, index=idx, dtype=float)
    if last is not None and n:
        s = s * (last / s.iloc[-1])
    return s


def dval(per_share):
    return dict(per_share=per_share, growth=0.05, discount=0.09, fcf_base=100.0, shares=10.0,
                shares_source="info", normalized=False)


def stock_record(**extra):
    ex = {"dividends_12m": 2.0, "expense_ratio_pct": None, "total_assets": None,
          "next_earnings": "2026-12-20", "ex_dividend": "2026-12-12", "last_split": None}
    ex.update(extra)
    return {"ticker": "AAA", "kind": "stock", "fetched": "2026-12-04", "fund_ticker": "AAA",
            "fx": 1.0, "fin_ccy": "USD", "base": dval(100.0), "bull": dval(150.0),
            "bear": dval(50.0),
            "meta": {"method": "standard", "confidence": "high", "candidate_ok": True,
                     "reason": "made up"},
            "roic": {"roic": 0.12, "wacc": 0.09, "creates_value": True},
            "piotroski": [7, 9, {}],
            "leverage": {"de": 0.5, "coverage": 9.0, "flags": ["thin coverage"]},
            "errors": {}, "extra": ex}


def etf_record():
    return {"ticker": "ETF1", "kind": "etf", "fetched": "2026-12-04", "errors": {},
            "extra": {"dividends_12m": 1.5, "expense_ratio_pct": 0.03, "total_assets": 5.0e10,
                      "next_earnings": None, "ex_dividend": "2026-12-18", "last_split": None}}


def hand_forecast():
    rec = {"sigma": 0.02, "lo68": -0.02, "hi68": 0.02, "lo95": -0.05, "hi95": 0.06,
           "base_sigma": 0.02, "base_lo68": -0.02, "base_hi68": 0.02, "base_lo95": -0.05,
           "base_hi95": 0.06, "fallback": 0}
    return {5: dict(rec), 21: dict(rec, lo95=-0.1, hi95=0.12, fallback=1)}


def si_row(sym, dtc):
    return dict(symbol=sym, name="Some Co", market="NYSE", short=2_000_000, adv=2_000_000,
                dtc=float(dtc), change=0.0, settlement="2026-11-13")


def si_file(ticker="AAA", dtc=96):
    """A universe of 100 stocks with days to cover 1..100; the ticker is one of them, so its
    percentile (share strictly below) is dtc - 1."""
    rows = [si_row(f"S{i}", i) for i in range(1, 101) if i != dtc]
    rows.append(si_row(ticker, dtc))
    return {"rows": rows, "settlement": "2026-11-13"}


def grades4():
    """Four graded rows: two per horizon. Horizon 5: hit68 1,0 and hit95 1,1. Horizon 21:
    hit68 1,1 and hit95 0,1."""
    rows = [
        ("2026-11-02", "AAA", 5, "2026-11-09", "0.01", 1, 1, 1, 1, "0.10", "0.20"),
        ("2026-11-09", "AAA", 5, "2026-11-16", "0.09", 0, 1, 0, 1, "0.10", "0.20"),
        ("2026-10-01", "AAA", 21, "2026-11-02", "0.01", 1, 0, 1, 0, "0.30", "0.40"),
        ("2026-11-02", "AAA", 21, "2026-12-02", "0.02", 1, 1, 1, 1, "0.30", "0.40"),
    ]
    return pd.DataFrame(rows, columns=GRADE_COLUMNS)


_UNSET = object()


def make_ctx(n=400, mode="public", kind="stock", ticker="AAA", last=None, fundamentals=_UNSET,
             short_interest=_UNSET, forecast=_UNSET, grades=_UNSET, seed=1, rates=_UNSET,
             crypto=_UNSET):
    closes = series(n, seed=seed, last=last)
    if rates is _UNSET:
        rates = series(n, seed=seed + 200)
    if crypto is _UNSET:
        crypto = series(n, seed=seed + 300)
    if fundamentals is _UNSET:
        fundamentals = etf_record() if kind == "etf" else stock_record()
    if short_interest is _UNSET:
        short_interest = si_file(ticker)
    if forecast is _UNSET:
        forecast = make_forecast(closes)
    if grades is _UNSET:
        grades = grades4()
    return TickerContext(ticker=ticker, name=f"{ticker} made-up name", kind=kind, mode=mode,
                         as_of=AS_OF, closes=closes, spy_closes=series(n, seed=seed + 100),
                         fundamentals=fundamentals, short_interest=short_interest,
                         forecast=forecast, grades=grades, rates_closes=rates, crypto_closes=crypto)


def panel(pid):
    return next(p for p in load_panels() if p.id == pid)


def walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_keys(v)


def assert_plain(obj):
    t = type(obj)
    if t is dict:
        for k, v in obj.items():
            assert type(k) is str
            assert_plain(v)
    elif t is list:
        for v in obj:
            assert_plain(v)
    else:
        assert t in (str, bool, int, float, type(None)), t
        if t is float:
            assert math.isfinite(obj)


# ---- registry --------------------------------------------------------------------------

def test_ids_in_order():
    assert [p.id for p in load_panels()] == PANEL_IDS


def test_orders_titles_and_needs():
    ps = load_panels()
    assert [p.order for p in ps] == [10, 15, 20, 30, 40, 45, 47, 50, 60, 70, 80]
    assert {p.id: p.title for p in ps} == TITLES
    allowed = {"closes", "spy", "fundamentals", "short_interest", "forecast", "grades", "rates",
               "crypto"}
    for p in ps:
        assert isinstance(p, Panel) and set(p.needs) <= allowed and callable(p.compute)


def test_panel_is_frozen():
    with pytest.raises(Exception):
        load_panels()[0].order = 5


def write_mod(tmp_path, name, body):
    (tmp_path / name).write_text(textwrap.dedent(body), encoding="utf-8")


DEMO = '''
    from panels import Panel
    PANEL = Panel(id="{pid}", title="Demo", order={order}, needs=(),
                  compute=lambda ctx: {{"x": 1}},
                  template='<section data-panel="{pid}" class="panel"></section>')
'''


def test_private_panel_prefix(tmp_path):
    write_mod(tmp_path, "bad.py", DEMO.format(pid="x", order=90))
    with pytest.raises(ValueError, match="bad.py"):
        load_panels([tmp_path])


def test_private_panel_is_included_and_sorted(tmp_path):
    write_mod(tmp_path, "demo.py", DEMO.format(pid="private_demo", order=90))
    write_mod(tmp_path, "early.py", DEMO.format(pid="private_early", order=5))
    ids = [p.id for p in load_panels([tmp_path])]
    assert ids == ["private_early"] + PANEL_IDS + ["private_demo"]


def test_underscore_files_are_ignored(tmp_path):
    write_mod(tmp_path, "_helper.py", "raise RuntimeError('should never be imported')")
    assert [p.id for p in load_panels([tmp_path])] == PANEL_IDS


def test_missing_extra_dir_is_skipped(tmp_path):
    assert [p.id for p in load_panels([tmp_path / "nowhere"])] == PANEL_IDS


def test_duplicate_id_raises(tmp_path):
    write_mod(tmp_path, "one.py", DEMO.format(pid="private_a", order=90))
    write_mod(tmp_path, "two.py", DEMO.format(pid="private_a", order=91))
    with pytest.raises(ValueError, match="private_a"):
        load_panels([tmp_path])


def test_module_without_panel_raises(tmp_path):
    write_mod(tmp_path, "nopanel.py", "VALUE = 1\n")
    with pytest.raises(ValueError, match="nopanel.py"):
        load_panels([tmp_path])


def test_module_that_fails_to_import_raises(tmp_path):
    write_mod(tmp_path, "broken.py", "raise RuntimeError('boom')\n")
    with pytest.raises(ValueError, match="broken.py"):
        load_panels([tmp_path])


# ---- compute: shape and privacy --------------------------------------------------------

@pytest.mark.parametrize("pid", PANEL_IDS)
def test_public_blocks_are_json_and_have_no_local_or_price_key(pid):
    block = panel(pid).compute(make_ctx())
    assert block is not None
    text = json.dumps(block, allow_nan=False)
    assert json.loads(text) == block
    assert_plain(block)
    assert not {"local", "price"} & set(walk_keys(block))


@pytest.mark.parametrize("pid", ["compare", "fair_value", "bands"])
def test_local_blocks_carry_local(pid):
    block = panel(pid).compute(make_ctx(mode="local"))
    assert isinstance(block["local"], dict)
    json.dumps(block, allow_nan=False)
    assert_plain(block)


@pytest.mark.parametrize("pid", ["trend", "risk", "scorecard", "dates", "positioning"])
def test_other_panels_have_no_local_even_in_local_mode(pid):
    block = panel(pid).compute(make_ctx(mode="local"))
    assert "local" not in set(walk_keys(block))


def test_compare_local_price_is_last_close():
    ctx = make_ctx(mode="local", last=123.5)
    assert panel("compare").compute(ctx)["local"]["price"] == pytest.approx(123.5)
    assert panel("compare").compute(ctx)["local"]["price"] == float(ctx.closes.iloc[-1])


def test_etf_fair_value_none():
    ctx = make_ctx(kind="etf", ticker="ETF1")
    assert panel("fair_value").compute(ctx) is None
    assert panel("fair_value").compute(make_ctx(kind="etf", fundamentals=etf_record())) is None


def test_fair_value_none_without_fundamentals_or_closes():
    p = panel("fair_value")
    assert p.compute(make_ctx(fundamentals=None)) is None
    assert p.compute(make_ctx(n=0)) is None


def test_fair_value_hand_values():
    ctx = make_ctx(mode="local", last=80.0)
    b = panel("fair_value").compute(ctx)
    assert b["verdict"] == "Inside range -- no confident call"
    assert b["position_in_range"] == pytest.approx(30.0)
    assert b["vs_base"] == pytest.approx(-20.0)
    assert b["bear_pct"] == pytest.approx(-0.375)
    assert b["base_pct"] == pytest.approx(0.25)
    assert b["bull_pct"] == pytest.approx(0.875)
    assert (b["method"], b["confidence"]) == ("standard", "high")
    assert (b["roic"], b["wacc"], b["creates_value"]) == (0.12, 0.09, True)
    assert (b["piotroski"], b["piotroski_max"], b["leverage_flags"]) == (7, 9, ["thin coverage"])
    assert b["model_growth"] == 0.05 and b["implied_growth"] is not None
    assert b["local"] == {"price": 80.0, "bear": 50.0, "base": 100.0, "bull": 150.0}
    assert set(b) == {"verdict", "position_in_range", "vs_base", "bear_pct", "base_pct", "bull_pct",
                      "implied_growth", "model_growth", "method", "confidence", "roic", "wacc",
                      "creates_value", "piotroski", "piotroski_max", "leverage_flags", "local"}


@pytest.mark.parametrize("kept", ["cashflow", "financials"])
def test_fair_value_block_names_a_kept_statement(kept):
    assert panel("fair_value").compute(make_ctx(fundamentals=record_with(statement_kept=kept)))["statement_kept"] == kept


@pytest.mark.parametrize("odd", [None, "", "other", 1, True])
def test_fair_value_block_has_no_kept_statement_otherwise(odd):
    assert "statement_kept" not in panel("fair_value").compute(make_ctx(fundamentals=record_with(statement_kept=odd)))


def test_fair_value_tab_says_which_statement_was_kept(tmp_path):
    def item(ticker, **over):
        it = null_item(ticker)
        block = panel("fair_value").compute(make_ctx(fundamentals=record_with(**over)))
        it["panels"] = dict(it["panels"], fair_value=block)
        return it
    drawn = run_panel_cases(tmp_path, "fair_value", [
        {"name": "kept", "index": {}, "items": [item("AAA"), item("BBB", statement_kept="cashflow"),
                                                item("CCC", statement_kept="financials")]},
        {"name": "none", "index": {}, "items": [item("AAA")]}])
    said = {name: [t for _, _, t in res["nodes"] if "no answer" in t] for name, res in drawn.items()}
    assert said["none"] == []
    assert said["kept"] == [
        "BBB: the source gave no answer for the cash flow statement when these figures were fetched, "
        "so the model used the one of an earlier fetch.",
        "CCC: the source gave no answer for the income statement when these figures were fetched, "
        "so the model used the one of an earlier fetch."]


def test_fair_value_ignores_short_interest():
    ctx = make_ctx(last=80.0)
    assert "short_interest" not in panel("fair_value").compute(ctx)


def test_compare_yield_hand_value():
    ctx = make_ctx(last=100.0, fundamentals=stock_record(dividends_12m=2.0))
    b = panel("compare").compute(ctx)
    assert b["yield"] == pytest.approx(0.02)
    assert b["expense_ratio_pct"] is None and b["total_assets"] is None


def test_compare_etf_extra_fields_and_returns():
    ctx = make_ctx(kind="etf", ticker="ETF1")
    b = panel("compare").compute(ctx)
    assert b["expense_ratio_pct"] == 0.03 and b["total_assets"] == 5.0e10
    c = ctx.closes
    assert b["ret_1m"] == pytest.approx(c.iloc[-1] / c.iloc[-22] - 1)
    assert b["ret_3m"] == pytest.approx(c.iloc[-1] / c.iloc[-64] - 1)
    assert b["ret_12m"] == pytest.approx(c.iloc[-1] / c.iloc[-253] - 1)
    assert set(b) == {"ret_1m", "ret_3m", "ret_12m", "vol_1y", "beta", "max_drawdown", "yield",
                      "expense_ratio_pct", "total_assets"}


def test_trend_and_risk_keys():
    ctx = make_ctx()
    assert set(panel("trend").compute(ctx)) == {"vs_200d", "mom_12_1", "trend_r2", "state"}
    assert set(panel("risk").compute(ctx)) == {"vol_1y", "beta", "max_drawdown", "var95_1d"}
    assert panel("trend").compute(make_ctx(n=30))["state"] == "n/a"


# ---- rates -----------------------------------------------------------------------------

FIT_KEYS = {"n", "beta_rates", "se_rates", "t_rates", "beta_market", "r2", "corr_rates"}
PROXY_REASON = "this fund is the rates measure itself"


def float_leaves(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from float_leaves(v)
    elif isinstance(obj, float):
        yield obj


def test_rates_panel_registration():
    from panels import NEEDS
    p = panel("rates")
    assert (p.id, p.title, p.order) == ("rates", "Rates", 45)
    assert p.needs == ("closes", "spy", "rates")
    assert PANEL_IDS.index("rates") == PANEL_IDS.index("risk") + 1
    assert "rates" in NEEDS


@pytest.mark.parametrize("mode", ["public", "local"])
def test_rates_block_for_a_stock_holds_the_fit_and_no_price_level(mode):
    from core.metrics.rates import rate_sensitivity
    ctx = make_ctx(mode=mode)
    b = panel("rates").compute(ctx)
    assert set(b) == {"proxy", "role", "fit", "reason"}
    assert b["proxy"] == "IEF" and b["role"] == "ticker" and b["reason"] == ""
    assert set(b["fit"]) == FIT_KEYS
    assert isinstance(b["fit"]["beta_market"], float)
    assert type(b["fit"]["n"]) is int and b["fit"]["n"] == 252
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.rates_closes, ctx.spy_closes)
    floats = list(float_leaves(b))
    assert floats and all(round(x, 6) == x for x in floats)
    assert not {"local", "price"} & set(walk_keys(b))
    json.dumps(b, allow_nan=False)
    assert_plain(b)


def test_rates_block_for_the_benchmark_is_one_factor():
    from core.metrics.rates import rate_sensitivity
    ctx = make_ctx(ticker="SPY", kind="etf")
    b = panel("rates").compute(ctx)
    assert b["role"] == "market" and b["reason"] == "" and b["proxy"] == "IEF"
    assert set(b["fit"]) == FIT_KEYS and b["fit"]["beta_market"] is None
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.rates_closes)


def test_rates_block_for_the_proxy_itself_has_no_fit():
    b = panel("rates").compute(make_ctx(ticker="IEF", kind="etf"))
    assert b == {"proxy": "IEF", "role": "proxy", "fit": None, "reason": PROXY_REASON}


def test_rates_block_says_why_there_is_no_fit():
    none = panel("rates").compute(make_ctx(rates=None))
    assert none["fit"] is None and none["reason"] == "rates measure unavailable"
    assert none["role"] == "ticker" and none["proxy"] == "IEF"
    market = panel("rates").compute(make_ctx(ticker="SPY", rates=None))
    assert market["role"] == "market" and market["fit"] is None
    assert market["reason"] == "rates measure unavailable"
    short = panel("rates").compute(make_ctx(n=60))
    assert short["fit"] is None and short["reason"] == "too little shared history"


def test_rates_reasons_use_none_of_the_forbidden_words():
    words = ("buy", "sell", "price target", "signal", "hedge", "winner", "loser", "benefit",
             "beneficiary", "play", "opportunity", "should", "will")
    for text in (PROXY_REASON, "rates measure unavailable", "too little shared history"):
        for w in words:
            assert not re.search(r"\b" + w + r"\b", text), (text, w)


# ---- the shared sensitivity block, and the crypto panel built on it --------------------------

CRYPTO_PROXY_REASON = "this fund is the bitcoin measure itself"
CRYPTO_REASONS = (CRYPTO_PROXY_REASON, "bitcoin measure unavailable", "too little shared history")


def test_crypto_constants_and_registration():
    from panels import CRYPTO_FUNDS, CRYPTO_PROXY, NEEDS
    assert CRYPTO_PROXY == "IBIT"
    assert CRYPTO_FUNDS == [("IBIT", "bitcoin"), ("FBTC", "bitcoin"), ("GBTC", "bitcoin"),
                            ("ETHA", "ether"), ("ETHE", "ether"), ("BSOL", "solana")]
    p = panel("crypto")
    assert (p.id, p.title, p.order) == ("crypto", "Crypto", 47)
    assert p.needs == ("closes", "spy", "crypto")
    assert PANEL_IDS.index("crypto") == PANEL_IDS.index("rates") + 1
    assert "crypto" in NEEDS
    import dataclasses
    fields = [f.name for f in dataclasses.fields(TickerContext)]
    assert fields[-1] == "crypto_closes" and make_ctx(crypto=None).crypto_closes is None


@pytest.mark.parametrize("mode", ["public", "local"])
def test_sensitivity_block_for_a_stock_holds_a_two_factor_fit(mode):
    from core.metrics.rates import rate_sensitivity
    from panels import sensitivity_block
    ctx = make_ctx(mode=mode)
    b = sensitivity_block(ctx, "XPX", ctx.rates_closes, "own", "missing")
    assert list(b) == ["proxy", "role", "fit", "reason"]
    assert b["proxy"] == "XPX" and b["role"] == "ticker" and b["reason"] == ""
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.rates_closes, ctx.spy_closes)
    assert set(b["fit"]) == FIT_KEYS and isinstance(b["fit"]["beta_market"], float)
    assert type(b["fit"]["n"]) is int and b["fit"]["n"] == 252
    floats = list(float_leaves(b))
    assert floats and all(round(x, 6) == x for x in floats)
    assert not {"local", "price"} & set(walk_keys(b))
    json.dumps(b, allow_nan=False)
    assert_plain(b)


def test_sensitivity_block_for_the_benchmark_is_one_factor():
    from core.metrics.rates import rate_sensitivity
    from panels import sensitivity_block
    ctx = make_ctx(ticker="SPY", kind="etf")
    b = sensitivity_block(ctx, "XPX", ctx.rates_closes, "own", "missing")
    assert b["role"] == "market" and b["reason"] == "" and b["fit"]["beta_market"] is None
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.rates_closes)


def test_sensitivity_block_for_the_proxy_itself_has_no_fit_and_its_own_reason():
    from panels import sensitivity_block
    ctx = make_ctx(ticker="XPX", kind="etf")
    assert sensitivity_block(ctx, "XPX", ctx.rates_closes, "own text", "missing") == {
        "proxy": "XPX", "role": "proxy", "fit": None, "reason": "own text"}
    # the proxy is decided before the benchmark and before a missing series
    spy = make_ctx(ticker="SPY", kind="etf", rates=None)
    assert sensitivity_block(spy, "SPY", None, "own text", "missing")["role"] == "proxy"


def test_sensitivity_block_says_why_there_is_no_fit():
    from panels import sensitivity_block
    ctx = make_ctx(rates=None)
    none = sensitivity_block(ctx, "XPX", None, "own", "missing text")
    assert none == {"proxy": "XPX", "role": "ticker", "fit": None, "reason": "missing text"}
    market = make_ctx(ticker="SPY", rates=None)
    assert sensitivity_block(market, "XPX", None, "own", "missing text")["role"] == "market"
    short = make_ctx(n=60)
    b = sensitivity_block(short, "XPX", short.rates_closes, "own", "missing text")
    assert b["fit"] is None and b["reason"] == "too little shared history" and b["role"] == "ticker"


def test_the_rates_block_is_what_the_shared_helper_gives_with_its_two_reasons():
    from panels import RATES_PROXY, sensitivity_block
    for kw in (dict(), dict(ticker="SPY", kind="etf"), dict(ticker="IEF", kind="etf"),
               dict(rates=None), dict(n=60)):
        ctx = make_ctx(**kw)
        assert panel("rates").compute(ctx) == sensitivity_block(
            ctx, RATES_PROXY, ctx.rates_closes, PROXY_REASON, "rates measure unavailable"), kw


@pytest.mark.parametrize("mode", ["public", "local"])
def test_crypto_block_for_a_stock_holds_the_fit_against_the_bitcoin_fund(mode):
    from core.metrics.rates import rate_sensitivity
    ctx = make_ctx(mode=mode)
    b = panel("crypto").compute(ctx)
    assert set(b) == {"proxy", "role", "fit", "reason"}
    assert b["proxy"] == "IBIT" and b["role"] == "ticker" and b["reason"] == ""
    assert set(b["fit"]) == FIT_KEYS and type(b["fit"]["n"]) is int
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.crypto_closes, ctx.spy_closes)
    floats = list(float_leaves(b))
    assert floats and all(round(x, 6) == x for x in floats)
    assert not {"local", "price"} & set(walk_keys(b))
    json.dumps(b, allow_nan=False)
    assert_plain(b)


def test_crypto_block_for_the_benchmark_is_one_factor():
    from core.metrics.rates import rate_sensitivity
    ctx = make_ctx(ticker="SPY", kind="etf")
    b = panel("crypto").compute(ctx)
    assert b["role"] == "market" and b["reason"] == "" and b["proxy"] == "IBIT"
    assert b["fit"]["beta_market"] is None
    assert b["fit"] == rate_sensitivity(ctx.closes, ctx.crypto_closes)


def test_crypto_block_for_the_proxy_itself_has_no_fit():
    b = panel("crypto").compute(make_ctx(ticker="IBIT", kind="etf"))
    assert b == {"proxy": "IBIT", "role": "proxy", "fit": None, "reason": CRYPTO_PROXY_REASON}


def test_crypto_block_says_why_there_is_no_fit():
    none = panel("crypto").compute(make_ctx(crypto=None))
    assert none["fit"] is None and none["reason"] == "bitcoin measure unavailable"
    assert none["role"] == "ticker" and none["proxy"] == "IBIT"
    market = panel("crypto").compute(make_ctx(ticker="SPY", crypto=None))
    assert market["role"] == "market" and market["fit"] is None
    assert market["reason"] == "bitcoin measure unavailable"
    short = panel("crypto").compute(make_ctx(n=60))
    assert short["fit"] is None and short["reason"] == "too little shared history"


def test_crypto_reasons_use_none_of_the_forbidden_words():
    words = ("buy", "sell", "buying", "selling", "price target", "signal", "hedge", "winner",
             "loser", "benefit", "beneficiary", "play", "opportunity", "should", "will", "moon",
             "dip", "rally")
    for text in CRYPTO_REASONS:
        for w in words:
            assert not re.search(r"\b" + w + r"\b", text, re.I), (text, w)


def test_bands_shape_and_note():
    b = panel("bands").compute(make_ctx(forecast=hand_forecast()))
    assert set(b) == {"5", "21", "note"} and b["note"] == NOTE
    assert set(b["5"]) == {"sigma", "lo68", "hi68", "lo95", "hi95", "fallback"}
    assert b["21"]["fallback"] == 1 and b["5"]["lo95"] == -0.05


def test_bands_none_without_forecast():
    assert panel("bands").compute(make_ctx(forecast=None)) is None


def test_bands_local_bounds_hand_value():
    b = panel("bands").compute(make_ctx(mode="local", last=100.0, forecast=hand_forecast()))
    assert b["local"]["5"]["lo95"] == pytest.approx(95.0)
    assert b["local"]["5"]["hi95"] == pytest.approx(106.0)
    assert b["local"]["5"]["lo68"] == pytest.approx(98.0)
    assert b["local"]["21"]["lo95"] == pytest.approx(90.0)
    assert b["local"]["21"]["hi95"] == pytest.approx(112.0)


def test_bands_accept_string_horizon_keys():
    fc = {str(k): v for k, v in hand_forecast().items()}
    assert panel("bands").compute(make_ctx(forecast=fc))["21"]["lo95"] == -0.1


def test_scorecard_counts_and_means():
    b = panel("scorecard").compute(make_ctx())
    assert b["5"] == {"n": 2, "hit68": 0.5, "hit95": 1.0}
    assert b["21"] == {"n": 2, "hit68": 1.0, "hit95": 0.5}


def test_scorecard_horizon_without_rows():
    g = grades4()
    g = g[g["horizon"] == 5]
    b = panel("scorecard").compute(make_ctx(grades=g))
    assert b["5"]["n"] == 2
    assert b["21"] == {"n": 0, "hit68": None, "hit95": None}


def test_scorecard_reads_text_columns():
    g = grades4().astype(str)
    b = panel("scorecard").compute(make_ctx(grades=g))
    assert b["5"]["n"] == 2 and b["5"]["hit68"] == 0.5


def test_dates_block():
    b = panel("dates").compute(make_ctx())
    assert [(e["date"], e["kind"]) for e in b["events"]] == [("2026-12-12", "EX_DIVIDEND"),
                                                             ("2026-12-20", "EARNINGS")]
    assert panel("dates").compute(make_ctx(fundamentals=None)) == {"events": []}


def test_positioning_warning_text():
    b = panel("positioning").compute(make_ctx(short_interest=si_file(dtc=96)))
    assert b["status"] == "ok" and b["percentile"] == 95.0 and b["warning"] is True
    assert b["text"] == WARNING and b["text"].startswith("Warning")
    assert "studies" not in b["text"].lower()
    assert b["settlement"] == "2026-11-13" and b["dtc"] == 96.0
    low = b["text"].lower()
    assert "buy" not in low and "sell" not in low


def test_positioning_no_warning_text():
    b = panel("positioning").compute(make_ctx(short_interest=si_file(dtc=41)))
    assert b["status"] == "ok" and b["warning"] is False and b["text"] == ""
    assert set(b) == {"status", "dtc", "percentile", "settlement", "warning", "reason", "text"}


def test_positioning_file_unavailable():
    b = panel("positioning").compute(make_ctx(short_interest=None))
    assert b["status"] == "n/a" and b["warning"] is False and b["text"] == ""
    assert b["dtc"] is None and b["percentile"] is None and b["settlement"] is None
    assert "short-interest file" in b["reason"] and "unavailable" in b["reason"]


# ---- odd input: the panels do not raise and publish no error text -----------------------

def record_with(**over):
    rec = stock_record()
    rec.update(over)
    return rec


@pytest.mark.parametrize("which", ["base", "bull", "bear"])
def test_fair_value_per_share_null_gives_none(which):
    bad = dval(100.0)
    bad["per_share"] = None
    ctx = make_ctx(fundamentals=record_with(**{which: bad}))
    assert panel("fair_value").compute(ctx) is None


def test_fair_value_record_missing_base_gives_none():
    rec = stock_record()
    del rec["base"]
    assert panel("fair_value").compute(make_ctx(fundamentals=rec)) is None


def test_fair_value_odd_base_types_do_not_raise():
    for odd in ("oops", [1, 2], 7):
        block = panel("fair_value").compute(make_ctx(fundamentals=record_with(base=odd)))
        assert block is None or block["verdict"].startswith("No verdict")


def test_fair_value_zero_shares_does_not_raise():
    bad = dval(100.0)
    bad["shares"] = 0
    panel("fair_value").compute(make_ctx(fundamentals=record_with(base=bad)))


def test_positioning_never_publishes_error_text():
    si = {"rows": None, "settlement": None,
          "error": "PermissionError: [Errno 13] Z:/private/folder/file.txt"}
    for mode in ("public", "local"):
        b = panel("positioning").compute(make_ctx(mode=mode, short_interest=si))
        text = json.dumps(b)
        for bad in ("PermissionError", "private", "Z:", "Errno"):
            assert bad not in text
        assert b["status"] == "n/a" and b["reason"] == "short-interest file unavailable"
    b = panel("positioning").compute(make_ctx(short_interest=None))
    assert b["reason"] == "short-interest file unavailable"


def test_positioning_error_key_is_ignored_when_rows_exist():
    si = dict(si_file(dtc=96), error="PermissionError: [Errno 13] Z:/private/folder/file.txt")
    b = panel("positioning").compute(make_ctx(short_interest=si))
    assert b["status"] == "ok" and "private" not in json.dumps(b)


def walk_numbers(obj, under_local=False):
    """(number, under_local) for every int or float in obj, bool excluded."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk_numbers(v, under_local or k == "local")
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_numbers(v, under_local)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield float(obj), under_local


def level_ctx(mode):
    rec = stock_record()
    rec["bear"], rec["base"], rec["bull"] = dval(87.654), dval(111.222), dval(150.333)
    return make_ctx(mode=mode, last=123.456, fundamentals=rec, forecast=hand_forecast())


def price_levels():
    levels = {123.456, 87.654, 111.222, 150.333}
    for rec in hand_forecast().values():
        for k in ("lo68", "hi68", "lo95", "hi95"):
            levels.add(round(123.456 * (1 + rec[k]), 6))
    return levels


def test_public_blocks_hold_no_price_level_values():
    levels = price_levels()
    for pid in PANEL_IDS:
        block = panel(pid).compute(level_ctx("public"))
        assert block is not None
        for x, _ in walk_numbers(block):
            assert round(x, 6) not in levels, (pid, x)


def test_local_blocks_hold_price_levels_only_under_local():
    levels = price_levels()
    found = set()
    for pid in PANEL_IDS:
        block = panel(pid).compute(level_ctx("local"))
        for x, under_local in walk_numbers(block):
            if round(x, 6) in levels:
                assert under_local, (pid, x)
                found.add(round(x, 6))
    assert levels <= found


def test_fair_value_headers_say_what_is_relative_to_what():
    t = panel("fair_value").template
    for h in ("Price vs base value", "Bear value vs price", "Base value vs price",
              "Bull value vs price"):
        assert f'"{h}"' in t


def test_positioning_empty_reason_prints_a_dash():
    assert 'b.reason ? b.reason : "-"' in panel("positioning").template


# ---- radar -----------------------------------------------------------------------------

RADAR_KEYS = {"move", "prev", "rise", "extreme", "earnings", "ex_dividend", "short_top_tenth",
              "conditions"}


def radar_record(**extra):
    """A stock record with earnings three weekdays after AS_OF (2026-12-09, four past reports
    before it) and one coming ex-dividend day."""
    ex = dict(next_earnings="2026-12-09", ex_dividend="2026-12-11", ex_dividends=["2026-12-11"],
              earnings_dates=["2025-10-30", "2026-01-29", "2026-04-30", "2026-07-30", "2026-12-09"])
    ex.update(extra)
    return stock_record(**ex)


def test_radar_panel_registration():
    p = panel("radar")
    assert (p.id, p.title, p.order) == ("radar", "Radar", 15)
    assert p.needs == ("closes", "forecast", "fundamentals", "short_interest")
    assert PANEL_IDS[:2] == ["compare", "radar"]


@pytest.mark.parametrize("mode", ["public", "local"])
def test_radar_block_with_earnings_three_weekdays_away(mode):
    from core.events.moves import chart_events, typical_earnings_move
    ctx = make_ctx(mode=mode, fundamentals=radar_record())
    b = panel("radar").compute(ctx)
    assert set(b) == RADAR_KEYS
    assert_plain(b)
    json.dumps(b, allow_nan=False)
    assert not {"local", "price"} & set(walk_keys(b))
    typical = typical_earnings_move(chart_events(ctx.fundamentals, ctx.closes, ctx.as_of))
    assert typical is not None and typical["count"] == 4
    assert b["earnings"] == {"date": "2026-12-09", "weekdays": 3, "typical": typical}
    assert b["ex_dividend"] == "2026-12-11"
    assert "EARNINGS_SOON" in b["conditions"]
    assert set(b["move"]) == {"ret", "z", "outside"} and set(b["prev"]) == set(b["rise"]) == set(b["move"])
    assert set(b["extreme"]) == {"high", "low", "high_sessions", "low_sessions", "sessions"}


def test_radar_earnings_is_the_first_one_after_as_of_not_one_on_as_of():
    rec = radar_record(next_earnings=None, earnings_dates=["2026-07-30", "2026-12-04", "2027-01-28",
                                                          "2026-12-16"])
    b = panel("radar").compute(make_ctx(fundamentals=rec))
    assert b["earnings"]["date"] == "2026-12-16" and b["earnings"]["weekdays"] == 8
    assert b["earnings"]["typical"] is None            # two past reports are under the minimum
    assert "EARNINGS_SOON" not in b["conditions"]


def test_radar_fund_has_no_earnings():
    b = panel("radar").compute(make_ctx(kind="etf", ticker="ETF1", fundamentals=None))
    assert b["earnings"] is None and b["ex_dividend"] is None
    assert set(b) == RADAR_KEYS and b["move"] is not None
    b = panel("radar").compute(make_ctx(kind="etf", ticker="ETF1"))      # a fund record with a date
    assert b["earnings"] is None and b["ex_dividend"] == "2026-12-18"
    # the context's kind decides, even when a record carries earnings dates
    b = panel("radar").compute(make_ctx(kind="etf", ticker="ETF1", fundamentals=radar_record()))
    assert b["earnings"] is None and "EARNINGS_SOON" not in b["conditions"]


def test_radar_twenty_two_closes_have_no_moves():
    b = panel("radar").compute(make_ctx(n=22))
    assert b["move"] is None and b["prev"] is None and b["rise"] is None
    assert b["conditions"] == []
    assert b["extreme"] == {"high": False, "low": False, "high_sessions": 0, "low_sessions": 0,
                            "sessions": 0}


def test_radar_short_top_tenth_follows_the_positioning_warning():
    warns = make_ctx(short_interest=si_file(dtc=96))
    assert panel("positioning").compute(warns)["warning"] is True
    assert panel("radar").compute(warns)["short_top_tenth"] is True
    calm = make_ctx(short_interest=si_file(dtc=41))
    assert panel("positioning").compute(calm)["warning"] is False
    assert panel("radar").compute(calm)["short_top_tenth"] is False
    assert panel("radar").compute(make_ctx(short_interest=None))["short_top_tenth"] is False


def test_radar_conditions_after_two_big_sessions():
    import dataclasses
    ctx = make_ctx(short_interest=si_file(dtc=96))
    closes = ctx.closes.copy()
    closes.iloc[-2] *= 1.12
    closes.iloc[-1] *= 1.12 * 1.12
    hot = dataclasses.replace(ctx, closes=closes)
    b = panel("radar").compute(hot)
    assert b["move"]["outside"] == 95 and b["prev"]["outside"] == 95 and b["rise"]["z"] >= 1.96
    assert b["extreme"]["high"] is True
    assert b["conditions"] == ["HIGH_52W", "OUTSIDE_TWICE", "CROWDED_SHORT_RISING"]
    quiet = panel("radar").compute(dataclasses.replace(hot, short_interest=None))
    assert quiet["conditions"] == ["HIGH_52W", "OUTSIDE_TWICE"]


# ---- compute: thin inputs --------------------------------------------------------------

THIN = {
    "30_closes": dict(n=30),
    "no_closes": dict(n=0),
    "no_fundamentals": dict(fundamentals=None),
    "no_short_interest": dict(short_interest=None),
    "no_forecast": dict(forecast=None),
    "empty_grades": dict(grades=pd.DataFrame(columns=GRADE_COLUMNS)),
}


@pytest.mark.parametrize("mode", ["public", "local"])
@pytest.mark.parametrize("case", list(THIN))
@pytest.mark.parametrize("pid", PANEL_IDS)
def test_thin_inputs_do_not_raise(pid, case, mode):
    block = panel(pid).compute(make_ctx(mode=mode, **THIN[case]))
    if block is not None:
        json.dumps(block, allow_nan=False)
        assert_plain(block)
        if mode == "public":
            assert not {"local", "price"} & set(walk_keys(block))


def test_thin_values_are_none_not_missing():
    b = panel("compare").compute(make_ctx(n=0))
    assert b["ret_1m"] is None and b["vol_1y"] is None and b["yield"] is None
    b = panel("risk").compute(make_ctx(n=30))
    assert b["beta"] is None and b["var95_1d"] is None
    assert panel("compare").compute(make_ctx(n=0, mode="local"))["local"] == {"price": None}


# ---- templates -------------------------------------------------------------------------

def all_templates():
    return {p.id: p.template for p in load_panels()}


def all_texts():
    out = dict(all_templates())
    out["COMMON_JS"] = COMMON_JS
    return out


def script_body(template):
    m = re.search(r"<script>(.*)</script>\s*$", template, re.S)
    assert m
    return m.group(1)


@pytest.mark.parametrize("pid", PANEL_IDS)
def test_template_form(pid):
    t = panel(pid).template
    head = (f'<section data-panel="{pid}" class="panel"><h2>{TITLES[pid]}</h2>'
            '<div class="panel-body"></div></section>')
    assert t.startswith(head + "<script>")
    assert t.count("<script>") == 1 and t.endswith("</script>")
    assert f'registerPanel("{pid}", function (el, items, index, view) {{' in t
    assert f'data-panel="{pid}"' in t and f'registerPanel("{pid}"' in t


def test_no_panel_or_common_script_defines_registerPanel():
    for name, text in all_texts().items():
        assert "function registerPanel" not in text, name
        assert "registerPanel =" not in text, name
    assert "registerPanel" not in COMMON_JS


def test_common_js_is_plain_javascript_defining_one_global():
    assert "<script" not in COMMON_JS.lower()
    assert "window.SD" in COMMON_JS


def test_no_html_injection_apis():
    for name, text in all_texts().items():
        low = text.lower()
        for bad in ("innerhtml", "outerhtml", "insertadjacenthtml", "document.write"):
            assert bad not in low, (name, bad)
        assert not re.search(r"\beval\b", low), name


def test_ascii_only():
    for name, text in all_texts().items():
        assert text.isascii(), name


def test_no_http_anywhere():
    for name, text in all_texts().items():
        assert "http" not in text.lower(), name


def test_no_advice_words():
    for name, text in all_texts().items():
        low = text.lower()
        for bad in ("buy", "sell", "buying", "selling", "price target"):
            assert bad not in low, (name, bad)


def test_no_arrow_characters():
    for name, text in all_texts().items():
        assert "->" not in text and "=>" not in text and "<-" not in text, name


def test_scorecard_template_has_no_t_column_and_states_the_look_rule():
    from panels import scorecard as sc_panel
    script = sc_panel.SCRIPT
    assert "SD.num(s.t)" not in script and ', "t",' not in script and '"t", "Verdict"' not in script
    for want in ("look.date", "look.dm", "look.n_dates", "look.lag", "look.next", "as of look",
                 "first look on", '"The verdict is decided only on fixed look dates."'):
        assert want in script, want
    assert "does not change between them" not in script


def test_templates_do_not_show_urls_or_sources():
    for name, text in all_texts().items():
        assert ".source" not in text, name


# ---- node: syntax ----------------------------------------------------------------------

needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")


def write_js(tmp_path):
    common = write_common(tmp_path)
    scripts = {}
    for pid, t in all_templates().items():
        f = tmp_path / f"panel_{pid}.js"
        f.write_text(script_body(t), encoding="utf-8")
        scripts[pid] = f
    return common, scripts


@needs_node
def test_javascript_syntax(tmp_path):
    common, scripts = write_js(tmp_path)
    for f in [common, *scripts.values()]:
        r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, (f.name, r.stderr)


# ---- node: behaviour against a tiny fake DOM -------------------------------------------

HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) {
  if (panels[id]) { throw new Error("registered twice: " + id); }
  panels[id] = fn;
};
__FAKE_CHART__

vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
cfg.ids.forEach(function (id) { vm.runInThisContext(fs.readFileSync(cfg.scripts[id], "utf8"), { filename: id + ".js" }); });
if (Object.keys(panels).sort().join() !== cfg.ids.slice().sort().join()) { throw new Error("registered ids differ"); }

function eq(a, b, what) { if (a !== b) { throw new Error(what + ": got " + JSON.stringify(a) + " wanted " + JSON.stringify(b)); } }

// the helpers
eq(SD.pct(0.123), "12.3%", "pct"); eq(SD.pct(0.1234, 2), "12.34%", "pct digits");
eq(SD.pct(null), "n/a", "pct null"); eq(SD.pct(undefined), "n/a", "pct undefined"); eq(SD.pct(NaN), "n/a", "pct NaN");
eq(SD.num(1.2345), "1.23", "num"); eq(SD.num(1.2345, 1), "1.2", "num digits"); eq(SD.num(Infinity), "n/a", "num inf");
eq(SD.text(null), "n/a", "text null"); eq(SD.text(undefined), "n/a", "text undef"); eq(SD.text(-Infinity), "n/a", "text inf");
eq(SD.text("abc"), "abc", "text str"); eq(SD.text(7), "7", "text int");
var e = SD.el("p", "hi", "x"); eq(e.textContent, "hi", "el text"); eq(e.className, "x", "el class");
var holder = SD.el("div"); window.Chart = undefined;
eq(SD.chart(holder, { data: { datasets: [] } }), null, "chart without library"); eq(holder.children.length, 0, "nothing added");
window.Chart = FakeChart;
FakeChart.defaults = {};
window.getComputedStyle = function () { return { color: "rgb(10, 20, 30)" }; }; document.body = {};
SD.chart(holder, { data: { datasets: [{ data: [0] }] } });
eq(FakeChart.defaults.color, "rgb(10, 20, 30)", "chart text colour follows the page");
window.getComputedStyle = function () { throw new Error("no styles"); };
SD.chart(holder, { data: { datasets: [{ data: [0] }] } });            // a failing lookup never stops a chart
eq(FakeChart.defaults.color, "rgb(10, 20, 30)", "colour kept when the lookup fails");
delete window.getComputedStyle; FakeChart.defaults = undefined;
SD.chart(holder, { data: { datasets: [{ data: [0] }] } });            // a library without defaults is fine
FakeChart.defaults = {}; FakeChart.made = [];
var first = SD.chart(holder, { data: { datasets: [{ data: [1] }] } });
var second = SD.chart(holder, { data: { datasets: [{ data: [2] }] } });
eq(first.destroyed, true, "previous chart destroyed"); eq(second.destroyed, false, "new chart alive");
var wrap = SD.el("div"), inner = SD.el("div"); wrap.appendChild(inner);
var third = SD.chart(inner, { data: { datasets: [{ data: [3] }] } });
SD.clear(wrap); eq(third.destroyed, true, "clear destroys nested charts"); eq(wrap.children.length, 0, "cleared");
var noOpts = SD.chart(holder, { type: "line", data: { datasets: [] } });             // no options at all
eq(noOpts.config.options.maintainAspectRatio, false, "a chart without options fills its box");
var respOpts = SD.chart(holder, { type: "line", data: { datasets: [] }, options: { responsive: true } });
eq(respOpts.config.options.maintainAspectRatio, false, "options without a shape fill the box");
eq(respOpts.config.options.responsive, true, "other options are kept");
var shaped = SD.chart(holder, { type: "line", data: { datasets: [] }, options: { maintainAspectRatio: true } });
eq(shaped.config.options.maintainAspectRatio, true, "a configuration that asks for a shape keeps it");
// theme helpers: a custom property of the root element, and an "r,g,b" triplet turned into a colour
eq(SD.rgb("76,141,255", 0.5), "rgba(76, 141, 255, 0.5)", "rgb from a triplet");
eq(SD.rgb("76, 141, 255", 1), "rgba(76, 141, 255, 1)", "rgb from a triplet with spaces");
eq(SD.rgb("#4c8dff", 1), undefined, "rgb of a hex colour"); eq(SD.rgb("", 1), undefined, "rgb of an empty text");
eq(SD.rgb(null, 1), undefined, "rgb of null"); eq(SD.rgb(undefined, 1), undefined, "rgb of undefined");
eq(SD.rgb(76, 1), undefined, "rgb of a number"); eq(SD.rgb("76,141", 1), undefined, "rgb of two numbers");
eq(SD.rgb("76,141,255,3", 1), undefined, "rgb of four numbers"); eq(SD.rgb("300,1,2", 1), undefined, "rgb above 255");
eq(SD.cssVar("--muted"), "", "no styles to read gives an empty text");
var asked = [];
window.getComputedStyle = function (node) {
  return { getPropertyValue: function (name) { asked.push(name); return name === "--muted" ? " #8b95a5 " : name === "--grid" ? " #222831" : ""; }, color: "rgb(1, 2, 3)" };
};
eq(SD.cssVar("--muted"), "#8b95a5", "a custom property is trimmed"); eq(SD.cssVar("--nope"), "", "an unset property is empty");
FakeChart.defaults = {};
SD.chart(holder, { data: { datasets: [{ data: [0] }] } });
eq(FakeChart.defaults.color, "#8b95a5", "chart text takes the muted colour of the theme");
eq(FakeChart.defaults.borderColor, "#222831", "chart lines take the grid colour of the theme");
window.getComputedStyle = function () {
  return { getPropertyValue: function () { return ""; }, color: "rgb(10, 20, 30)" };
};
FakeChart.defaults = {};
SD.chart(holder, { data: { datasets: [{ data: [0] }] } });
eq(FakeChart.defaults.color, "rgb(10, 20, 30)", "without a muted colour the body colour is used as before");
eq(FakeChart.defaults.borderColor, undefined, "without a grid colour the library keeps its own");
window.getComputedStyle = function () { return { getPropertyValue: function () { throw new Error("no styles"); }, color: "rgb(4, 5, 6)" }; };
eq(SD.cssVar("--muted"), "", "a failing lookup gives an empty text");
delete window.getComputedStyle; FakeChart.defaults = {};
var tb = SD.table(holder, ["a", "b"], [[1, null], ["x", NaN]]);
eq(tb.tagName, "table", "table tag");
eq(collect(tb, function (n) { return n.tagName === "td"; }, []).map(function (n) { return n.textContent; }).join("|"), "1|n/a|x|n/a", "table cells");
var sec = new Node("section"), pb = new Node("div"); pb.className = "panel-body"; pb.appendChild(new Node("p")); sec.appendChild(pb);
eq(SD.body(sec), pb, "body element"); eq(pb.children.length, 0, "body cleared");
window.Chart = undefined; FakeChart.made = [];
// colours of the chosen tickers in their order: the page's tokens, else the default list
var OLD = ["#2a6fdb", "#d9822b", "#2e9e6b", "#a24bc7"];
var TOKENS = { "--accent-rgb": "31,95,214", "--cmp1": " 100,115,135 ", "--cmp2": "150,90,180", "--cmp3": "36,128,118",
               "--cmp4": "224,112,47", "--cmp5": "47,159,208", "--cmp6": "207,95,160", "--cmp7": "90,72,200" };
var WANT8 = ["rgb(31,95,214)", "rgb(100,115,135)", "rgb(150,90,180)", "rgb(36,128,118)",
             "rgb(224,112,47)", "rgb(47,159,208)", "rgb(207,95,160)", "rgb(90,72,200)"];
function barColours(n) {
  var its = [], k;
  for (k = 0; k < n; k++) { its.push({ ticker: "T" + k, ok: true, panels: { compare: { ret_1m: 0.01, ret_3m: 0.02, ret_12m: 0.03 } } }); }
  var sec = new Node("section"), pb = new Node("div"); pb.className = "panel-body"; sec.appendChild(pb);
  window.Chart = FakeChart; FakeChart.made = [];
  panels["compare"](sec, its, {});
  var made = FakeChart.made[0].config.data.datasets.map(function (d) { return d.backgroundColor; });
  window.Chart = undefined; FakeChart.made = [];
  return made;
}
window.getComputedStyle = function () { return { getPropertyValue: function (n) { return TOKENS[n] || ""; } }; };
eq(JSON.stringify(barColours(8)), JSON.stringify(WANT8), "eight bars take the eight page colours in order");
eq(WANT8.filter(function (c, i) { return WANT8.indexOf(c) === i; }).length, 8, "all different");
eq(JSON.stringify(SD.seriesColors(9)), JSON.stringify(WANT8.concat([WANT8[0]])), "a ninth position repeats the first");
// one colour per ticker: the focused ticker takes the accent, the others the compare colours in their own order
function tickersOf(names) { return names.map(function (t) { return { ticker: t, ok: true }; }); }
function tc(names, focus) { return JSON.stringify(SD.tickerColors(tickersOf(names), focus)); }
function want(idx) { return JSON.stringify(idx.map(function (k) { return WANT8[k]; })); }
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], "AAA"), want([0, 1, 2, 3]), "focus first: as seriesColors");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], "ETF1"), want([1, 2, 0, 3]), "focus in the middle takes the accent, the rest keep their order");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], "ZZQQ"), want([1, 2, 3, 0]), "focus last");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], undefined), want([0, 1, 2, 3]), "focus absent");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], null), want([0, 1, 2, 3]), "focus null");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], "ZZBLK"), want([0, 1, 2, 3]), "focus not among the items");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ"], 5), want([0, 1, 2, 3]), "focus that is not a text");
eq(tc(["AAA"], "AAA"), want([0]), "one item, focused"); eq(tc(["AAA"], undefined), want([0]), "one item, no focus");
eq(tc(["AAA"], "BBB"), want([0]), "one item, focus elsewhere");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ", "ETF2", "T5", "T6", "T7", "T8"], "ETF2"),
   want([1, 2, 3, 4, 0, 5, 6, 7, 0]), "nine items: the colours of seriesColors(9), the accent moved to the focus");
eq(tc(["AAA", "BBB", "ETF1", "ZZQQ", "ETF2", "T5", "T6", "T7", "T8"], undefined),
   JSON.stringify(SD.seriesColors(9)), "nine items, no focus");
eq(JSON.stringify(SD.tickerColors([], "AAA")), "[]", "no items, no colours");
eq(JSON.stringify(SD.tickerColors(undefined, "AAA")), "[]", "items that are not a list give none");
eq(JSON.stringify(SD.tickerColors([null, { ticker: "BBB" }], "BBB")), want([1, 0]), "an entry that is not an item is skipped over, not thrown on");
// a ticker whose file failed is not a line of the chart: the items that are ok take the compare colours in their order
// (the focused one the accent) and a failed item takes the next colours after all of those
function mixed(oks) { return ["AAA", "BBB", "ETF1", "ZZQQ"].map(function (t, i) { return { ticker: t, ok: oks[i] }; }); }
function chartRule(items, focus, ticker) {
  var rank = 0, i;
  if (ticker === focus) { return WANT8[0]; }
  for (i = 0; i < items.length; i++) {
    if (items[i].ticker === focus || items[i].ok !== true) { continue; }
    rank += 1;
    if (items[i].ticker === ticker) { return WANT8[rank]; }
  }
  return null;
}
function mc(oks, focus) { return JSON.stringify(SD.tickerColors(mixed(oks), focus)); }
eq(mc([true, false, true, true], "ETF1"), want([1, 3, 0, 2]), "second failed, focus on the third: the failed one takes the colour after the drawn lines");
eq(mc([true, false, true, true], "AAA"), want([0, 3, 1, 2]), "second failed, focus on the first");
eq(mc([true, false, true, true], "BBB"), want([1, 0, 2, 3]), "the focused ticker's own file failed: it keeps the accent, the others the compare colours");
eq(mc([false, true, false, true], "ZZQQ"), want([2, 1, 3, 0]), "two failed: they take the colours after the drawn lines, in their order");
eq(mc([true, false, true, true], undefined), want([0, 1, 2, 3]), "no focus: nothing is drawn, the colours are as before");
eq(mc([true, false, true, true], "ZZBLK"), want([0, 1, 2, 3]), "a focus not among the items: as before");
[[true, false, true, true], [false, true, true, true], [true, true, true, false], [true, true, false, false], [false, false, false, false]].forEach(function (oks) {
  ["AAA", "BBB", "ETF1", "ZZQQ"].forEach(function (focus) {
    var items = mixed(oks), got = SD.tickerColors(items, focus);
    items.forEach(function (it, i) {
      if (it.ok === true || it.ticker === focus) { eq(got[i], chartRule(items, focus, it.ticker), "bar equals line: " + JSON.stringify(oks) + " " + focus + " " + it.ticker); }
    });
    items.forEach(function (it, i) {
      if (it.ok !== true && it.ticker !== focus) {
        eq(items.some(function (o, j) { return j !== i && (o.ok === true || o.ticker === focus) && got[j] === got[i]; }), false, "a failed item shares no colour with a drawn line: " + JSON.stringify(oks) + " " + focus + " " + it.ticker);
      }
    });
  });
});
var readsAt = 0;
window.getComputedStyle = function () { return { getPropertyValue: function (n) { readsAt += 1; return TOKENS[n] || ""; } }; };
SD.tickerColors(tickersOf(["AAA", "BBB", "ETF1"]), "BBB"); eq(readsAt, 8, "each property is read once per call");
window.getComputedStyle = function () { return { getPropertyValue: function (n) { return TOKENS[n] || ""; } }; };
// the Compare bars: the same rule, from the view the page passes as the fourth argument
function barsFor(names, view) {
  var its = tickersOf(names).map(function (it) { it.panels = { compare: { ret_1m: 0.01, ret_3m: 0.02, ret_12m: 0.03 } }; return it; });
  var sec = new Node("section"), pb = new Node("div"); pb.className = "panel-body"; sec.appendChild(pb);
  window.Chart = FakeChart; FakeChart.made = [];
  if (arguments.length > 1) { panels["compare"](sec, its, {}, view); } else { panels["compare"](sec, its, {}); }
  var ds = FakeChart.made[0].config.data.datasets;
  window.Chart = undefined; FakeChart.made = [];
  return JSON.stringify(ds.map(function (d) { return [d.label, d.backgroundColor]; }));
}
var FOUR = ["AAA", "BBB", "ETF1", "ZZQQ"];
function pairs(idx) { return JSON.stringify(FOUR.map(function (t, i) { return [t, WANT8[idx[i]]]; })); }
eq(barsFor(FOUR, { focus: "ETF1" }), pairs([1, 2, 0, 3]), "the third of four focused: it takes the accent");
eq(barsFor(FOUR, { focus: "AAA" }), pairs([0, 1, 2, 3]), "the first focused: as before");
eq(barsFor(FOUR, { focus: null }), pairs([0, 1, 2, 3]), "no focus: as before");
eq(barsFor(FOUR, {}), pairs([0, 1, 2, 3]), "a view without a focus: as before");
eq(barsFor(FOUR, undefined), pairs([0, 1, 2, 3]), "no view at all: as before");
eq(barsFor(FOUR), pairs([0, 1, 2, 3]), "called with three arguments, as before");
eq(barsFor(FOUR, { focus: "ZZBLK" }), pairs([0, 1, 2, 3]), "a focus not among the items: as before");
eq(barsFor(FOUR, null), pairs([0, 1, 2, 3]), "a view that is null: as before");
eq(JSON.stringify(SD.seriesColors(0)), "[]", "none asked, none given");
var readsOf = 0;
window.getComputedStyle = function () { return { getPropertyValue: function (n) { readsOf += 1; return TOKENS[n] || ""; } }; };
SD.seriesColors(9); eq(readsOf, 8, "each property is read once per call");
TOKENS["--cmp2"] = "   "; TOKENS["--cmp5"] = "";
var partial = SD.seriesColors(8);
eq(partial[2], OLD[2], "a property of only spaces counts as missing"); eq(partial[5], OLD[1], "an empty property counts as missing");
eq(partial[0], "rgb(31,95,214)", "the others still come from the page"); eq(partial[1], "rgb(100,115,135)", "and trimmed");
TOKENS["--cmp3"] = "#2e9e6b"; TOKENS["--cmp4"] = "1,2"; TOKENS["--cmp6"] = "300,1,2"; TOKENS["--cmp7"] = "1,2,3,4";
var odd = SD.seriesColors(8);
eq(odd[3], OLD[3], "a token that is not three numbers falls back like a missing one");
eq(odd[4], OLD[0], "two numbers fall back"); eq(odd[6], OLD[2], "a number above 255 falls back");
eq(odd[7], OLD[3], "four numbers fall back"); eq(odd[1], "rgb(100,115,135)", "a good token is kept");
window.getComputedStyle = function () { return { getPropertyValue: function () { return ""; } }; };
eq(JSON.stringify(SD.seriesColors(6)), JSON.stringify([OLD[0], OLD[1], OLD[2], OLD[3], OLD[0], OLD[1]]), "no properties: the default colours in order");
eq(JSON.stringify(barColours(5)), JSON.stringify([OLD[0], OLD[1], OLD[2], OLD[3], OLD[0]]), "the bars too");
delete window.getComputedStyle;
eq(JSON.stringify(barColours(4)), JSON.stringify(OLD), "without a stylesheet the bars keep the default colours");
eq(JSON.stringify(SD.colors), JSON.stringify(OLD), "SD.colors itself is unchanged");
console.log("SD_OK");

var BAD = /undefined|NaN|\bnull\b|Infinity|http|\[object/;
function runCase(c, withChart) {
  window.Chart = withChart ? FakeChart : undefined;
  cfg.ids.forEach(function (id) {
    var el = new Node("section"), body = new Node("div"); body.className = "panel-body"; el.appendChild(body);
    FakeChart.made = [];
    panels[id](el, c.items, c.index);
    var n1 = count(el), made1 = FakeChart.made.length;
    panels[id](el, c.items, c.index);
    var n2 = count(el), made2 = FakeChart.made.length - made1;
    eq(n2, n1, c.name + "/" + id + " redraw node count");
    eq(FakeChart.made.filter(function (m) { return !m.destroyed; }).length, made2, c.name + "/" + id + " live charts");
    if (!withChart) { eq(made1, 0, "no charts without the library"); }
    var text = allText(el);
    if (BAD.test(text)) { throw new Error(c.name + "/" + id + " shows a bad token: " + text.match(BAD)[0]); }
    if (n2 < 2) { throw new Error(c.name + "/" + id + " drew nothing"); }
    var cells = collect(el, function (x) { return x.tagName === "td" || x.tagName === "th"; }, [])
      .map(function (x) { return x.textContent; });
    ((c.text || {})[id] || []).forEach(function (want) {
      if (text.indexOf(want) < 0) { throw new Error(c.name + "/" + id + " lacks the text " + JSON.stringify(want)); }
    });
    ((c.no_text || {})[id] || []).forEach(function (bad) {
      if (text.indexOf(bad) >= 0) { throw new Error(c.name + "/" + id + " shows the text " + JSON.stringify(bad)); }
    });
    ((c.expect || {})[id] || []).forEach(function (want) {
      if (cells.indexOf(want) < 0) { throw new Error(c.name + "/" + id + " has no cell " + JSON.stringify(want) + " in " + JSON.stringify(cells)); }
    });
    if (c.corr && id === "risk") {
      var t = collect(el, function (x) { return x.className === "corr"; }, [])[0];
      if (!t) { throw new Error("no correlation table"); }
      var trs = collect(t, function (x) { return x.tagName === "tr"; }, []);
      console.log(c.corr + "=" + trs[1].children[2].textContent + " DIAG=" + trs[1].children[1].textContent);
    }
    if (withChart && id === "scorecard" && c.name === "full_public") {
      FakeChart.made.forEach(function (m) {
        console.log("DATASETS " + m.config.data.datasets.map(function (d) {
          return d.label + ":" + d.type + ":order=" + d.order + ":showLine=" + d.showLine + ":radius=" + d.pointRadius;
        }).join("|"));
      });
    }
    console.log("OK " + c.name + " " + id + " chart=" + withChart + " nodes=" + n2 + " charts=" + made1);
  });
}
cfg.cases.forEach(function (c) { runCase(c, false); runCase(c, true); });
"""


def item_for(ctx):
    r = ctx.closes.pct_change().dropna().iloc[-60:]
    it = {"schema": 1, "ticker": ctx.ticker, "name": ctx.name, "kind": ctx.kind,
          "as_of": ctx.as_of.isoformat(), "ok": True, "mode": ctx.mode,
          "returns": [float(x) for x in r], "return_dates": [d.date().isoformat() for d in r.index],
          "panels": {p.id: p.compute(ctx) for p in load_panels()}}
    if ctx.mode == "local":
        it["price"] = float(ctx.closes.iloc[-1])
    return it


def null_item(ticker, ok=True):
    return {"schema": 1, "ticker": ticker, "name": ticker, "kind": "stock", "as_of": "2026-12-04",
            "ok": ok, "mode": "public", "returns": [], "return_dates": [],
            "panels": {pid: None for pid in PANEL_IDS} if ok else None}


def returns_item(ticker, returns, offset=0):
    dates = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=offset + len(returns))]
    it = null_item(ticker)
    it.update(returns=list(returns), return_dates=dates[offset:])
    return it


def hand_scorecard():
    cov = {"mean": 0.7, "lo": 0.6, "hi": 0.8}
    h5 = {"n_dates": 60, "coverage68": cov, "coverage95": {"mean": 0.94, "lo": 0.9, "hi": 0.97},
          "is_model_mean": 0.11, "is_base_mean": 0.12, "diff_mean": 0.01,
          "verdict": "better than the baseline",
          "look": {"date": "2026-12-01", "n_dates": 50, "dm": 2.314, "lag": 2, "next": "2027-06-01"},
          "calibration": [{"nominal": 0.68, "observed": 0.7, "lo": 0.6, "hi": 0.8},
                          {"nominal": 0.95, "observed": 0.94, "lo": 0.9, "hi": 0.97}]}
    h21 = dict(h5, n_dates=1, verdict="not shown to be better",
               look={"date": "2026-12-01", "n_dates": 1, "dm": None, "lag": None,
                     "next": "2027-06-01"},
               coverage68={"mean": 1.0, "lo": None, "hi": None},
               calibration=[{"nominal": 0.68, "observed": 1.0, "lo": None, "hi": None},
                            {"nominal": 0.95, "observed": None, "lo": None, "hi": None}])
    return {"rule": "dm-1", "as_of": "2026-12-04", "first_forecast_date": "2026-06-01",
            "horizons": {"5": h5, "21": h21}, "ungraded_matured": 3}


def before_first_look_scorecard():
    """The first forecast date is 2026-06-05, so the first look (2026-12-05) is after as_of."""
    sc = hand_scorecard()
    h5 = dict(sc["horizons"]["5"], n_dates=3, verdict="not shown to be better",
              look={"date": None, "n_dates": 0, "dm": None, "lag": None, "next": "2026-12-05"})
    return dict(sc, first_forecast_date="2026-06-05", horizons={"5": h5})


def dm_null_scorecard():
    sc = hand_scorecard()
    h5 = dict(sc["horizons"]["5"], verdict="not shown to be better",
              look={"date": "2026-12-01", "n_dates": 1, "dm": None, "lag": None, "next": "2027-06-01"})
    return dict(sc, horizons={"5": h5})


def make_index(scorecard, calendar=True):
    cal = {"as_of": "2026-12-04",
           "events": [{"date": "2026-12-16", "kind": "FOMC", "label": "Rate decision",
                       "source": "https://example.org/fomc"},
                      {"date": "2026-12-18", "kind": "OPEX", "label": "Monthly option expiry",
                       "source": ""}]} if calendar else None
    return {"schema": 1, "built_at": "2026-12-04T22:00:00Z", "as_of": "2026-12-04",
            "mode": "public", "model_version": "t", "panels": PANEL_IDS, "tickers": [],
            "warnings": [], "scorecard": scorecard, "calendar": cal}


@needs_node
def test_panels_run_against_a_fake_dom(tmp_path):
    common, scripts = write_js(tmp_path)
    empty_sc = build_scorecard(pd.DataFrame(columns=GRADE_COLUMNS), None, AS_OF, [])
    rng = np.random.default_rng(7)
    base = rng.normal(0, 0.01, 30)
    const = np.full(30, 0.001)
    b300 = np.random.default_rng(9).normal(0, 0.01, 300)
    cases = [
        {"name": "empty", "items": [], "index": make_index(None, calendar=False),
         "text": {"scorecard": ["Scorecard data is unavailable."]}},
        {"name": "scorecard_build_failed", "items": [],
         "index": make_index(dict(empty_sc, first_forecast_date="2026-11-03", horizons={})),
         "text": {"scorecard": ["Scorecard data is unavailable."]},
         "no_text": {"scorecard": ["Results are pending", "No forecasts have been logged"]}},
        {"name": "pending", "items": [null_item("AAA")],
         "index": make_index(dict(empty_sc, first_forecast_date="2026-12-04")),
         "text": {"scorecard": ["First forecast logged on 2026-12-04", "5 and 21 trading sessions"]},
         "no_text": {"scorecard": ["passed its outcome date", "Verdict", "0.00%"]}},
        {"name": "partial_horizon", "items": [],
         "index": make_index(dict(hand_scorecard(), ungraded_matured=0,
                                  horizons={"5": hand_scorecard()["horizons"]["5"]})),
         "text": {"scorecard": ["5 sessions", "No graded results yet for 21 sessions."]}},
        {"name": "null_blocks", "items": [null_item("AAA"), null_item("BBB")],
         "index": make_index(empty_sc), "text": {"scorecard": ["No forecasts have been logged yet."]},
         "no_text": {"scorecard": ["no grade"]}},
        {"name": "fallback", "items": [item_for(make_ctx(forecast=hand_forecast()))],
         "index": make_index(None),
         "text": {"bands": ["baseline used (model not available)"]},
         "no_text": {"bands": ["short history"]}},
        {"name": "kinds", "items": [item_for(make_ctx())],
         "index": dict(make_index(None), calendar={"as_of": "2026-12-04", "events": [
             {"date": "2026-12-16", "kind": "FOMC", "label": "a", "source": ""},
             {"date": "2026-12-17", "kind": "CPI", "label": "b", "source": ""},
             {"date": "2026-12-18", "kind": "NFP", "label": "c", "source": ""},
             {"date": "2026-12-19", "kind": "OPEX", "label": "d", "source": ""},
             {"date": "2026-12-20", "kind": "REBALANCE", "label": "e", "source": ""},
             {"date": "2026-12-21", "kind": "SHORT_INTEREST", "label": "f", "source": ""},
             {"date": "2026-12-22", "kind": "ODDKIND", "label": "g", "source": ""}]}),
         "expect": {"dates": ["Fed meeting", "CPI release", "Jobs report", "Option expiry",
                              "Index rebalance", "Short interest", "ODDKIND", "Ex-dividend",
                              "Earnings"]},
         "no_text": {"dates": ["EX_DIVIDEND", "SHORT_INTEREST", "REBALANCE", "FOMC"]}},
        {"name": "ungraded", "items": [null_item("AAA")],
         "index": make_index(dict(empty_sc, ungraded_matured=1)),
         "text": {"scorecard": ["1 logged forecast has passed its outcome date and has no grade yet."]}},
        {"name": "failed_item", "items": [null_item("AAA", ok=False)], "index": make_index(None)},
        {"name": "full_public",
         "items": [item_for(make_ctx()), item_for(make_ctx(kind="etf", ticker="ETF1", seed=2)),
                   item_for(make_ctx(n=30, ticker="BBB", seed=3))],
         "index": make_index(hand_scorecard()),
         "text": {"scorecard": ["3 logged forecasts have passed their outcome date and have no "
                                "grade yet.",
                                "The verdict is decided only on fixed look dates."]},
         "no_text": {"scorecard": ["does not change between them"]},
         "expect": {"scorecard": [
             "Verdict", "DM", "Dates at look", "Lag", "Next look",
             "better than the baseline (as of look 2026-12-01)", "2.31", "50", "2", "2027-06-01",
             "not shown to be better (as of look 2026-12-01)", "n/a"]}},
        {"name": "before_first_look", "items": [null_item("AAA")],
         "index": make_index(before_first_look_scorecard()),
         "expect": {"scorecard": ["not shown to be better (first look on 2026-12-05)", "n/a",
                                  "2026-12-05"]}},
        {"name": "dm_null", "items": [null_item("AAA")], "index": make_index(dm_null_scorecard()),
         "expect": {"scorecard": ["not shown to be better (as of look 2026-12-01)", "n/a", "1",
                                  "2027-06-01"]}},
        {"name": "full_local",
         "items": [item_for(make_ctx(mode="local")),
                   item_for(make_ctx(mode="local", kind="etf", ticker="ETF1", seed=2))],
         "index": make_index(hand_scorecard())},
        {"name": "thin_blocks",
         "items": [item_for(make_ctx(n=0, fundamentals=None, short_interest=None, forecast=None,
                                      grades=pd.DataFrame(columns=GRADE_COLUMNS)))],
         "index": make_index(empty_sc)},
        {"name": "corr_same", "corr": "CORR_SAME",
         "items": [returns_item("AAA", base), returns_item("BBB", base)], "index": make_index(None)},
        {"name": "corr_neg", "corr": "CORR_NEG",
         "items": [returns_item("AAA", base), returns_item("BBB", -base)], "index": make_index(None)},
        {"name": "corr_few", "corr": "CORR_FEW",
         "items": [returns_item("AAA", base[:10]), returns_item("BBB", base[:10])],
         "index": make_index(None)},
        {"name": "corr_offset", "corr": "CORR_OFFSET",
         "items": [returns_item("AAA", base), returns_item("BBB", base, offset=10)],
         "index": make_index(None)},
        {"name": "corr_const", "corr": "CORR_CONST",
         "items": [returns_item("AAA", const), returns_item("BBB", base)], "index": make_index(None)},
        {"name": "corr_const_self", "corr": "CORR_CONSTSELF",
         "items": [returns_item("AAA", const), returns_item("BBB", const)],
         "index": make_index(None)},
        # 300 common dates; the series differ (opposite sign) only on the first 48, so the last
        # 252 dates are identical (correlation 1.00) while all 300 together give less than 1
        {"name": "corr_window", "corr": "CORR_WINDOW",
         "items": [returns_item("AAA", b300),
                   returns_item("BBB", np.concatenate([-b300[:48], b300[48:]]))],
         "index": make_index(None)},
        {"name": "cells",
         "items": [dict(null_item("AAA"), panels={**null_item("AAA")["panels"], "positioning": {
             "status": "ok", "dtc": 5.0, "percentile": 50.0, "settlement": "2026-11-13",
             "warning": False, "reason": "", "text": ""}})],
         "index": make_index(None),
         "expect": {"positioning": ["-"],
                    "fair_value": ["Price vs base value", "Bear value vs price",
                                   "Base value vs price", "Bull value vs price"]}},
    ]
    cfg = {"common": str(common), "ids": PANEL_IDS, "scripts": {k: str(v) for k, v in scripts.items()},
           "cases": cases}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    harness = HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS).replace("__FAKE_CHART__", FAKE_CHART_JS)
    (tmp_path / "harness.js").write_text(harness, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    out = r.stdout
    assert "SD_OK" in out
    assert "CORR_SAME=1.00 DIAG=1.00" in out
    assert "CORR_NEG=-1.00 DIAG=1.00" in out
    assert "CORR_FEW=n/a DIAG=n/a" in out
    # the second series starts 10 dates later, so exactly 20 dates are common
    want = np.corrcoef(base[10:30], base[0:20])[0, 1]
    assert f"CORR_OFFSET={want:.2f} DIAG=1.00" in out
    # a constant series has no correlation with anything, itself included
    assert "CORR_CONST=n/a DIAG=n/a" in out
    assert "CORR_CONSTSELF=n/a DIAG=n/a" in out
    # only the last 252 common dates count (CORR_WINDOW in the risk script): identical there
    assert "CORR_WINDOW=1.00 DIAG=1.00" in out
    assert np.corrcoef(b300, np.concatenate([-b300[:48], b300[48:]]))[0, 1] < 0.99
    assert out.count("OK ") == len(cases) * len(PANEL_IDS) * 2
    # the calibration chart draws its interval bars behind the Observed and Nominal points (in
    # Chart.js a lower order is drawn on top)
    sets = [x for x in out.splitlines() if x.startswith("DATASETS ")]
    assert sets and all(
        x == "DATASETS Interval around observed:bar:order=1:showLine=undefined:radius=undefined|"
             "Observed:line:order=0:showLine=false:radius=5|"
             "Nominal:line:order=0:showLine=false:radius=5" for x in sets), sets
    # with the library present, the chart panels really did draw charts
    for pid in ("compare", "bands", "scorecard"):
        line = next(x for x in out.splitlines() if x.startswith(f"OK full_public {pid} chart=true"))
        assert not line.endswith("charts=0"), line


def test_the_risk_note_names_the_correlation_window():
    from panels import risk
    sentence = "Correlation uses the last 252 dates the tickers have in common (about one year)."
    assert sentence in risk.SCRIPT
    assert "Shown as n/a with fewer than 20 dates in common." in risk.SCRIPT
    stated = int(re.search(r"the last (\d+) dates", sentence).group(1))
    window = int(re.search(r"var CORR_WINDOW = (\d+);", risk.SCRIPT).group(1))
    assert stated == window == 252


# ---- radar: what the drawing says ------------------------------------------------------

RADAR_NOTE = ("Each line states a condition that is present or a date that is scheduled. None is "
              "a signal, and nothing here says what happens next.")
RADAR_NO_LIST = "The list-wide parts are not available here; they come with the nightly public build."
RADAR_EXPECTED = ("A model with exact ranges would put about 32% of tickers outside their 68% "
                  "range and about 5% outside their 95% range on an average day. On a day when the "
                  "whole market moves, many are outside together.")
RADAR_POINTER = "The Positioning tab shows the short-interest figures."
RADAR_MOVES_HEAD = "Outside their 95% range, largest move first (at most 50 shown)"
RADAR_NONE_PRESENT = "No listed condition is present for the chosen tickers."
RADAR_NOTHING_DATED = "Nothing dated in the next 14 days."
RADAR_LIST_FAILED = "The list-wide parts could not be loaded."
RADAR_STALE = "data as of {date}; its conditions are not listed until its prices are refreshed."
PICK = "Pick a ticker to see this panel."
RADAR_FORBIDDEN = ("buy", "sell", "buying", "selling", "price target", "squeeze", "breakout", "alert")
STALE_ROW = re.compile(r"^[A-Z0-9]+ \(as of ")
RADAR_BAD = re.compile(r"undefined|NaN|\bnull\b|Infinity|http|\[object")


def zr(ret, z, outside):
    return {"ret": ret, "z": z, "outside": outside}


def rblock(**over):
    b = {"move": None, "prev": None, "rise": None,
         "extreme": {"high": False, "low": False, "high_sessions": 0, "low_sessions": 0,
                     "sessions": 0},
         "earnings": None, "ex_dividend": None, "short_top_tenth": False, "conditions": []}
    b.update(over)
    return b


def ritem(ticker, block, kind="stock"):
    it = null_item(ticker)
    it["kind"] = kind
    it["panels"] = dict(it["panels"], radar=block)
    return it


def radar_aaa():
    return ritem("AAA", rblock(
        move=zr(0.0412, 2.614, 95), prev=zr(0.004, 0.4, 0), rise=zr(0.05, 1.2, 0),
        extreme={"high": True, "low": False, "high_sessions": 4, "low_sessions": 0, "sessions": 149},
        earnings={"date": "2026-12-09", "weekdays": 3, "typical": {"median": 0.035, "count": 4}},
        ex_dividend="2026-12-11", conditions=["EARNINGS_SOON", "HIGH_52W"]))


def radar_etf():
    return ritem("ETF1", rblock(move=zr(-0.011, 0.74, 0), prev=zr(0.002, 0.2, 0),
                                ex_dividend="2026-12-18"), kind="etf")


def radar_bbb_everything():
    return ritem("BBB", rblock(
        move=zr(0.1, 3.0, 95), prev=zr(0.09, 2.8, 95), rise=zr(0.12, 3.4, 95),
        extreme={"high": True, "low": True, "high_sessions": 1, "low_sessions": 3, "sessions": 149},
        earnings={"date": "2026-12-07", "weekdays": 1, "typical": None},
        short_top_tenth=True,
        conditions=["EARNINGS_SOON", "HIGH_52W", "LOW_52W", "OUTSIDE_TWICE",
                    "CROWDED_SHORT_RISING"]))


def radar_list(**over):
    r = {"as_of": "2026-12-04", "tickers": 3, "outside68": 2, "outside95": 1,
         "moves": [{"ticker": "BBB", "ret": -0.0623, "z": 3.109},
                   {"ticker": "AAA", "ret": 0.0412, "z": 2.614}],
         "conditions": [{"ticker": "AAA", "kind": "EARNINGS_SOON"},
                        {"ticker": "BBB", "kind": "EARNINGS_SOON"},
                        {"ticker": "AAA", "kind": "HIGH_52W"}],
         "earnings": [{"ticker": "AAA", "date": "2026-12-09"},
                      {"ticker": "BBB", "date": "2026-12-09"}],
         "ex_dividends": [{"ticker": "AAA", "date": "2026-12-11"}]}
    r.update(over)
    return r


def radar_index(radar, events=None, as_of="2026-12-04", calendar=True):
    idx = make_index(None, calendar=False)
    idx["as_of"] = as_of
    idx["radar"] = radar
    if calendar:
        idx["calendar"] = {"as_of": as_of, "events": events if events is not None else [
            {"date": "2026-12-19", "kind": "OPEX", "label": "Monthly option expiry", "source": ""},
            {"date": "2026-12-16", "kind": "FOMC", "label": "Rate decision", "source": ""},
            {"date": "2026-12-04", "kind": "NFP", "label": "Jobs report", "source": ""}]}
    return idx


RADAR_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: "radar.js" });
function flat(node, out) {
  if (node._text) { out.push([node.tagName, node.className, node._text]); }
  node.children.forEach(function (c) { flat(c, out); });
  return out;
}
var results = {};
cfg.cases.forEach(function (c) {
  var el = new Node("section"), body = new Node("div"); body.className = "panel-body"; el.appendChild(body);
  try {
    panels.radar(el, c.items, c.index);
    var first = flat(el, []);
    body.appendChild(new Node("p"));            // something left over from an earlier drawing
    panels.radar(el, c.items, c.index);
    var second = flat(el, []);
    results[c.name] = { nodes: first, redraw_same: JSON.stringify(first) === JSON.stringify(second) };
  } catch (e) { results[c.name] = { error: String(e) }; }
});
console.log(JSON.stringify(results));
"""


def exdiv_rows(date, count, first, reverse=False):
    """`count` ex-dividend rows on one date for the made-up tickers ZZ<first>, ZZ<first + 1>, ..."""
    rows = [{"ticker": f"ZZ{n:02d}", "date": date} for n in range(first, first + count)]
    return rows[::-1] if reverse else rows


def radar_cases():
    main_items = [radar_aaa(), radar_etf()]
    window_events = [
        {"date": "2027-01-09", "kind": "X", "label": "Too far", "source": ""},
        {"date": "2027-01-08", "kind": "X", "label": "Last day in", "source": ""},
        {"date": "2026-12-25", "kind": "X", "label": "On as-of day", "source": ""},
        {"date": "2026-12-26", "kind": "X", "label": "First day in", "source": ""},
        {"date": "2026-12-24", "kind": "X", "label": "Day before", "source": ""}]
    window_item = ritem("AAA", rblock(
        earnings={"date": "2027-01-12", "weekdays": 11, "typical": None},
        ex_dividend="2027-01-01"))
    all_kinds = radar_list(conditions=[
        {"ticker": "AAA", "kind": "CROWDED_SHORT_RISING"}, {"ticker": "BBB", "kind": "LOW_52W"},
        {"ticker": "AAA", "kind": "OUTSIDE_TWICE"}, {"ticker": "BBB", "kind": "HIGH_52W"},
        {"ticker": "ETF1", "kind": "EARNINGS_SOON"}, {"ticker": "ZZQQ", "kind": "LOW_52W"},
        {"ticker": "AAA", "kind": "MADE_UP_KIND"}])
    garbage_items = [
        ritem("AAA", {"move": {"ret": "x", "z": None, "outside": 7}, "conditions": "EARNINGS_SOON",
                      "earnings": {"date": 5}, "extreme": None}),
        ritem("BBB", rblock(conditions=["EARNINGS_SOON", "WHATEVER", "CROWDED_SHORT_RISING"],
                            move=zr(0.01, 1.0, 12)))]
    garbage_index = {"as_of": 20261204, "calendar": {"events": [None, 3, {"date": "bad"},
                                                                 {"date": "2026-12-10"}]},
                     "radar": {"tickers": 3, "moves": "no",
                               "conditions": [None, {"kind": "X"}, {"ticker": 3}],
                               "earnings": [None]}}
    # a ticker whose prices were not refreshed keeps its own, older last session
    stale_fresh = ritem("AAA", rblock(move=zr(0.02, 1.2, 68), extreme={
        "high": True, "low": False, "high_sessions": 2, "low_sessions": 0, "sessions": 100},
        conditions=["HIGH_52W"]))
    stale_old = dict(ritem("BBB", rblock(
        move=zr(0.1, 3.0, 95), earnings={"date": "2026-12-09", "weekdays": 3, "typical": None},
        extreme={"high": True, "low": False, "high_sessions": 1, "low_sessions": 0, "sessions": 100},
        conditions=["EARNINGS_SOON", "HIGH_52W"])), as_of="2026-12-02")
    no_date_item = ritem("ZZQQ", rblock(
        move=zr(0.01, 0.5, 0), conditions=["OUTSIDE_TWICE"]))
    del no_date_item["as_of"]
    failed_file = null_item("ZZBLK", ok=False)
    del failed_file["as_of"]
    return [
        {"name": "main", "items": main_items, "index": radar_index(radar_list())},
        # the list-wide ex-dividend dates (rows unsorted on purpose, and the same date in two rows)
        {"name": "exdiv_grouping", "items": main_items, "index": radar_index(radar_list(ex_dividends=[
            {"ticker": "ETF2", "date": "2026-12-14"}, {"ticker": "ZZQQ", "date": "2026-12-11"},
            {"ticker": "BBB", "date": "2026-12-12"}, {"ticker": "AAA", "date": "2026-12-11"},
            {"ticker": "ETF1", "date": "2026-12-11"}, {"ticker": "AAA", "date": "2026-12-12"}]))},
        {"name": "exdiv_forty", "items": main_items,
         "index": radar_index(radar_list(ex_dividends=exdiv_rows("2026-12-08", 40, 1, reverse=True)))},
        {"name": "exdiv_forty_one", "items": main_items,
         "index": radar_index(radar_list(ex_dividends=exdiv_rows("2026-12-08", 41, 1, reverse=True)))},
        {"name": "exdiv_cap_in_the_second_date", "items": main_items, "index": radar_index(
            radar_list(ex_dividends=exdiv_rows("2026-12-09", 15, 31) + exdiv_rows("2026-12-08", 30, 1)))},
        {"name": "exdiv_cap_at_a_date_edge", "items": main_items, "index": radar_index(
            radar_list(ex_dividends=exdiv_rows("2026-12-09", 3, 41) + exdiv_rows("2026-12-08", 40, 1)))},
        {"name": "exdiv_missing", "items": main_items, "index": radar_index(
            {k: v for k, v in radar_list().items() if k != "ex_dividends"})},
        {"name": "exdiv_empty", "items": main_items,
         "index": radar_index(radar_list(ex_dividends=[]))},
        {"name": "exdiv_text", "items": main_items,
         "index": radar_index(radar_list(ex_dividends="2026-12-11: AAA"))},
        {"name": "exdiv_null", "items": main_items,
         "index": radar_index(radar_list(ex_dividends=None))},
        {"name": "exdiv_bad_rows", "items": main_items, "index": radar_index(radar_list(ex_dividends=[
            None, 5, "AAA", [], {"ticker": "AAA"}, {"date": "2026-12-10"},
            {"ticker": 3, "date": "2026-12-10"}, {"ticker": "AAA", "date": 20261210},
            {"ticker": "", "date": "2026-12-10"}, {"ticker": "AAA", "date": "soon"},
            {"ticker": "ETF2", "date": "2026-12-10"}, {"ticker": "BBB", "date": "2026-12-10"}]))},
        {"name": "exdiv_all_bad_rows", "items": main_items, "index": radar_index(radar_list(
            ex_dividends=[None, 5, {"ticker": "AAA"}, {"ticker": 3, "date": "2026-12-10"}]))},
        {"name": "exdiv_no_earnings", "items": main_items, "index": radar_index(radar_list(
            earnings=[], ex_dividends=[{"ticker": "BBB", "date": "2026-12-10"}]))},
        {"name": "no_list", "items": main_items, "index": radar_index(None)},
        {"name": "list_missing", "items": main_items,
         "index": {k: v for k, v in radar_index(None).items() if k != "radar"}},
        {"name": "zero_tickers", "items": main_items,
         "index": radar_index(radar_list(tickers=0, outside68=0, outside95=0, moves=[]))},
        {"name": "list_not_an_object", "items": main_items, "index": radar_index("a text")},
        {"name": "list_is_a_list", "items": main_items, "index": radar_index([1, 2])},
        {"name": "block_null", "items": [radar_aaa(), ritem("BBB", None)],
         "index": radar_index(radar_list())},
        {"name": "failed_item", "items": [null_item("BBB", ok=False)],
         "index": radar_index(radar_list())},
        {"name": "move_null", "items": [ritem("BBB", rblock(
            conditions=["EARNINGS_SOON"],
            earnings={"date": "2026-12-09", "weekdays": 3, "typical": None}))],
         "index": radar_index(radar_list())},
        {"name": "no_items", "items": [], "index": radar_index(radar_list())},
        {"name": "everything", "items": [radar_bbb_everything()], "index": radar_index(all_kinds)},
        {"name": "window", "items": [window_item],
         "index": radar_index(radar_list(), events=window_events, as_of="2026-12-25")},
        {"name": "no_calendar", "items": [radar_etf()],
         "index": radar_index(radar_list(), calendar=False)},
        {"name": "nothing_dated", "items": [ritem("BBB", rblock(move=zr(0.0, 0.0, 0)))],
         "index": radar_index(radar_list(), events=[])},
        {"name": "rounding", "items": [
            ritem("AAA", rblock(move=zr(-0.0004, 0.05, 0))),
            ritem("BBB", rblock(move=zr(0.0004, 1.0, 0))),
            ritem("ETF1", rblock(move=zr(-0.0231, 1.2, 68)), kind="etf")],
         "index": radar_index(None)},
        {"name": "garbage", "items": garbage_items, "index": garbage_index},
        {"name": "no_index_radar_empty_index", "items": main_items, "index": {}},
        {"name": "moves_empty", "items": main_items,
         "index": radar_index(radar_list(moves=[]))},
        {"name": "no_list_local", "items": main_items,
         "index": dict(radar_index(None), mode="local")},
        {"name": "list_missing_local", "items": main_items,
         "index": {k: v for k, v in dict(radar_index(None), mode="local").items() if k != "radar"}},
        {"name": "stale_and_fresh", "items": [stale_fresh, stale_old],
         "index": radar_index(radar_list())},
        {"name": "stale_only", "items": [stale_old], "index": radar_index(radar_list())},
        {"name": "fresh_no_conditions", "items": [ritem("AAA", rblock(move=zr(0.01, 0.5, 0))),
                                                  ritem("BBB", rblock(move=zr(-0.01, 0.5, 0)))],
         "index": radar_index(radar_list())},
        {"name": "no_item_date", "items": [no_date_item], "index": radar_index(radar_list())},
        {"name": "stale_failed_file", "items": [failed_file],
         "index": radar_index(radar_list())},
        {"name": "stale_index_without_date", "items": [stale_old],
         "index": {k: v for k, v in radar_index(radar_list()).items() if k != "as_of"}},
    ]


@pytest.fixture(scope="module")
def radar_out(tmp_path_factory):
    if NODE is None:
        pytest.skip("node is not on PATH")
    from panels import radar as radar_module
    tmp = tmp_path_factory.mktemp("radar_js")
    common = write_common(tmp)
    script = tmp / "radar.js"
    script.write_text(script_body(radar_module.template), encoding="utf-8")
    cfg = {"common": str(common), "script": str(script), "cases": radar_cases()}
    (tmp / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp / "harness.js").write_text(RADAR_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                    encoding="utf-8")
    r = subprocess.run([NODE, str(tmp / "harness.js"), str(tmp / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp)
    assert r.returncode == 0, r.stderr + r.stdout
    out = json.loads(r.stdout)
    for name, res in out.items():
        assert "error" not in res, (name, res["error"])
        assert res["redraw_same"], name
    return out


def rnodes(out, name):
    return [tuple(n) for n in out[name]["nodes"]]


def rtexts(out, name):
    return [t for _tag, _cls, t in rnodes(out, name)]


def ticker_cells(nodes):
    """The cells of the "Your tickers" table: those before the "Conditions present" heading."""
    end = next(i for i, n in enumerate(nodes) if n == ("h3", "", "Conditions present"))
    return [n for n in nodes[:end] if n[0] == "td"]


MAIN_TOP = [
    ("p", "caption", RADAR_NOTE),
    ("h3", "", "Your tickers"),
    ("th", "", "Ticker"), ("th", "", "Last session"), ("th", "", "Size"), ("th", "", "Range"),
    ("td", "", "AAA"), ("td", "pos", "+4.1%"), ("td", "", "2.61 times its one-day sigma"),
    ("td", "", "outside its 95% range"),
    ("td", "", "ETF1"), ("td", "neg", "-1.1%"), ("td", "", "0.74 times its one-day sigma"),
    ("td", "", "inside its 68% range"),
    ("h3", "", "Conditions present"),
    ("p", "", "AAA: earnings expected 2026-12-09, in 3 weekdays. Typical two-session move at past "
              "reports: 3.5% (median of 4)."),
    ("p", "", "AAA: closed at its highest adjusted close of the last 252 sessions. That was so on "
              "4 of 149 sessions in the history shown."),
    ("h3", "", "Coming up (14 days)"),
    ("p", "", "2026-12-09: AAA earnings expected"),
    ("p", "", "2026-12-11: AAA ex-dividend date"),
    ("p", "", "2026-12-16: Rate decision"),
    ("p", "", "2026-12-18: ETF1 ex-dividend date"),
]

MAIN_LIST = [
    ("h3", "", "Across the list (as of 2026-12-04)"),
    ("p", "", "2 of 3 tickers moved outside their own 68% one-day range and 1 outside their 95% "
              "range."),
    ("p", "", RADAR_EXPECTED),
    ("h3", "", RADAR_MOVES_HEAD),
    ("th", "", "Ticker"), ("th", "", "Last session"), ("th", "", "Size"),
    ("td", "", "BBB"), ("td", "neg", "-6.2%"), ("td", "", "3.11 times"),
    ("td", "", "AAA"), ("td", "pos", "+4.1%"), ("td", "", "2.61 times"),
    ("h3", "", "Conditions across the list"),
    ("p", "", "Earnings within five weekdays: AAA, BBB"),
    ("p", "", "At a 252-session high: AAA"),
    ("h3", "", "Earnings expected in the next 14 days"),
    ("p", "", "2026-12-09: AAA, BBB"),
]


@needs_node
def test_radar_main_view_text_and_order_exactly(radar_out):
    assert rnodes(radar_out, "main") == MAIN_TOP + MAIN_LIST + exdiv_nodes("2026-12-11: AAA")


EXDIV_HEAD = "Ex-dividend dates in the next 14 days"
ZZ_01_10 = "ZZ01, ZZ02, ZZ03, ZZ04, ZZ05, ZZ06, ZZ07, ZZ08, ZZ09, ZZ10"
ZZ_11_20 = "ZZ11, ZZ12, ZZ13, ZZ14, ZZ15, ZZ16, ZZ17, ZZ18, ZZ19, ZZ20"
ZZ_21_30 = "ZZ21, ZZ22, ZZ23, ZZ24, ZZ25, ZZ26, ZZ27, ZZ28, ZZ29, ZZ30"
ZZ_31_40 = "ZZ31, ZZ32, ZZ33, ZZ34, ZZ35, ZZ36, ZZ37, ZZ38, ZZ39, ZZ40"


def exdiv_nodes(*lines):
    """The nodes of the ex-dividend part: its heading, then one line per text."""
    return [("h3", "", EXDIV_HEAD)] + [("p", "", s) for s in lines]


@needs_node
def test_radar_ex_dividend_dates_are_grouped_by_date_with_tickers_in_alphabetical_order(radar_out):
    # rows came in with the dates and the tickers out of order; the part follows the earnings part
    assert rnodes(radar_out, "exdiv_grouping") == MAIN_TOP + MAIN_LIST + exdiv_nodes(
        "2026-12-11: AAA, ETF1, ZZQQ", "2026-12-12: AAA, BBB", "2026-12-14: ETF2")


@needs_node
def test_radar_ex_dividend_dates_show_at_most_forty_tickers_and_say_how_many_more(radar_out):
    first_forty = ", ".join([ZZ_01_10, ZZ_11_20, ZZ_21_30, ZZ_31_40])
    assert first_forty.count("ZZ") == 40
    # exactly forty: all shown and no last line
    assert rnodes(radar_out, "exdiv_forty") == MAIN_TOP + MAIN_LIST + exdiv_nodes("2026-12-08: " + first_forty)
    # forty-one: forty shown, in date then alphabetical order, and the rest counted
    assert rnodes(radar_out, "exdiv_forty_one") == MAIN_TOP + MAIN_LIST + exdiv_nodes(
        "2026-12-08: " + first_forty, "and 1 more")
    # the cut falls inside the second date: its line is shortened, the five left over are counted
    assert rnodes(radar_out, "exdiv_cap_in_the_second_date") == MAIN_TOP + MAIN_LIST + exdiv_nodes(
        "2026-12-08: " + ", ".join([ZZ_01_10, ZZ_11_20, ZZ_21_30]), "2026-12-09: " + ZZ_31_40, "and 5 more")
    # the cut falls between two dates: the second date has no line, its three tickers are counted
    assert rnodes(radar_out, "exdiv_cap_at_a_date_edge") == MAIN_TOP + MAIN_LIST + exdiv_nodes(
        "2026-12-08: " + first_forty, "and 3 more")


@needs_node
def test_radar_ex_dividend_dates_draw_nothing_when_the_list_is_missing_or_empty(radar_out):
    for name in ("exdiv_missing", "exdiv_empty", "exdiv_text", "exdiv_null", "exdiv_all_bad_rows"):
        assert rnodes(radar_out, name) == MAIN_TOP + MAIN_LIST, name
        assert EXDIV_HEAD not in rtexts(radar_out, name), name


@needs_node
def test_radar_ex_dividend_dates_skip_rows_without_a_text_ticker_and_a_dated_text_date(radar_out):
    assert rnodes(radar_out, "exdiv_bad_rows") == MAIN_TOP + MAIN_LIST + exdiv_nodes("2026-12-10: BBB, ETF2")


@needs_node
def test_radar_ex_dividend_dates_come_after_the_conditions_when_there_are_no_earnings(radar_out):
    assert rnodes(radar_out, "exdiv_no_earnings") == MAIN_TOP + MAIN_LIST[:-2] + exdiv_nodes("2026-12-10: BBB")
    assert "Earnings expected in the next 14 days" not in rtexts(radar_out, "exdiv_no_earnings")


@needs_node
def test_radar_without_a_list_keeps_the_ticker_parts_and_says_why(radar_out):
    # on the public page the file could not be loaded; only the local server has an empty one
    for name in ("no_list", "list_missing", "zero_tickers", "list_not_an_object", "list_is_a_list"):
        got = rnodes(radar_out, name)
        assert got == MAIN_TOP + [("p", "muted", RADAR_LIST_FAILED)], name
        assert not any(t.startswith("Across the list") for t in rtexts(radar_out, name)), name
    for name in ("no_list_local", "list_missing_local"):
        got = rnodes(radar_out, name)
        assert got == MAIN_TOP + [("p", "muted", RADAR_NO_LIST)], name
        assert RADAR_LIST_FAILED not in rtexts(radar_out, name), name
    assert RADAR_NO_LIST not in rtexts(radar_out, "no_list")
    assert RADAR_LIST_FAILED == "The list-wide parts could not be loaded."


@needs_node
def test_radar_a_bare_index_does_not_throw_and_dates_nothing(radar_out):
    got = rnodes(radar_out, "no_index_radar_empty_index")
    assert got[:14] == MAIN_TOP[:14]
    assert ("p", "", RADAR_NOTHING_DATED) in got and got[-1] == ("p", "muted", RADAR_LIST_FAILED)


@needs_node
def test_radar_item_with_no_block_gets_na_cells(radar_out):
    got = rnodes(radar_out, "block_null")
    rows = ticker_cells(got)
    assert rows[-4:] == [("td", "", "BBB"), ("td", "", "n/a"), ("td", "", "n/a"),
                         ("td", "", "n/a")]
    assert rnodes(radar_out, "failed_item")[6:10] == [("td", "", "BBB"), ("td", "", "n/a"),
                                                       ("td", "", "n/a"), ("td", "", "n/a")]
    # the other ticker's lines are unchanged
    assert MAIN_TOP[15] in got and MAIN_TOP[16] in got


@needs_node
def test_radar_failed_item_has_no_condition_lines(radar_out):
    assert RADAR_NONE_PRESENT in rtexts(radar_out, "failed_item")


@needs_node
def test_radar_move_null_gives_na_cells_but_keeps_its_conditions(radar_out):
    got = rnodes(radar_out, "move_null")
    assert ticker_cells(got) == [("td", "", "BBB"), ("td", "", "n/a"), ("td", "", "n/a"),
                                 ("td", "", "n/a")]
    assert ("p", "", "BBB: earnings expected 2026-12-09, in 3 weekdays.") in got
    assert ("p", "", "2026-12-09: BBB earnings expected") in got


@needs_node
def test_radar_no_chosen_ticker_is_the_pick_a_ticker_line_alone(radar_out):
    assert rnodes(radar_out, "no_items") == [("p", "", PICK)]


@needs_node
def test_radar_every_condition_line_and_the_singular_weekday(radar_out):
    got = rtexts(radar_out, "everything")
    assert got[got.index("Conditions present") + 1: got.index("Coming up (14 days)")] == [
        "BBB: earnings expected 2026-12-07, in 1 weekday.",
        "BBB: closed at its highest adjusted close of the last 252 sessions. That was so on 1 of "
        "149 sessions in the history shown.",
        "BBB: closed at its lowest adjusted close of the last 252 sessions. That was so on 3 of "
        "149 sessions in the history shown.",
        "BBB: moved outside its own 95% one-day range on each of the last two sessions.",
        "BBB: days to cover in the top tenth of the screened stocks in the short-interest file, "
        "and up 12.0% over five sessions, outside its own 95% five-session range. "
        + RADAR_POINTER]
    # the typical move is left out when the block has none
    assert not any("Typical" in t for t in got)


@needs_node
def test_radar_conditions_across_the_list_by_kind_in_the_fixed_order(radar_out):
    got = rtexts(radar_out, "everything")
    start = got.index("Conditions across the list")
    assert got[start: start + 6] == [
        "Conditions across the list",
        "Earnings within five weekdays: ETF1",
        "At a 252-session high: BBB",
        "At a 252-session low: BBB, ZZQQ",
        "Outside the 95% range twice running: AAA",
        "Crowded short and rising: AAA"]
    assert not any("MADE_UP_KIND" in t for t in got)


@needs_node
def test_radar_coming_up_window_is_after_as_of_through_fourteen_days(radar_out):
    got = rtexts(radar_out, "window")
    start = got.index("Coming up (14 days)")
    assert got[start + 1: start + 5] == [
        "2026-12-26: First day in", "2027-01-01: AAA ex-dividend date", "2027-01-08: Last day in",
        "Across the list (as of 2026-12-04)"]
    assert "2026-12-25: On as-of day" not in got and "2027-01-09: Too far" not in got
    assert "2026-12-24: Day before" not in got
    assert "2027-01-12: AAA earnings expected" not in got     # 18 days after the index date


@needs_node
def test_radar_nothing_dated_says_so(radar_out):
    assert RADAR_NOTHING_DATED in rtexts(radar_out, "nothing_dated")
    assert RADAR_NOTHING_DATED in rtexts(radar_out, "garbage")
    got = rtexts(radar_out, "no_calendar")                   # a fund's own date still counts
    assert "2026-12-18: ETF1 ex-dividend date" in got and RADAR_NOTHING_DATED not in got


@needs_node
def test_radar_no_condition_present_line(radar_out):
    assert RADAR_NONE_PRESENT in rtexts(radar_out, "nothing_dated")
    assert RADAR_NONE_PRESENT in rtexts(radar_out, "garbage")


@needs_node
def test_radar_a_stale_tickers_row_says_its_date_and_lists_no_conditions(radar_out):
    got = rnodes(radar_out, "stale_and_fresh")
    stand_in = "BBB: " + RADAR_STALE.replace("{date}", "2026-12-02")
    assert ticker_cells(got) == [
        ("td", "", "AAA"), ("td", "pos", "+2.0%"), ("td", "", "1.20 times its one-day sigma"),
        ("td", "", "outside its 68% range"),
        ("td", "", "BBB (as of 2026-12-02)"), ("td", "pos", "+10.0%"),
        ("td", "", "3.00 times its one-day sigma"), ("td", "", "outside its 95% range")]
    start = got.index(("h3", "", "Conditions present"))
    end = got.index(("h3", "", "Coming up (14 days)"))
    assert got[start + 1: end] == [
        ("p", "", "AAA: closed at its highest adjusted close of the last 252 sessions. That was so "
                  "on 2 of 100 sessions in the history shown."),
        ("p", "", stand_in)]
    assert stand_in == ("BBB: data as of 2026-12-02; its conditions are not listed until its "
                        "prices are refreshed.")
    texts = rtexts(radar_out, "stale_and_fresh")
    assert RADAR_NONE_PRESENT not in texts
    assert not any(t.startswith("BBB: earnings") or t.startswith("BBB: closed") for t in texts)
    assert "2026-12-09: BBB earnings expected" in texts      # "Coming up" is unchanged


@needs_node
def test_radar_a_stale_ticker_alone_still_says_something_in_place_of_its_conditions(radar_out):
    got = rtexts(radar_out, "stale_only")
    assert got[got.index("Conditions present") + 1] == (
        "BBB: data as of 2026-12-02; its conditions are not listed until its prices are refreshed.")
    assert RADAR_NONE_PRESENT not in got


@needs_node
def test_radar_fresh_tickers_without_conditions_keep_the_none_present_line(radar_out):
    got = rtexts(radar_out, "fresh_no_conditions")
    assert got[got.index("Conditions present") + 1] == RADAR_NONE_PRESENT
    assert not any(STALE_ROW.match(t) or "data as of" in t for t in got)


@needs_node
def test_radar_an_item_with_no_date_or_an_index_with_no_date_is_not_stale(radar_out):
    got = rnodes(radar_out, "no_item_date")
    assert ("td", "", "ZZQQ") in got and not any(STALE_ROW.match(t) for _a, _b, t in got)
    assert ("p", "", "ZZQQ: moved outside its own 95% one-day range on each of the last two "
            "sessions.") in got
    got = rnodes(radar_out, "stale_failed_file")
    assert ticker_cells(got) == [("td", "", "ZZBLK"), ("td", "", "n/a"), ("td", "", "n/a"),
                                 ("td", "", "n/a")]
    assert ("p", "", RADAR_NONE_PRESENT) in got
    got = rnodes(radar_out, "stale_index_without_date")
    assert ("td", "", "BBB") in got and not any("data as of" in t for _a, _b, t in got)


@needs_node
def test_radar_percent_signs_and_classes(radar_out):
    cells = [n for n in rnodes(radar_out, "rounding") if n[0] == "td"]
    assert cells == [
        ("td", "", "AAA"), ("td", "", "0.0%"), ("td", "", "0.05 times its one-day sigma"),
        ("td", "", "inside its 68% range"),
        ("td", "", "BBB"), ("td", "", "0.0%"), ("td", "", "1.00 times its one-day sigma"),
        ("td", "", "inside its 68% range"),
        ("td", "", "ETF1"), ("td", "neg", "-2.3%"), ("td", "", "1.20 times its one-day sigma"),
        ("td", "", "outside its 68% range")]


@needs_node
def test_radar_odd_values_draw_no_bad_text(radar_out):
    got = rnodes(radar_out, "garbage")
    cells = [n for n in got if n[0] == "td"]
    assert cells[:4] == [("td", "", "AAA"), ("td", "", "n/a"), ("td", "", "n/a"), ("td", "", "n/a")]
    assert cells[4] == ("td", "", "BBB") and cells[5] == ("td", "pos", "+1.0%")
    assert cells[7] == ("td", "", "n/a")                      # an outside value of 12 is unknown


@needs_node
def test_radar_texts_hold_no_bad_token_and_no_advice_words(radar_out):
    for name in radar_out:
        for text in rtexts(radar_out, name):
            assert not RADAR_BAD.search(text), (name, text)
            low = text.replace(RADAR_NOTE, "").lower()
            for word in RADAR_FORBIDDEN:
                assert word not in low, (name, word, text)
            assert "signal" not in low, (name, text)
    # the one sentence that may say "signal" is the note, and it is drawn first
    assert rtexts(radar_out, "main")[0] == RADAR_NOTE


@needs_node
def test_radar_every_text_is_ascii_and_has_no_arrow_pair(radar_out):
    for name in radar_out:
        for text in rtexts(radar_out, name):
            assert text.isascii(), (name, text)
            assert "->" not in text and "=>" not in text and "<-" not in text


@needs_node
def test_radar_moves_heading_sits_before_the_moves_table_only_when_it_is_drawn(radar_out):
    main = rnodes(radar_out, "main")
    i = main.index(("h3", "", RADAR_MOVES_HEAD))
    assert main[i - 1] == ("p", "", RADAR_EXPECTED) and main[i + 1] == ("th", "", "Ticker")
    for name in ("moves_empty", "no_list", "list_missing", "zero_tickers", "garbage"):
        assert RADAR_MOVES_HEAD not in rtexts(radar_out, name), name
    assert RADAR_EXPECTED in rtexts(radar_out, "moves_empty")        # the rest of the list shows


@needs_node
def test_radar_no_text_says_what_studies_found_or_how_shorted_stocks_fared(radar_out):
    for name in radar_out:
        for text in rtexts(radar_out, name):
            assert "Published studies" not in text and "lagged" not in text, (name, text)
    assert ("p", "", "BBB: days to cover in the top tenth of the screened stocks in the "
            "short-interest file, and up 12.0% over five "
            "sessions, outside its own 95% five-session range. " + RADAR_POINTER) in rnodes(
                radar_out, "everything")


def test_radar_moves_heading_states_the_build_cap():
    import build
    from panels import radar as radar_module
    assert str(build.RADAR_MOVES_MAX) in radar_module.MOVES_HEAD


def test_radar_constants_are_in_the_script_verbatim_and_the_script_has_no_arrow_pairs():
    from panels import radar as radar_module
    assert radar_module.NOTE == RADAR_NOTE
    assert radar_module.NO_LIST == RADAR_NO_LIST
    assert radar_module.EXPECTED == RADAR_EXPECTED
    assert radar_module.POSITIONING_POINTER == RADAR_POINTER
    assert radar_module.MOVES_HEAD == RADAR_MOVES_HEAD
    assert radar_module.STALE_TEXT == RADAR_STALE
    assert radar_module.LIST_FAILED == RADAR_LIST_FAILED
    assert not hasattr(radar_module, "SHORT_TEXT")
    for text in (RADAR_NOTE, RADAR_NO_LIST, RADAR_EXPECTED, RADAR_POINTER, RADAR_MOVES_HEAD,
                 RADAR_STALE, RADAR_LIST_FAILED):
        assert json.dumps(text) in radar_module.SCRIPT
    source = Path(radar_module.__file__).read_text(encoding="utf-8")
    for text in (radar_module.SCRIPT, radar_module.template, source):
        assert "Published studies" not in text and "lagged" not in text
    for pair in ("->", "=>", "<-"):
        assert pair not in radar_module.SCRIPT and pair not in radar_module.template
    assert radar_module.SCRIPT.isascii()
    low = radar_module.SCRIPT.lower().replace(json.dumps(RADAR_NOTE).lower(), "")
    for word in RADAR_FORBIDDEN + ("signal",):
        assert word not in low, word
    for phrase in ("innerhtml", "outerhtml", "insertadjacenthtml", "document.write"):
        assert phrase not in radar_module.SCRIPT.lower()


# ---- positioning: the studies note belongs to the panel, not to a ticker -----------------

POSITIONING_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: "positioning.js" });
function flat(node, out) {
  if (node._text) { out.push([node.tagName, node.className, node._text]); }
  node.children.forEach(function (c) { flat(c, out); });
  return out;
}
var results = {};
cfg.cases.forEach(function (c) {
  var el = new Node("section"), body = new Node("div"); body.className = "panel-body"; el.appendChild(body);
  try {
    panels.positioning(el, c.items, {});
    var first = flat(el, []);
    panels.positioning(el, c.items, {});
    results[c.name] = { nodes: first, redraw_same: JSON.stringify(first) === JSON.stringify(flat(el, [])) };
  } catch (e) { results[c.name] = { error: String(e) }; }
});
console.log(JSON.stringify(results));
"""


def positioning_item(ticker, warned):
    b = {"status": "ok", "dtc": 96.0 if warned else 4.0, "percentile": 95.0 if warned else 40.0,
         "settlement": "2026-11-13", "warning": warned, "reason": "",
         "text": WARNING if warned else ""}
    it = null_item(ticker)
    it["panels"] = dict(it["panels"], positioning=b)
    return it


@pytest.fixture(scope="module")
def positioning_out(tmp_path_factory):
    if NODE is None:
        pytest.skip("node is not on PATH")
    from panels import positioning as module
    tmp = tmp_path_factory.mktemp("positioning_js")
    common = write_common(tmp)
    script = tmp / "positioning.js"
    script.write_text(script_body(module.template), encoding="utf-8")
    cases = [{"name": "one_warned", "items": [positioning_item("AAA", True)]},
             {"name": "two_warned", "items": [positioning_item("AAA", True),
                                              positioning_item("BBB", True)]},
             {"name": "none_warned", "items": [positioning_item("AAA", False)]},
             {"name": "mixed", "items": [positioning_item("AAA", False),
                                         positioning_item("BBB", True)]},
             {"name": "no_ticker", "items": []}]
    cfg = {"common": str(common), "script": str(script), "cases": cases}
    (tmp / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp / "harness.js").write_text(POSITIONING_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                    encoding="utf-8")
    r = subprocess.run([NODE, str(tmp / "harness.js"), str(tmp / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp)
    assert r.returncode == 0, r.stderr + r.stdout
    out = json.loads(r.stdout)
    for name, res in out.items():
        assert "error" not in res, (name, res["error"])
        assert res["redraw_same"], name
    return out


def positioning_tail(out, name):
    """The paragraphs drawn under the table: (class, text) pairs."""
    return [(c, t) for tag, c, t in map(tuple, out[name]["nodes"]) if tag == "p"]


PERCENTILE_LINE = ("Percentile is the share of screened stocks with fewer days to cover. "
                   "A warning, not a signal.")


@needs_node
def test_positioning_one_warned_ticker_gets_one_line_and_the_note_once(positioning_out):
    assert positioning_tail(positioning_out, "one_warned") == [
        ("warning", "AAA: " + WARNING), ("", PERCENTILE_LINE), ("caption", STUDIES_NOTE)]


@needs_node
def test_positioning_two_warned_tickers_note_still_once_and_last(positioning_out):
    assert positioning_tail(positioning_out, "two_warned") == [
        ("warning", "AAA: " + WARNING), ("warning", "BBB: " + WARNING),
        ("", PERCENTILE_LINE), ("caption", STUDIES_NOTE)]


@needs_node
def test_positioning_a_ticker_without_a_warning_still_gets_the_note(positioning_out):
    assert positioning_tail(positioning_out, "none_warned") == [
        ("", PERCENTILE_LINE), ("caption", STUDIES_NOTE)]
    assert positioning_tail(positioning_out, "mixed") == [
        ("warning", "BBB: " + WARNING), ("", PERCENTILE_LINE), ("caption", STUDIES_NOTE)]


@needs_node
def test_positioning_no_warning_line_holds_the_studies_sentence(positioning_out):
    for name in positioning_out:
        for tag, cls, text in map(tuple, positioning_out[name]["nodes"]):
            if cls == "warning":
                assert "Published studies" not in text and "lagged" not in text, name
    for name in ("one_warned", "two_warned", "none_warned", "mixed"):
        notes = [t for _c, t in positioning_tail(positioning_out, name) if t == STUDIES_NOTE]
        assert len(notes) == 1 and not notes[0].startswith(("AAA", "BBB")), name


@needs_node
def test_positioning_no_ticker_shows_the_pick_line_and_no_note(positioning_out):
    assert [tuple(n) for n in positioning_out["no_ticker"]["nodes"]] == [("p", "", PICK)]


def test_positioning_note_is_in_the_script_verbatim_and_no_arrow_pairs():
    from panels import positioning as module
    assert module.STUDIES_NOTE == STUDIES_NOTE and module.WARNING == WARNING
    assert json.dumps(STUDIES_NOTE) in module.SCRIPT
    for pair in ("->", "=>", "<-"):
        assert pair not in module.SCRIPT and pair not in module.template


# ---- rates: what the drawing says ------------------------------------------------------

RATES_NOTE = ("How each ticker moved together with Treasury prices over the last year, and how "
              "large its moves were on past Fed decision days. A description of the past: it does "
              "not say what a ticker does when rates change.")
RATES_BETA_TEXT = ("Rates beta: the ticker's average move, in percent, on a day the 7-10 year "
                   "Treasury fund (IEF) rose 1%, with the market's move held fixed (the "
                   "benchmark's own row has no market term: the fund alone). Ordinary least "
                   "squares on daily log returns over the last 252 sessions the series share; the "
                   "t-statistic uses standard errors robust to changing volatility. The fund's "
                   "price rises when yields fall, so a positive rates beta means that, for the "
                   "same move of the market, the ticker tended to do better on days yields fell; "
                   "it is not the ticker's plain direction on those days. With about 250 sessions "
                   "a t-statistic smaller than about 2 in size is not distinguishable from no "
                   "relation, and among eight unrelated rows one such size turns up by chance "
                   "about one time in three.")
RATES_FED_TEXT = ("Fed decision days are those of the calendar file within each ticker's loaded "
                  "history (up to five years); a move is the absolute daily return.")
RATES_NO_FED = "No Fed decision day falls inside the history loaded for the chosen tickers."
RATES_NO_CALENDAR = "The calendar of Fed decision days could not be read."
RATES_HEADS = ["Ticker", "Rates beta", "t-statistic", "Market beta", "R squared", "Sessions"]
RATES_FORBIDDEN = ("buy", "sell", "buying", "selling", "price target", "signal", "hedge", "winner",
                   "loser", "benefit", "beneficiary", "play", "opportunity", "should", "will")
RATES_REASONS = (PROXY_REASON, "rates measure unavailable", "too little shared history")

PANEL_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: cfg.id + ".js" });
function flat(node, out) {
  if (node._text) { out.push([node.tagName, node.className, node._text]); }
  node.children.forEach(function (c) { flat(c, out); });
  return out;
}
var results = {};
cfg.cases.forEach(function (c) {
  var el = new Node("section"), body = new Node("div"); body.className = "panel-body"; el.appendChild(body);
  try {
    panels[cfg.id](el, c.items, c.index);
    var first = flat(el, []);
    var tables = collect(el, function (n) { return n.tagName === "table"; }, []).map(function (n) { return n.className; });
    var rows = collect(el, function (n) { return n.tagName === "tr"; }, []).map(function (tr) {
      return tr.children.map(function (td) { return [td._text, td.colSpan === undefined ? 1 : td.colSpan]; });
    });
    body.appendChild(new Node("p"));            // something left over from an earlier drawing
    panels[cfg.id](el, c.items, c.index);
    results[c.name] = { nodes: first, tables: tables, rows: rows,
                        redraw_same: JSON.stringify(first) === JSON.stringify(flat(el, [])) };
  } catch (e) { results[c.name] = { error: String(e) }; }
});
console.log(JSON.stringify(results));
"""


def run_panel_cases(tmp_path, pid, cases):
    """Draw panel `pid` against each case in the node harness; returns {name: result}."""
    if NODE is None:
        pytest.skip("node is not on PATH")
    common = write_common(tmp_path)
    script = tmp_path / f"{pid}.js"
    script.write_text(script_body(panel(pid).template), encoding="utf-8")
    cfg = {"common": str(common), "script": str(script), "id": pid, "cases": cases}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp_path / "harness.js").write_text(PANEL_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    out = json.loads(r.stdout)
    for name, res in out.items():
        assert "error" not in res, (name, res["error"])
        assert res["redraw_same"], name
    return out


def rates_fit(**over):
    fit = {"n": 252, "beta_rates": 0.4213, "se_rates": 0.1, "t_rates": 2.3456,
           "beta_market": 0.9871, "r2": 0.3141, "corr_rates": 0.2}
    fit.update(over)
    return fit


def rates_block(fit=None, role="ticker", reason=""):
    return {"proxy": "IEF", "role": role, "fit": fit, "reason": reason}


def rates_item(ticker, block, returns=(), dates=(), ok=True):
    it = null_item(ticker, ok=ok)
    it.update(returns=list(returns), return_dates=list(dates))
    if ok:
        it["panels"] = dict(it["panels"], rates=block)
    return it


def fed_calendar(*fomc, other=()):
    """A calendar file with the given past Fed days (and past rows of other kinds)."""
    past = [{"date": d, "kind": "FOMC", "label": "FOMC decision", "source": ""} for d in fomc]
    past += [{"date": d, "kind": "CPI", "label": "CPI release", "source": ""} for d in other]
    return {"as_of": "2026-12-04", "events": [], "holidays": [], "past": past,
            "sessions_ahead": []}


def rates_index(calendar):
    idx = make_index(None, calendar=False)
    idx["calendar"] = calendar
    return idx


# AAA: six sessions, Fed days 2026-11-03 (-2.0%) and 2026-11-05 (+3.0%); SPY: five sessions, Fed
# days 2026-10-28 (-0.8%), 2026-11-03 (+1.2%) and 2026-11-05 (-0.4%); 2026-11-04 is a CPI row.
AAA_DATES = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09"]
AAA_RETS = [0.010, -0.020, 0.005, 0.030, -0.015, 0.000]
SPY_DATES = ["2026-10-28", "2026-10-29", "2026-11-03", "2026-11-04", "2026-11-05"]
SPY_RETS = [-0.008, 0.002, 0.012, -0.001, -0.004]
MAIN_CAL = fed_calendar("2026-10-28", "2026-11-03", "2026-11-05", other=["2026-11-04"])


def rates_cases():
    main_items = [
        rates_item("AAA", rates_block(rates_fit()), AAA_RETS, AAA_DATES),
        rates_item("SPY", rates_block(rates_fit(beta_rates=-1.1049, t_rates=-3.504,
                                                beta_market=None, r2=0.0123), role="market"),
                   SPY_RETS, SPY_DATES)]
    reasons = [rates_item("IEF", rates_block(None, "proxy", RATES_REASONS[0])),
               rates_item("AAA", rates_block(None, "ticker", RATES_REASONS[1])),
               rates_item("BBB", rates_block(None, "ticker", RATES_REASONS[2]))]
    no_block = [rates_item("AAA", rates_block(rates_fit()), AAA_RETS, AAA_DATES),
                rates_item("BBB", None), rates_item("ZZQQ", None, ok=False)]
    with_returns = [rates_item("AAA", rates_block(rates_fit()), AAA_RETS, AAA_DATES)]
    # a ticker with returns and no Fed day; one with no returns at all; one with a Fed day
    mixed = [rates_item("AAA", rates_block(rates_fit()), [0.01, -0.02], ["2026-07-01", "2026-07-02"]),
             rates_item("BBB", rates_block(rates_fit())),
             rates_item("ZZQQ", rates_block(rates_fit()), [0.01, -0.027], ["2026-04-28", "2026-04-29"])]
    # the median rule: one Fed day (odd), four Fed days (even)
    odd = rates_item("BBB", rates_block(rates_fit()), [0.01, -0.0275, 0.004],
                     ["2026-04-28", "2026-04-29", "2026-04-30"])
    even = rates_item("ZZQQ", rates_block(rates_fit()),
                      [0.010, 0.001, -0.030, -0.005, 0.020, -0.040],
                      ["2026-03-18", "2026-03-19", "2026-04-29", "2026-04-30", "2026-06-17",
                       "2026-07-29"])
    rule_cal = fed_calendar("2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29")
    zeros = rates_item("AAA", rates_block(rates_fit(beta_rates=-0.004, t_rates=-0.004, r2=0.0004,
                                                    beta_market=-0.003, n=120)))
    no_t = rates_item("BBB", rates_block(rates_fit(t_rates=None, beta_rates=-1.005)))
    garbage = [rates_item("AAA", rates_block(rates_fit(n="x", beta_rates="y", t_rates=None,
                                                       r2=True, beta_market="z")),
                          ["x", None, 0.01], ["bad", "2026-11-03", "2026-11-03"]),
               rates_item("BBB", "a text"), rates_item("ZZQQ", {"fit": 5, "reason": 7})]
    garbage_cal = {"past": [None, 3, {"date": 5, "kind": "FOMC"}, {"kind": "FOMC"},
                            {"date": "2026-11-03", "kind": "FOMC"}, {"date": "bad", "kind": "FOMC"}]}
    return [
        {"name": "main", "items": main_items, "index": rates_index(MAIN_CAL)},
        {"name": "reasons", "items": reasons, "index": rates_index(MAIN_CAL)},
        {"name": "no_block", "items": no_block, "index": rates_index(MAIN_CAL)},
        {"name": "no_calendar", "items": main_items, "index": rates_index(None)},
        {"name": "no_past_list", "items": main_items, "index": rates_index(
            {k: v for k, v in MAIN_CAL.items() if k != "past"})},
        {"name": "empty_past_list", "items": main_items, "index": rates_index(fed_calendar())},
        {"name": "past_without_fed", "items": main_items,
         "index": rates_index(fed_calendar(other=["2026-11-03"]))},
        {"name": "no_returns", "items": reasons, "index": rates_index(MAIN_CAL)},
        {"name": "no_index_calendar_key", "items": main_items,
         "index": {k: v for k, v in rates_index(None).items() if k != "calendar"}},
        {"name": "bare_index", "items": main_items, "index": {}},
        {"name": "mixed", "items": mixed, "index": rates_index(
            fed_calendar("2026-04-29", "2026-09-16"))},
        {"name": "median_rule", "items": [odd, even], "index": rates_index(rule_cal)},
        {"name": "calendar_not_an_object", "items": main_items, "index": rates_index("a text")},
        {"name": "past_not_an_array", "items": main_items,
         "index": rates_index({"past": {"2026-11-03": "FOMC"}})},
        {"name": "no_items", "items": [], "index": rates_index(MAIN_CAL)},
        {"name": "zeros", "items": [zeros, no_t], "index": rates_index(MAIN_CAL)},
        {"name": "garbage", "items": garbage, "index": rates_index(garbage_cal)},
        {"name": "one_ticker", "items": with_returns, "index": rates_index(MAIN_CAL)},
    ]


@pytest.fixture(scope="module")
def rates_out(tmp_path_factory):
    return run_panel_cases(tmp_path_factory.mktemp("rates_js"), "rates", rates_cases())


def rates_rows(cells):
    return [cells[i:i + 6] for i in range(0, len(cells), 6)]


def rates_cells(out, name):
    return [t for tag, _c, t in map(tuple, out[name]["nodes"]) if tag == "td"]


def rates_tail(out, name):
    """The nodes from the Fed heading on."""
    nodes = [tuple(n) for n in out[name]["nodes"]]
    return nodes[nodes.index(("h3", "", "Fed decision days")):]


@needs_node
def test_rates_main_view_text_and_order_exactly(rates_out):
    assert [tuple(n) for n in rates_out["main"]["nodes"]] == [
        ("p", "caption", RATES_NOTE),
        ("th", "", "Ticker"), ("th", "", "Rates beta"), ("th", "", "t-statistic"),
        ("th", "", "Market beta"), ("th", "", "R squared"), ("th", "", "Sessions"),
        ("td", "", "AAA"), ("td", "", "+0.42"), ("td", "", "2.35"), ("td", "", "0.99"),
        ("td", "", "0.31"), ("td", "", "252"),
        ("td", "", "SPY"), ("td", "", "-1.10"), ("td", "", "-3.50"), ("td", "", "-"),
        ("td", "", "0.01"), ("td", "", "252"),
        ("p", "caption", RATES_BETA_TEXT),
        ("h3", "", "Fed decision days"),
        # AAA: Fed moves 2.0 and 3.0, median (2.0 + 3.0) / 2 = 2.50; six moves 0, 0.5, 1, 1.5, 2, 3,
        # median (1 + 1.5) / 2 = 1.25
        ("p", "", "AAA: median move on 2 Fed decision days 2.50%; on all 6 days 1.25%."),
        # SPY: Fed moves 0.8, 1.2, 0.4 sorted 0.4, 0.8, 1.2 median 0.80; five moves 0.1, 0.2, 0.4,
        # 0.8, 1.2 median 0.40 (the CPI row of 2026-11-04 is not a Fed day)
        ("p", "", "SPY: median move on 3 Fed decision days 0.80%; on all 5 days 0.40%."),
        ("p", "caption", RATES_FED_TEXT)]
    assert rates_out["main"]["tables"] == ["wrap-cells"]


@needs_node
def test_rates_a_row_without_a_fit_has_two_cells_and_the_reason_spans_the_other_five(rates_out):
    assert rates_out["reasons"]["rows"][1:] == [
        [["IEF", 1], [PROXY_REASON, 5]],
        [["AAA", 1], ["rates measure unavailable", 5]],
        [["BBB", 1], ["too little shared history", 5]]]
    assert "-" not in rates_cells(rates_out, "reasons")
    # a row with a fit, and the row of an item with no block, keep their six cells of span 1
    for name in ("main", "no_block"):
        body_rows = rates_out[name]["rows"][1:]
        assert body_rows and all(len(r) == 6 and all(span == 1 for _t, span in r) for r in body_rows)


@needs_node
def test_rates_an_item_with_no_block_gets_na_cells(rates_out):
    assert rates_rows(rates_cells(rates_out, "no_block")) == [
        ["AAA", "+0.42", "2.35", "0.99", "0.31", "252"],
        ["BBB"] + ["n/a"] * 5, ["ZZQQ"] + ["n/a"] * 5]
    # the failed file has no returns, so it has no line; the other ticker's line is unchanged
    assert [t for _tag, _c, t in rates_tail(rates_out, "no_block")][1:] == [
        "AAA: median move on 2 Fed decision days 2.50%; on all 6 days 1.25%.", RATES_FED_TEXT]


@needs_node
def test_rates_without_a_readable_calendar_says_so_and_without_fed_days_or_returns_says_that(
        rates_out):
    for name in ("no_calendar", "no_past_list", "no_index_calendar_key", "bare_index",
                 "calendar_not_an_object", "past_not_an_array"):
        assert rates_tail(rates_out, name) == [
            ("h3", "", "Fed decision days"), ("p", "", RATES_NO_CALENDAR),
            ("p", "caption", RATES_FED_TEXT)], name
    for name in ("empty_past_list", "past_without_fed", "no_returns"):
        assert rates_tail(rates_out, name) == [
            ("h3", "", "Fed decision days"), ("p", "", RATES_NO_FED),
            ("p", "caption", RATES_FED_TEXT)], name
    # the regression part still shows
    for name in ("no_calendar", "no_past_list", "empty_past_list", "past_without_fed",
                 "no_index_calendar_key", "bare_index", "calendar_not_an_object",
                 "past_not_an_array"):
        assert rates_rows(rates_cells(rates_out, name)) == [
            ["AAA", "+0.42", "2.35", "0.99", "0.31", "252"],
            ["SPY", "-1.10", "-3.50", "-", "0.01", "252"]], name
        assert ("p", "caption", RATES_BETA_TEXT) in [tuple(n) for n in rates_out[name]["nodes"]]


@needs_node
def test_rates_a_ticker_with_returns_and_no_fed_day_says_so_and_one_without_returns_has_no_line(
        rates_out):
    lines = [t for _tag, _c, t in rates_tail(rates_out, "mixed")][1:-1]
    # ZZQQ: one Fed day (2026-04-29, 2.7%), two sessions 1.0 and 2.7, median (1 + 2.7) / 2 = 1.85
    assert lines == ["AAA: no Fed decision day in its history.",
                     "ZZQQ: median move on 1 Fed decision day 2.70%; on all 2 days 1.85%."]


@needs_node
def test_rates_the_median_of_an_odd_and_an_even_number_of_days(rates_out):
    lines = [t for _tag, _c, t in rates_tail(rates_out, "median_rule")][1:-1]
    # BBB, odd: Fed moves 2.75 alone; all 1, 2.75, 0.4 sorted 0.4, 1, 2.75, the middle one is 1.00
    # ZZQQ, even: Fed moves 1, 3, 2, 4 sorted 1, 2, 3, 4, median (2 + 3) / 2 = 2.50;
    #             all 1, 0.1, 3, 0.5, 2, 4 sorted 0.1, 0.5, 1, 2, 3, 4, median (1 + 2) / 2 = 1.50
    assert lines == ["BBB: median move on 1 Fed decision day 2.75%; on all 3 days 1.00%.",
                     "ZZQQ: median move on 4 Fed decision days 2.50%; on all 6 days 1.50%."]


@needs_node
@pytest.mark.parametrize("last", [date(2026, 12, 2), date(2026, 12, 3)], ids=["that evening", "a day later"])
def test_rates_a_fed_decision_day_counts_from_that_evening_on(tmp_path, last):
    # a build at 22:15 whose last session is `last`, with made-up decision days: three that the
    # ticker's returns hold on both evenings (2026-12-02 is the newest) and one still to come
    fed = ["2026-09-16", "2026-10-28", "2026-12-02"]
    root = tb.make_root(tmp_path)
    (root / "config" / "calendar.csv").write_text("date,kind,label,source\n" + "".join(
        f"{d},FOMC,FOMC decision,https://example.org/x\n" for d in fed + ["2026-12-16"]), encoding="utf-8")
    evening = datetime(last.year, last.month, last.day, 22, 15, tzinfo=tb.NY)
    code, out, _, _ = tb.go(tmp_path, clock=tb.SeqClock(evening), fake=tb.Fake(tb.rates_world(end=last)),
                            root=root, tickers=["AAA"])
    assert code == 0
    item = tb.load(out / "data" / "tickers" / "AAA.json")
    assert item["return_dates"][-1] == last.isoformat()
    moves = [100 * abs(r) for r, d in zip(item["returns"], item["return_dates"]) if d in fed]
    assert len(moves) == 3
    index = rates_index(tb.load(out / "data" / "calendar.json"))
    drawn = run_panel_cases(tmp_path, "rates", [{"name": "built", "items": [item], "index": index}])
    line = rates_tail(drawn, "built")[1][2]
    assert line.startswith(f"AAA: median move on 3 Fed decision days {median(moves):.2f}%; on all ")


@needs_node
def test_rates_numbers_that_round_to_zero_carry_no_sign_and_a_missing_t_is_na(rates_out):
    assert rates_rows(rates_cells(rates_out, "zeros")) == [
        ["AAA", "0.00", "0.00", "0.00", "0.00", "120"],
        ["BBB", "-1.00", "n/a", "0.99", "0.31", "252"]]


@needs_node
def test_rates_no_chosen_ticker_is_the_pick_a_ticker_line_alone(rates_out):
    assert [tuple(n) for n in rates_out["no_items"]["nodes"]] == [("p", "", PICK)]
    assert rates_out["no_items"]["tables"] == []


@needs_node
def test_rates_garbage_blocks_give_na_cells_and_no_bad_text(rates_out):
    assert rates_out["garbage"]["rows"][1:] == [
        [[t, 1] for t in ["AAA", "n/a", "n/a", "n/a", "n/a", "n/a"]],
        [[t, 1] for t in ["BBB"] + ["n/a"] * 5],
        [["ZZQQ", 1], ["-", 5]]]                    # a block with no usable reason: one dash, spanning
    # the bad calendar rows are skipped; the one good Fed day (2026-11-03) is the date of AAA's
    # third return (the two earlier returns are not numbers); that return is 0.01, a 1.00% move
    assert [t for _tag, _c, t in rates_tail(rates_out, "garbage")][1] == (
        "AAA: median move on 1 Fed decision day 1.00%; on all 1 days 1.00%.")


@needs_node
def test_rates_every_table_has_the_class_wrap_cells(rates_out):
    for name, res in rates_out.items():
        assert res["tables"] == ([] if name == "no_items" else ["wrap-cells"]), name


@needs_node
def test_radar_tables_have_the_class_wrap_cells(tmp_path):
    out = run_panel_cases(tmp_path, "radar", radar_cases())
    for name, res in out.items():
        assert all(c == "wrap-cells" for c in res["tables"]), name
    assert out["main"]["tables"] == ["wrap-cells", "wrap-cells"]   # Your tickers; the largest moves
    assert out["no_list"]["tables"] == ["wrap-cells"]


@needs_node
def test_rates_no_text_shows_a_forbidden_word_or_a_bad_token(rates_out):
    for name, res in rates_out.items():
        for _tag, _cls, text in res["nodes"]:
            for w in RATES_FORBIDDEN:
                assert not re.search(r"\b" + w + r"\b", text, re.I), (name, w, text)
            assert not RADAR_BAD.search(text), (name, text)


def test_the_forbidden_word_scan_would_catch_the_words():
    for w in RATES_FORBIDDEN:
        assert re.search(r"\b" + w + r"\b", f"a {w.upper()} here", re.I)
    assert not re.search(r"\bwill\b", "a willow") and not re.search(r"\bplay\b", "display")


def test_the_rates_texts_are_in_the_script_verbatim_and_no_arrow_pairs():
    from panels import rates as module
    assert module.NOTE == RATES_NOTE and module.BETA_TEXT == RATES_BETA_TEXT
    assert module.FED_TEXT == RATES_FED_TEXT and module.NO_FED == RATES_NO_FED
    assert module.NO_CALENDAR == RATES_NO_CALENDAR
    for text in (RATES_NOTE, RATES_BETA_TEXT, RATES_FED_TEXT, RATES_NO_FED, RATES_NO_CALENDAR):
        assert json.dumps(text) in module.SCRIPT
        for w in RATES_FORBIDDEN:
            assert not re.search(r"\b" + w + r"\b", text, re.I), (text, w)
    for head in RATES_HEADS:
        assert json.dumps(head) in module.SCRIPT
    for pair in ("->", "=>", "<-"):
        assert pair not in module.SCRIPT and pair not in module.template
    assert module.SCRIPT.isascii() and "__" not in module.SCRIPT


# ---- SD.load: one request per address, null for any failure -------------------------------

LOAD_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
function tick() { return new Promise(function (r) { setTimeout(r, 5); }); }
// a fake fetch: `plan(url)` says what the request does; every address asked for is kept in order
function install(plan) {
  var asked = [], held = {};
  globalThis.fetch = function (url) {
    asked.push(url);
    var what = plan(url);
    if (what.kind === "throw") { throw new Error("sync"); }
    if (what.kind === "reject") { return Promise.reject(new Error("network")); }
    if (what.kind === "hold") { return new Promise(function (res) { held[url] = res; }); }
    return Promise.resolve(response(what));
  };
  return { asked: asked, release: function (url, what) { held[url](response(what)); } };
}
function response(what) {
  if (what.kind === "status") { return { ok: false, status: what.status, json: function () { return Promise.resolve({ no: 1 }); } }; }
  if (what.kind === "badjson") { return { ok: true, status: 200, json: function () { return Promise.reject(new SyntaxError("bad")); } }; }
  return { ok: true, status: 200, json: function () { return Promise.resolve(what.body); } };
}
function listener(log, name) { return function (data) { log.push([name, data]); }; }
var out = {};
async function main() {
  var log, net, u;

  u = "data/one.json"; log = []; net = install(function () { return { kind: "hold" }; });
  SD.load(u, listener(log, "a")); SD.load(u, listener(log, "b"));
  await tick();
  out.pending = { asked: net.asked.slice(), answers: log.length };
  net.release(u, { body: { x: 1 } });
  await tick();
  out.shared = { asked: net.asked.slice(), log: log.slice() };
  SD.load(u, listener(log, "c"));
  await tick();
  out.memory = { asked: net.asked.slice(), log: log.slice() };

  u = "data/reject.json"; log = []; net = install(function () { return { kind: "reject" }; });
  SD.load(u, listener(log, "a")); SD.load(u, listener(log, "b"));
  await tick(); SD.load(u, listener(log, "c")); await tick();
  out.reject = { asked: net.asked.slice(), log: log.slice() };

  u = "data/missing.json"; log = []; net = install(function () { return { kind: "status", status: 404 }; });
  SD.load(u, listener(log, "a")); await tick(); SD.load(u, listener(log, "b")); await tick();
  out.status = { asked: net.asked.slice(), log: log.slice() };

  u = "data/bad.json"; log = []; net = install(function () { return { kind: "badjson" }; });
  SD.load(u, listener(log, "a")); await tick();
  out.badjson = { asked: net.asked.slice(), log: log.slice() };

  u = "data/scalar.json"; log = []; net = install(function () { return { kind: "ok", body: 5 }; });
  SD.load(u, listener(log, "a")); await tick();
  u = "data/nullbody.json"; net = install(function () { return { kind: "ok", body: null }; });
  SD.load(u, listener(log, "b")); await tick();
  out.scalar = { log: log.slice() };

  u = "data/throws.json"; log = []; net = install(function () { return { kind: "throw" }; });
  var threw = false;
  try { SD.load(u, listener(log, "a")); } catch (e) { threw = true; }
  await tick();
  out.sync_throw = { threw: threw, log: log.slice() };

  u = "data/nofetch.json"; log = [];
  delete globalThis.fetch;
  threw = false;
  try { SD.load(u, listener(log, "a")); SD.load(u, listener(log, "b")); } catch (e) { threw = true; }
  await tick();
  out.no_fetch = { threw: threw, log: log.slice(), has_fetch: typeof globalThis.fetch };

  log = []; net = install(function (url) { return { kind: "ok", body: { url: url } }; });
  SD.load("data/x.json", listener(log, "x")); SD.load("data/y.json", listener(log, "y"));
  await tick();
  out.two_addresses = { asked: net.asked.slice(), log: log.slice() };

  u = "data/thrower.json"; log = []; net = install(function () { return { kind: "ok", body: { z: 1 } }; });
  threw = false;
  try {
    SD.load(u, function () { throw new Error("a callback that breaks"); });
    SD.load(u, listener(log, "after"));
    await tick();
    SD.load(u, function () { throw new Error("a late callback that breaks"); });
  } catch (e) { threw = true; }
  out.callback_throws = { threw: threw, log: log.slice(), asked: net.asked.slice() };

  console.log(JSON.stringify(out));
}
main().catch(function (e) { console.log(JSON.stringify({ error: String(e && e.stack || e) })); process.exit(1); });
"""


def run_load_harness(tmp_path):
    if NODE is None:
        pytest.skip("node is not on PATH")
    common = write_common(tmp_path)
    (tmp_path / "cfg.json").write_text(json.dumps({"common": str(common)}), encoding="utf-8")
    (tmp_path / "harness.js").write_text(LOAD_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    return json.loads(r.stdout)


def test_sd_load_makes_one_request_for_one_address_and_answers_each_caller_once(tmp_path):
    out = run_load_harness(tmp_path)
    assert out["pending"] == {"asked": ["data/one.json"], "answers": 0}
    assert out["shared"]["asked"] == ["data/one.json"]
    assert sorted(out["shared"]["log"]) == [["a", {"x": 1}], ["b", {"x": 1}]]
    assert out["memory"]["asked"] == ["data/one.json"]                  # the third call: from memory
    assert sorted(out["memory"]["log"]) == [["a", {"x": 1}], ["b", {"x": 1}], ["c", {"x": 1}]]
    assert out["two_addresses"]["asked"] == ["data/x.json", "data/y.json"]
    assert sorted(out["two_addresses"]["log"]) == [["x", {"url": "data/x.json"}],
                                                   ["y", {"url": "data/y.json"}]]


@pytest.mark.parametrize("case", ["reject", "status", "badjson"])
def test_sd_load_answers_null_once_per_call_for_any_failure_and_does_not_ask_again(tmp_path, case):
    out = run_load_harness(tmp_path)[case]
    assert len(out["asked"]) == 1
    assert out["log"] and all(data is None for _, data in out["log"])
    want = {"reject": ["a", "b", "c"], "status": ["a", "b"], "badjson": ["a"]}[case]
    assert sorted(name for name, _ in out["log"]) == want


def test_sd_load_gives_null_for_a_body_that_is_not_an_object(tmp_path):
    out = run_load_harness(tmp_path)
    assert out["scalar"]["log"] == [["a", None], ["b", None]]


def test_sd_load_never_throws_and_counts_a_missing_or_throwing_fetch_as_a_failure(tmp_path):
    out = run_load_harness(tmp_path)
    assert out["sync_throw"] == {"threw": False, "log": [["a", None]]}
    assert out["no_fetch"] == {"threw": False, "log": [["a", None], ["b", None]],
                               "has_fetch": "undefined"}


def test_sd_load_survives_a_callback_that_throws(tmp_path):
    out = run_load_harness(tmp_path)["callback_throws"]
    assert out["threw"] is False and out["log"] == [["after", {"z": 1}]]
    assert out["asked"] == ["data/thrower.json"]


def test_sd_load_is_plain_es5_and_relative(tmp_path):
    start = COMMON_JS.index("SD.load = ")
    text = COMMON_JS[start:COMMON_JS.index("window.SD = SD")]
    assert text.isascii() and "http" not in text.lower()
    for bad in ("=>", "->", "<-", "let ", "const ", "async ", "await ", "innerHTML"):
        assert bad not in text, bad


# ---- crypto: what the drawing says --------------------------------------------------------

C_NOTE = ("Funds that each hold one coin, priced on the stock exchange's own sessions. A fund does "
          "not trade when the exchange is closed, and its price can differ from the coin's. A "
          "description of the past: nothing here says what a coin does next.")
C_LOADING = "Loading the crypto funds."
C_FUNDS_FAILED = "The crypto funds could not be loaded."
C_NO_FUNDS = "No crypto fund is in this build."
C_STALE_FUNDS = ("The crypto funds file is from a different session than this page and is not shown; "
                 "reload the page to see it.")
C_BETA_TEXT = ("Bitcoin beta: the ticker's average move, in percent, on a day the bitcoin fund "
               "(IBIT) rose 1%, with the market's move held fixed (the benchmark's own row has no "
               "market term: the fund alone). Ordinary least squares on daily log returns over the "
               "last 252 sessions the series share; the t-statistic uses standard errors robust to "
               "changing volatility. A positive bitcoin beta means that, for the same move of the "
               "market, the ticker tended to do better on days the fund rose; it is not the "
               "ticker's plain direction on those days. With about 250 sessions a t-statistic "
               "smaller than about 2 in size is not distinguishable from no relation, and among "
               "eight unrelated rows one such size turns up by chance about one time in three.")
C_FUND_HEADS = ["Fund", "Holds", "Last session", "1 month", "3 months", "12 months",
                "Volatility 1y", "Worst fall 1y", "68% range, 5 sessions"]
C_FIT_HEADS = ["Ticker", "Bitcoin beta", "t-statistic", "Market beta", "R squared", "Sessions"]
C_FUNDS_HEADING = "Crypto funds"
C_FIT_HEADING = "Your tickers against bitcoin"
C_FORBIDDEN = ("buy", "sell", "buying", "selling", "price target", "signal", "hedge", "winner",
               "loser", "benefit", "beneficiary", "play", "opportunity", "should", "will", "moon",
               "dip", "rally")
C_AS_OF = "2026-12-04"          # make_index's as_of


def forbidden_hits(text):
    """The forbidden words that appear in `text` as whole words, in any case."""
    return [w for w in C_FORBIDDEN if re.search(r"\b" + re.escape(w) + r"\b", text, re.I)]


def fund(ticker, holds=None, **vals):
    f = {"ticker": ticker, "name": ticker + " name", "holds": holds, "move": None, "ret_1m": None,
         "ret_3m": None, "ret_12m": None, "vol_1y": None, "max_drawdown": None, "lo68": None,
         "hi68": None}
    f.update(vals)
    return f


# Each expected text below is worked by hand: x * 100 with one decimal, as SD.pct writes it; the
# range ends are written with a sign.
# FUND_FULL: 0.01234 -> 1.234 -> 1.2%; -0.05678 -> -5.678 -> -5.7%; 0.123456 -> 12.3456 -> 12.3%;
# 1.23456 -> 123.456 -> 123.5%; 0.45678 -> 45.678 -> 45.7%; -0.34567 -> -34.567 -> -34.6%;
# range: -0.02134 -> -2.134 -> -2.1 and 0.02456 -> 2.456 -> +2.5, so "-2.1% to +2.5%".
FUND_FULL = fund("ETF1", "bitcoin", move=0.01234, ret_1m=-0.05678, ret_3m=0.123456,
                 ret_12m=1.23456, vol_1y=0.45678, max_drawdown=-0.34567, lo68=-0.02134,
                 hi68=0.02456)
CELLS_FULL = ["ETF1", "bitcoin", "1.2%", "-5.7%", "12.3%", "123.5%", "45.7%", "-34.6%",
              "-2.1% to +2.5%"]
# FUND_NULLS: 0.0049 -> 0.49 -> 0.5%; every null reads n/a; one range end missing is n/a
FUND_NULLS = fund("ETF2", None, ret_1m=0.0049, lo68=-0.01)
CELLS_NULLS = ["ETF2", "n/a", "n/a", "0.5%", "n/a", "n/a", "n/a", "n/a", "n/a"]
# FUND_NEG: -0.0321 -> -3.21 -> -3.2%; -0.0061 -> -0.61 -> -0.6%; 0.0 -> 0.0%; 0.5 -> 50.0%;
# 0.8 -> 80.0%; -0.9 -> -90.0%; both range ends negative: "-3.2% to -0.6%"
FUND_NEG = fund("ETF3", "ether", move=-0.0321, ret_1m=-0.0061, ret_3m=0.0, ret_12m=0.5,
                vol_1y=0.8, max_drawdown=-0.9, lo68=-0.0321, hi68=-0.0061)
CELLS_NEG = ["ETF3", "ether", "-3.2%", "-0.6%", "0.0%", "50.0%", "80.0%", "-90.0%",
             "-3.2% to -0.6%"]
# the low end missing (the key is absent) is n/a although the high end is there
FUND_NOLOW = {k: v for k, v in fund("ETF4", "solana", hi68=0.02).items() if k != "lo68"}
CELLS_NOLOW = ["ETF4", "solana"] + ["n/a"] * 7
# -0.00004 -> -0.004 -> "-0.0" is no sign at all: 0.0%; a text where a number belongs is n/a
FUND_ZERO = fund("ETF5", "bitcoin", move="x", lo68=-0.00004, hi68=0.0)
CELLS_ZERO = ["ETF5", "bitcoin", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "0.0% to 0.0%"]
FUND_ROWS = [CELLS_FULL, CELLS_NULLS, CELLS_NEG, CELLS_NOLOW, CELLS_ZERO]


def funds_file(funds=None, as_of=C_AS_OF):
    funds = [FUND_FULL, FUND_NULLS, FUND_NEG, FUND_NOLOW, FUND_ZERO] if funds is None else funds
    return {"as_of": as_of, "proxy": "IBIT", "funds": funds}


def crypto_block(fit=None, role="ticker", reason=""):
    return {"proxy": "IBIT", "role": role, "fit": fit, "reason": reason}


def crypto_item(ticker, block, ok=True):
    it = null_item(ticker, ok=ok)
    if ok:
        it["panels"] = dict(it["panels"], crypto=block)
    return it


FIT_AAA = crypto_item("AAA", crypto_block(rates_fit()))
FIT_SPY = crypto_item("SPY", crypto_block(rates_fit(beta_rates=-1.1049, t_rates=-3.504,
                                                    beta_market=None, r2=0.0123), role="market"))
ROWS_AAA_SPY = [["AAA", "+0.42", "2.35", "0.99", "0.31", "252"],
                ["SPY", "-1.10", "-3.50", "-", "0.01", "252"]]


def c_ths(heads):
    return [("th", "", h) for h in heads]


def c_tds(cells):
    return [("td", "", c) for c in cells]


def c_fit_nodes(rows):
    out = c_ths(C_FIT_HEADS)
    for r in rows:
        out += c_tds(r)
    return out


def c_nodes(funds_part, fit_part):
    """The whole panel: the note, the funds heading and part, the fit heading and part."""
    return ([("p", "caption", C_NOTE), ("h3", "", C_FUNDS_HEADING)] + funds_part
            + [("h3", "", C_FIT_HEADING)] + fit_part)


FUNDS_TABLE = c_ths(C_FUND_HEADS) + [n for r in FUND_ROWS for n in c_tds(r)]
FIT_PART = c_fit_nodes(ROWS_AAA_SPY) + [("p", "caption", C_BETA_TEXT)]
READY_NODES = c_nodes(FUNDS_TABLE, FIT_PART)


def c_state(text):
    return [("p", "", text)]


CRYPTO_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: "crypto.js" });
// the page's document: a node is connected when its chain of parents ends at this root
var root = new Node("html");
Object.defineProperty(Node.prototype, "isConnected", { get: function () {
  var n = this; while (n.parentNode) { n = n.parentNode; } return n === root; } });
// the stub of SD.load: answers at once (the case's data, or null), or later (when the harness says)
var plan = "now", planData = null, asked = [], pending = [];
SD.load = function (url, done) {
  asked.push(url);
  if (plan === "later") { pending.push(done); return; }
  done(plan === "null" ? null : planData);
};
function newSection() {
  var el = new Node("section"), body = new Node("div");
  body.className = "panel-body"; el.appendChild(body); root.appendChild(el);
  return el;
}
function flat(node, out) {
  if (node._text) { out.push([node.tagName, node.className, node._text]); }
  node.children.forEach(function (c) { flat(c, out); });
  return out;
}
function snap(el) {
  var tables = collect(el, function (n) { return n.tagName === "table"; }, []).map(function (t) {
    return { cls: t.className, rows: collect(t, function (n) { return n.tagName === "tr"; }, []).map(function (tr) {
      return tr.children.map(function (td) { return [td._text, td.colSpan === undefined ? 1 : td.colSpan]; });
    }) };
  });
  return { nodes: flat(el, []), tables: tables };
}
function holderOf(el) {
  var found = collect(el, function (n) {
    return n.tagName === "div" && n.className === "" && n.children.length === 1 &&
           n.children[0]._text === cfg.loading;
  }, []);
  if (found.length !== 1) { throw new Error("no single holder: " + found.length); }
  return found[0];
}
function draw(el, c) { panels.crypto(el, c.items, c.index); }
var out = { cases: {}, scenarios: {} };
cfg.cases.forEach(function (c) {
  try {
    plan = c.plan; planData = c.data; asked = []; pending = [];
    var el = newSection();
    draw(el, c);
    var before = snap(el), waiting = pending.length;
    while (pending.length) { pending.shift()(c.data); }
    var after = snap(el), askedOnce = asked.slice();
    // a second draw into the same element, with something left over from the first
    el.querySelector(".panel-body").appendChild(new Node("p"));
    draw(el, c);
    while (pending.length) { pending.shift()(c.data); }
    out.cases[c.name] = { before: before, after: after, waiting: waiting, asked: askedOnce,
                          redraw_same: JSON.stringify(after) === JSON.stringify(snap(el)) };
  } catch (e) { out.cases[c.name] = { error: String(e && e.stack || e) }; }
});
function scenario(name, fn) {
  try { plan = "later"; planData = null; asked = []; pending = []; out.scenarios[name] = fn(cfg.scenario); }
  catch (e) { out.scenarios[name] = { error: String(e && e.stack || e) }; }
}
// two draws into one element; the answers come in either order and are different files
function twoDraws(order) {
  return function (s) {
    var el = newSection();
    draw(el, s);
    var old = holderOf(el);
    draw(el, s);
    var a = pending[0], b = pending[1], steps = [], olds = [];
    if (pending.length !== 2) { throw new Error("pending " + pending.length); }
    var first = order === "ab" ? [a, s.data_a] : [b, s.data_b];
    var second = order === "ab" ? [b, s.data_b] : [a, s.data_a];
    first[0](first[1]); steps.push(snap(el)); olds.push(flat(old, []));
    second[0](second[1]); steps.push(snap(el)); olds.push(flat(old, []));
    return { steps: steps, old_holder: olds };
  };
}
scenario("a_then_b", twoDraws("ab"));
scenario("b_then_a", twoDraws("ba"));
scenario("left_the_page", function (s) {
  var el = newSection();
  draw(el, s);
  var holder = holderOf(el);
  root.removeChild(el);
  pending.shift()(s.data_a);
  return { holder: flat(holder, []), tables: snap(el).tables.length, connected: el.isConnected };
});
scenario("holder_cleared_without_a_redraw", function (s) {
  var el = newSection();
  draw(el, s);
  var holder = holderOf(el), body = el.querySelector(".panel-body");
  body.removeChild(holder);
  pending.shift()(s.data_a);
  return { holder: flat(holder, []), tables: snap(el).tables.length, nodes: snap(el).nodes };
});
scenario("old_holder_put_back_after_a_redraw", function (s) {
  var el = newSection();
  draw(el, s);
  var old = holderOf(el), body = el.querySelector(".panel-body");
  draw(el, s);
  body.appendChild(old);              // in the body and in the document, but not this draw's own
  pending.shift()(s.data_a);
  return { holder: flat(old, []), connected: old.isConnected, tables: snap(el).tables.length };
});
scenario("answer_while_the_panel_is_drawn", function (s) {
  var el = newSection();
  draw(el, s);
  pending.shift()(s.data_a);
  return snap(el);
});
console.log(JSON.stringify(out));
"""


def crypto_cases():
    both = [FIT_AAA, FIT_SPY]
    idx = make_index(None, calendar=False)
    kinds = [FIT_AAA, FIT_SPY,
             crypto_item("IBIT", crypto_block(None, "proxy", CRYPTO_REASONS[0])),
             crypto_item("BBB", crypto_block(None, "ticker", CRYPTO_REASONS[1])),
             crypto_item("CCC", crypto_block(None, "ticker", CRYPTO_REASONS[2])),
             crypto_item("DDD", None), crypto_item("ZZQQ", None, ok=False)]
    garbage = [crypto_item("AAA", crypto_block(rates_fit(n="x", beta_rates="y", t_rates=None,
                                                         r2=True, beta_market="z"))),
               crypto_item("BBB", "a text"), crypto_item("ZZQQ", {"fit": 5, "reason": 7})]
    ready = funds_file()

    def case(name, items, plan, data, index=idx):
        return {"name": name, "items": items, "index": index, "plan": plan, "data": data}

    return [
        case("ready", both, "now", ready),
        case("loading", both, "later", ready),
        case("failed", both, "null", None),
        case("no_funds_key", both, "now", {"as_of": C_AS_OF, "proxy": "IBIT"}),
        case("no_funds_text", both, "now", {"as_of": C_AS_OF, "funds": "x"}),
        case("no_funds_object", both, "now", {"as_of": C_AS_OF, "funds": {"ETF1": 1}}),
        case("no_funds_empty", both, "now", funds_file([])),
        case("empty_object", both, "now", {}),
        case("stale", both, "now", funds_file(as_of="2026-12-03")),
        case("stale_no_date", both, "now", funds_file(as_of=None)),
        case("stale_and_empty", both, "now", funds_file([], as_of="2026-12-03")),
        case("kinds", kinds, "now", ready),
        case("garbage_blocks", garbage, "now", ready),
        case("garbage_funds", both, "now", funds_file([None, 5, "x", {}, [1]])),
        case("no_ticker", [], "now", ready),
        case("no_ticker_failed", [], "null", None),
        case("no_ticker_loading", [], "later", ready),
        case("bare_index", both, "now", ready, index={}),
    ]


def run_crypto(tmp_path):
    if NODE is None:
        pytest.skip("node is not on PATH")
    common = write_common(tmp_path)
    script = tmp_path / "crypto.js"
    script.write_text(script_body(panel("crypto").template), encoding="utf-8")
    scenario = {"items": [FIT_AAA, FIT_SPY], "index": make_index(None, calendar=False),
                "data_a": funds_file([fund("OLD1", "bitcoin", move=0.01)]),
                "data_b": funds_file([fund("NEW1", "ether", move=0.02)])}
    cfg = {"common": str(common), "script": str(script), "loading": C_LOADING,
           "cases": crypto_cases(), "scenario": dict(scenario, plan="later")}
    # a scenario draws with the items and the index of `scenario` through the same keys as a case
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp_path / "harness.js").write_text(CRYPTO_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    out = json.loads(r.stdout)
    for group in ("cases", "scenarios"):
        for name, res in out[group].items():
            assert "error" not in res, (name, res.get("error"))
    for name, res in out["cases"].items():
        assert res["redraw_same"], name
        assert res["asked"] == (["data/crypto.json"]), name
    return out


@pytest.fixture(scope="module")
def crypto_out(tmp_path_factory):
    return run_crypto(tmp_path_factory.mktemp("crypto_js"))


def c_after(out, name):
    return [tuple(n) for n in out["cases"][name]["after"]["nodes"]]


def c_table_rows(out, name, which):
    """Rows of the `which`-th table of a case, as (text, span) lists."""
    return out["cases"][name]["after"]["tables"][which]["rows"]


@needs_node
def test_crypto_main_view_text_and_order_exactly(crypto_out):
    assert c_after(crypto_out, "ready") == READY_NODES
    assert [t["cls"] for t in crypto_out["cases"]["ready"]["after"]["tables"]] == [
        "wrap-cells", "wrap-cells"]


@needs_node
def test_crypto_the_note_is_the_first_line_and_the_caption_of_the_betas_the_last(crypto_out):
    nodes = c_after(crypto_out, "ready")
    assert nodes[0] == ("p", "caption", C_NOTE) and nodes[-1] == ("p", "caption", C_BETA_TEXT)
    assert [n for n in nodes if n[0] == "h3"] == [("h3", "", C_FUNDS_HEADING),
                                                  ("h3", "", C_FIT_HEADING)]


@needs_node
def test_crypto_loading_text_shows_until_the_answer_and_the_table_replaces_it(crypto_out):
    res = crypto_out["cases"]["loading"]
    assert res["waiting"] == 1
    assert [tuple(n) for n in res["before"]["nodes"]] == c_nodes(c_state(C_LOADING), FIT_PART)
    assert res["before"]["tables"][0]["cls"] == "wrap-cells" and len(res["before"]["tables"]) == 1
    assert [tuple(n) for n in res["after"]["nodes"]] == READY_NODES
    # an answer at once never shows the loading line
    assert ("p", "", C_LOADING) not in c_after(crypto_out, "ready")
    assert crypto_out["cases"]["ready"]["waiting"] == 0


@needs_node
def test_crypto_a_failed_request_says_so_in_one_line_and_the_ticker_table_still_shows(crypto_out):
    assert c_after(crypto_out, "failed") == c_nodes(c_state(C_FUNDS_FAILED), FIT_PART)
    tables = crypto_out["cases"]["failed"]["after"]["tables"]
    assert [t["cls"] for t in tables] == ["wrap-cells"] and len(tables[0]["rows"]) == 3


@needs_node
@pytest.mark.parametrize("name", ["no_funds_key", "no_funds_text", "no_funds_object",
                                  "no_funds_empty", "empty_object"])
def test_crypto_a_file_without_funds_says_none_and_the_ticker_table_still_shows(crypto_out, name):
    assert c_after(crypto_out, name) == c_nodes(c_state(C_NO_FUNDS), FIT_PART)


@needs_node
@pytest.mark.parametrize("name", ["stale", "stale_no_date"])
def test_crypto_a_file_of_another_date_says_so_and_shows_no_fund(crypto_out, name):
    assert c_after(crypto_out, name) == c_nodes(c_state(C_STALE_FUNDS), FIT_PART)
    assert not any(n[2] in ("ETF1", "bitcoin", "1.2%") for n in c_after(crypto_out, name))


@needs_node
def test_crypto_an_empty_file_of_another_date_is_none_not_stale(crypto_out):
    # the order of the checks: failed, then no funds, then stale
    assert c_after(crypto_out, "stale_and_empty") == c_nodes(c_state(C_NO_FUNDS), FIT_PART)


@needs_node
def test_crypto_the_nine_cells_of_a_full_row_and_of_rows_with_nulls_exactly(crypto_out):
    rows = c_table_rows(crypto_out, "ready", 0)
    assert rows[0] == [[h, 1] for h in C_FUND_HEADS]
    assert [[t for t, _s in r] for r in rows[1:]] == FUND_ROWS
    assert all(s == 1 for r in rows for _t, s in r) and all(len(r) == 9 for r in rows)
    assert rows[1] == [[t, 1] for t in CELLS_FULL]
    assert rows[2] == [[t, 1] for t in CELLS_NULLS]


@needs_node
def test_crypto_funds_come_in_the_order_of_the_file(crypto_out):
    assert [r[0][0] for r in c_table_rows(crypto_out, "ready", 0)[1:]] == [
        "ETF1", "ETF2", "ETF3", "ETF4", "ETF5"]


@needs_node
def test_crypto_a_fund_row_that_is_not_an_object_reads_n_a_in_every_cell(crypto_out):
    rows = c_table_rows(crypto_out, "garbage_funds", 0)[1:]
    assert [[t for t, _s in r] for r in rows] == [["n/a"] * 9] * 5


@needs_node
def test_crypto_the_fit_table_for_every_kind_of_row(crypto_out):
    rows = c_table_rows(crypto_out, "kinds", 1)
    assert rows[0] == [[h, 1] for h in C_FIT_HEADS]
    assert rows[1:] == [
        [[t, 1] for t in ["AAA", "+0.42", "2.35", "0.99", "0.31", "252"]],
        [[t, 1] for t in ["SPY", "-1.10", "-3.50", "-", "0.01", "252"]],        # the benchmark
        [["IBIT", 1], [CRYPTO_REASONS[0], 5]],                                    # the fund itself
        [["BBB", 1], [CRYPTO_REASONS[1], 5]],                                     # no measure
        [["CCC", 1], [CRYPTO_REASONS[2], 5]],                                     # too short
        [[t, 1] for t in ["DDD"] + ["n/a"] * 5],                                  # no block
        [[t, 1] for t in ["ZZQQ"] + ["n/a"] * 5]]                                 # a failed file
    assert [t["cls"] for t in crypto_out["cases"]["kinds"]["after"]["tables"]] == [
        "wrap-cells", "wrap-cells"]


@needs_node
def test_crypto_a_block_with_no_usable_reason_gives_one_dash_across_five_columns(crypto_out):
    rows = c_table_rows(crypto_out, "garbage_blocks", 1)[1:]
    assert rows == [[[t, 1] for t in ["AAA", "n/a", "n/a", "n/a", "n/a", "n/a"]],
                    [[t, 1] for t in ["BBB"] + ["n/a"] * 5],
                    [["ZZQQ", 1], ["-", 5]]]


@needs_node
def test_crypto_the_beta_text_follows_the_fit_table(crypto_out):
    nodes = c_after(crypto_out, "kinds")
    assert nodes[-1] == ("p", "caption", C_BETA_TEXT)
    assert nodes.index(("h3", "", C_FIT_HEADING)) < nodes.index(("th", "", "Bitcoin beta"))


@needs_node
@pytest.mark.parametrize("name,plan_text", [("no_ticker", None), ("no_ticker_failed", C_FUNDS_FAILED),
                                            ("no_ticker_loading", None)])
def test_crypto_with_no_chosen_ticker_the_pick_line_replaces_the_fit_table(crypto_out, name,
                                                                         plan_text):
    nodes = c_after(crypto_out, name)
    want_funds = FUNDS_TABLE if plan_text is None else c_state(plan_text)
    assert nodes == c_nodes(want_funds, c_state(PICK))
    assert ("p", "caption", C_BETA_TEXT) not in nodes
    tables = crypto_out["cases"][name]["after"]["tables"]
    assert len(tables) == (1 if plan_text is None else 0)


@needs_node
def test_crypto_with_no_ticker_the_funds_part_still_waits_and_then_shows(crypto_out):
    res = crypto_out["cases"]["no_ticker_loading"]
    assert [tuple(n) for n in res["before"]["nodes"]] == c_nodes(c_state(C_LOADING),
                                                                 c_state(PICK))


@needs_node
def test_crypto_a_page_without_a_date_is_stale_not_an_error(crypto_out):
    # a bare index has no as_of; the file's date differs from it
    assert c_after(crypto_out, "bare_index") == c_nodes(c_state(C_STALE_FUNDS), FIT_PART)


@needs_node
def test_crypto_a_redraw_gives_the_same_output(crypto_out):
    for name, res in crypto_out["cases"].items():
        assert res["redraw_same"], name


@needs_node
@pytest.mark.parametrize("name", ["a_then_b", "b_then_a"])
def test_crypto_an_answer_after_a_redraw_draws_nothing_into_the_old_holder(crypto_out, name):
    new_table = c_nodes(c_ths(C_FUND_HEADS) + c_tds(
        ["NEW1", "ether", "2.0%"] + ["n/a"] * 6), FIT_PART)
    steps = crypto_out["scenarios"][name]["steps"]
    final = steps[-1]
    assert [tuple(n) for n in final["nodes"]] == new_table
    assert len(final["tables"]) == 2                       # the funds table once, the fit table
    assert not any(n[2] in ("OLD1", "1.0%") for n in final["nodes"])
    # the old holder is detached by the redraw and never receives a table, whichever answer is first
    assert crypto_out["scenarios"][name]["old_holder"] == [[["p", "", C_LOADING]]] * 2
    if name == "a_then_b":                                 # the old answer first: nothing shows
        assert [tuple(n) for n in steps[0]["nodes"]] == c_nodes(c_state(C_LOADING), FIT_PART)
    else:                                                  # the new answer first: shows at once
        assert [tuple(n) for n in steps[0]["nodes"]] == new_table


@needs_node
def test_crypto_an_answer_after_the_panel_left_the_document_draws_nothing(crypto_out):
    res = crypto_out["scenarios"]["left_the_page"]
    assert res["connected"] is False
    assert res["holder"] == [["p", "", C_LOADING]] and res["tables"] == 1   # the fit table only


@needs_node
def test_crypto_an_answer_for_a_holder_no_longer_in_the_body_draws_nothing(crypto_out):
    res = crypto_out["scenarios"]["holder_cleared_without_a_redraw"]
    assert res["holder"] == [["p", "", C_LOADING]] and res["tables"] == 1
    assert not any(n[2] in ("OLD1", "NEW1") for n in res["nodes"])


@needs_node
def test_crypto_an_old_holder_put_back_in_the_body_is_still_not_this_draws_holder(crypto_out):
    res = crypto_out["scenarios"]["old_holder_put_back_after_a_redraw"]
    assert res["connected"] is True                        # in the body and in the document
    assert res["holder"] == [["p", "", C_LOADING]] and res["tables"] == 1


@needs_node
def test_crypto_an_answer_while_the_panel_is_drawn_fills_its_own_holder(crypto_out):
    res = crypto_out["scenarios"]["answer_while_the_panel_is_drawn"]
    assert [tuple(n) for n in res["nodes"]][:2] == [("p", "caption", C_NOTE),
                                                    ("h3", "", C_FUNDS_HEADING)]
    assert ("td", "", "OLD1") in [tuple(n) for n in res["nodes"]]
    assert len(res["tables"]) == 2


@needs_node
def test_crypto_no_text_of_the_panel_holds_a_forbidden_word(crypto_out):
    seen = 0
    for name, res in crypto_out["cases"].items():
        for part in ("before", "after"):
            for _tag, _cls, text in res[part]["nodes"]:
                seen += 1
                assert not forbidden_hits(text), (name, part, text)
    for name, res in crypto_out["scenarios"].items():
        snaps = res["steps"] if "steps" in res else [res]
        for snap in snaps:
            for _tag, _cls, text in snap.get("nodes", []) + res.get("holder", []):
                seen += 1
                assert not forbidden_hits(text), (name, text)
    assert seen > 500
    for text in (C_NOTE, C_LOADING, C_FUNDS_FAILED, C_NO_FUNDS, C_STALE_FUNDS, C_BETA_TEXT,
                 C_FUNDS_HEADING, C_FIT_HEADING, *C_FUND_HEADS, *C_FIT_HEADS, *CRYPTO_REASONS):
        assert not forbidden_hits(text), text


@pytest.mark.parametrize("word", C_FORBIDDEN)
def test_the_forbidden_word_scan_catches_each_word(word):
    for text in (f"a {word} here", word.upper(), f"{word.capitalize()}.", f"x, {word}; y",
                 f"The {word}"):
        assert word in forbidden_hits(text), text


def test_the_forbidden_word_scan_reads_whole_words_only():
    for text in ("a display of dipole playground is not it: playing, signals, willing, sellers",
                 "buyer, shoulder, benefits, hedged, rallying, moonlight"):
        assert forbidden_hits(text) == [], text


def test_crypto_the_six_constants_are_in_the_script_verbatim_and_equal_to_the_pinned_texts():
    from panels import crypto as module
    pairs = [("NOTE", C_NOTE), ("LOADING", C_LOADING), ("FUNDS_FAILED", C_FUNDS_FAILED),
             ("NO_FUNDS", C_NO_FUNDS), ("STALE_FUNDS", C_STALE_FUNDS), ("BETA_TEXT", C_BETA_TEXT)]
    for attr, text in pairs:
        assert getattr(module, attr) == text, attr
        assert json.dumps(text) in module.SCRIPT, attr
    for heads in (C_FUND_HEADS, C_FIT_HEADS):
        assert json.dumps(heads) in module.SCRIPT


def test_crypto_script_has_no_arrow_pairs_is_ascii_and_loads_a_relative_file():
    from panels import crypto as module
    for text in (module.SCRIPT, module.template):
        assert text.isascii()
        for pair in ("->", "=>", "<-"):
            assert pair not in text
        for bad in ("innerHTML", "let ", "const ", "async ", "await "):
            assert bad not in text, bad
    assert 'SD.load("data/crypto.json"' in module.SCRIPT and "http" not in module.SCRIPT.lower()
    assert 'SD.fitTable(body, items, "crypto", FIT_HEADS)' in module.SCRIPT


def test_the_fit_table_drawing_is_shared_by_the_rates_and_the_crypto_scripts():
    from panels import crypto as c_module, rates as r_module
    assert "SD.fitTable = function (parent, items, blockId, heads)" in COMMON_JS
    assert 'SD.fitTable(body, items, "rates", HEADS)' in r_module.SCRIPT
    for module in (c_module, r_module):
        assert "function fixed" not in module.SCRIPT and "colSpan" not in module.SCRIPT


CRYPTO_REDRAW_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
// the page's own loader (SD.load of the common script) over a fake fetch that counts its calls
var requests = [];
globalThis.fetch = function (url) {
  requests.push(url);
  return Promise.resolve({ ok: true, json: function () { return Promise.resolve(cfg.funds); } });
};
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: "crypto.js" });
var root = new Node("html");
Object.defineProperty(Node.prototype, "isConnected", { get: function () {
  var n = this; while (n.parentNode) { n = n.parentNode; } return n === root; } });
function newSection() {
  var el = new Node("section"), body = new Node("div");
  body.className = "panel-body"; el.appendChild(body); root.appendChild(el);
  return el;
}
function settle() {
  var p = Promise.resolve();
  for (var i = 0; i < 8; i++) { p = p.then(function () { return new Promise(function (r) { setImmediate(r); }); }); }
  return p;
}
function texts(node, out) {
  if (node._text) { out.push(node._text); }
  node.children.forEach(function (c) { texts(c, out); });
  return out;
}
(async function () {
  var el = newSection(), view = { focus: "AAA" };
  panels.crypto(el, cfg.items, cfg.index, view);
  panels.crypto(el, cfg.items, cfg.index, { focus: "SPY" });   // a second draw while the request is under way
  await settle();
  var afterTwo = requests.length;
  panels.crypto(el, cfg.items, cfg.index, { focus: "SPY" });   // and a third, after the answer came
  var other = newSection();
  panels.crypto(other, cfg.items, cfg.index, view);            // and one into another section
  await settle();
  var drawn = texts(el, []);
  console.log(JSON.stringify({ afterTwo: afterTwo, total: requests.length, requests: requests,
                               fundsDrawn: drawn.indexOf(cfg.firstFund) >= 0,
                               otherDrawn: texts(other, []).indexOf(cfg.firstFund) >= 0 }));
})();
"""


@needs_node
def test_crypto_drawing_the_panel_again_does_not_ask_for_the_funds_file_again(tmp_path):
    # the page's own loader keeps one request per address: two draws, then a third and a fourth, make one fetch
    common = write_common(tmp_path)
    script = tmp_path / "crypto.js"
    script.write_text(script_body(panel("crypto").template), encoding="utf-8")
    funds = funds_file()
    cfg = {"common": str(common), "script": str(script), "funds": funds, "items": [FIT_AAA, FIT_SPY],
           "index": make_index(None, calendar=False), "firstFund": funds["funds"][0]["ticker"]}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp_path / "harness.js").write_text(CRYPTO_REDRAW_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    got = json.loads(r.stdout)
    assert got["afterTwo"] == 1, got
    assert got["total"] == 1 and got["requests"] == ["data/crypto.json"], got
    assert got["fundsDrawn"] and got["otherDrawn"], got      # the one answer reached every draw


# ---- every table sits in its own scroll box --------------------------------------------------

BOX_COMMON_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
var out = {};
var parent = new Node("div");
var table = SD.table(parent, ["a", "b"], [[1, null], ["x", "y"]]);
var box = parent.children[0];
out.table = {
  parentChildren: parent.children.length, boxTag: box.tagName, boxClass: box.className,
  boxChildren: box.children.length, boxHoldsTable: box.children[0] === table, tag: table.tagName,
  heads: table.children[0].children[0].children.map(function (t) { return t.textContent; }),
  cells: collect(table, function (n) { return n.tagName === "td"; }, []).map(function (n) { return n.textContent; })
};
var holder = new Node("div");
var items = [
  { ticker: "AAA", ok: true, panels: { rates: { fit: { n: 250, beta_rates: 0.5, t_rates: 2.1, beta_market: 1.1, r2: 0.3 } } } },
  { ticker: "BBB", ok: true, panels: { rates: { fit: null, reason: "too little shared history" } } }
];
var fit = SD.fitTable(holder, items, "rates", ["T", "b", "t", "m", "r", "n"]);
var fbox = holder.children[0];
out.fit = {
  holderChildren: holder.children.length, boxClass: fbox.className, boxChildren: fbox.children.length,
  boxHoldsTable: fbox.children[0] === fit, cls: fit.className,
  spans: fit.children[1].children.map(function (tr) { return tr.children.length + ":" + (tr.children[1].colSpan || 1); })
};
console.log(JSON.stringify(out));
"""


def run_box_common(tmp_path):
    if NODE is None:
        pytest.skip("node is not on PATH")
    common = write_common(tmp_path)
    (tmp_path / "cfg.json").write_text(json.dumps({"common": str(common)}), encoding="utf-8")
    (tmp_path / "harness.js").write_text(BOX_COMMON_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    return json.loads(r.stdout)


def test_sd_table_puts_the_table_alone_in_a_table_scroll_box_and_returns_the_table(tmp_path):
    t = run_box_common(tmp_path)["table"]
    assert t["parentChildren"] == 1 and t["boxTag"] == "div" and t["boxClass"] == "table-scroll"
    assert t["boxChildren"] == 1 and t["boxHoldsTable"] is True and t["tag"] == "table"
    assert t["heads"] == ["a", "b"] and t["cells"] == ["1", "n/a", "x", "y"]


def test_sd_fit_table_returns_the_wrap_cells_table_with_its_spans_inside_a_box(tmp_path):
    f = run_box_common(tmp_path)["fit"]
    assert f["holderChildren"] == 1 and f["boxClass"] == "table-scroll"
    assert f["boxChildren"] == 1 and f["boxHoldsTable"] is True and f["cls"] == "wrap-cells"
    assert f["spans"] == ["6:1", "2:5"]


BOX_PANEL_HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
__FAKE_DOM__
var panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(cfg.common, "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(cfg.script, "utf8"), { filename: cfg.id + ".js" });
var results = {};
cfg.cases.forEach(function (c) {
  var el = new Node("section"), body = new Node("div"); body.className = "panel-body"; el.appendChild(body);
  try {
    panels[cfg.id](el, c.items, c.index);
    results[c.name] = collect(el, function (n) { return n.tagName === "table"; }, []).map(function (t) {
      var box = t.parentNode;
      return { boxClass: box.className, boxChildren: box.children.length, boxParentIsBody: box.parentNode === body,
               cls: t.className };
    });
  } catch (e) { results[c.name] = { error: String(e) }; }
});
console.log(JSON.stringify(results));
"""


@needs_node
def test_radar_tables_sit_in_table_scroll_boxes(tmp_path):
    common = write_common(tmp_path)
    script = tmp_path / "radar.js"
    script.write_text(script_body(panel("radar").template), encoding="utf-8")
    cfg = {"common": str(common), "script": str(script), "id": "radar", "cases": radar_cases()}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp_path / "harness.js").write_text(BOX_PANEL_HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS),
                                         encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(tmp_path / "cfg.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    out = json.loads(r.stdout)
    assert len(out["main"]) == 2
    for name, tables in out.items():
        assert isinstance(tables, list), (name, tables)
        for t in tables:
            assert t == {"boxClass": "table-scroll", "boxChildren": 1, "boxParentIsBody": True,
                         "cls": "wrap-cells"}, (name, t)


def test_no_script_appends_a_table_straight_to_a_panel_body_or_holder():
    # the only places a table element is made are SD.table and the Radar's own table function, and
    # each one appends the table to a table-scroll box, never to the parent it was given
    sites = {}
    for name, text in all_texts().items():
        for m in re.finditer(r'SD\.el\("table"', text):
            sites.setdefault(name, []).append(m.start())
    assert sorted(sites) == ["COMMON_JS", "radar"], sites
    assert all(len(v) == 1 for v in sites.values()), sites
    for name, text in all_texts().items():
        assert not re.search(r"\b(parent|body|holder)\.appendChild\((table|t)\)", text), name
        assert not re.search(r"\.appendChild\(SD\.el\(\"table\"", text), name
    for name in sites:
        text = all_texts()[name]
        assert 'SD.el("div", null, "table-scroll")' in text, name
    # of the static scripts only the Screener's makes a table, one, in a table-scroll box of its own
    static = Path(__file__).resolve().parent.parent / "site" / "static"
    for js in static.glob("*.js"):
        found = re.findall(r"""["']table["']|\bSD\.table\b""", js.read_text(encoding="utf-8"))
        assert len(found) == (1 if js.name == "market.js" else 0), js.name
    screener = (static / "market.js").read_text(encoding="utf-8")
    assert 'parts.scroll = add(box, "div", "table-scroll sc-scroll");' in screener
    assert 'add(parts.scroll, "table"' in screener
