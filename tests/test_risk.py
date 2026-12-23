"""Tests for core.metrics.risk. Expected values are worked out by hand."""

import math

import numpy as np
import pandas as pd
import pytest

from core.metrics.risk import (
    beta,
    log_returns,
    max_drawdown,
    period_return,
    realized_vol,
    var95_1d,
)


def _idx(n):
    return pd.bdate_range("2024-01-02", periods=n)


def _series(values):
    values = list(values)
    return pd.Series(values, index=_idx(len(values)), dtype=float)


def test_period_return():
    idx = _idx(300)
    closes = pd.Series(np.arange(100.0, 400.0), idx)
    # P[-1] = 399, P[-1-21] = 378
    assert period_return(closes, 21) == pytest.approx(399 / 378 - 1)
    assert type(period_return(closes, 21)) is float


def test_log_returns():
    lr = log_returns(_series([100.0, 110.0, 99.0]))
    assert len(lr) == 2
    assert lr.iloc[0] == pytest.approx(math.log(1.1))
    assert lr.iloc[1] == pytest.approx(math.log(99.0 / 110.0))


def test_realized_vol_by_hand():
    # closes 100, 101, 100, 101, ...: log returns alternate +a, -a, ...
    # 22 closes -> 21 returns: 11 of +a, 10 of -a, a = ln(1.01)
    # mean = a/21; sample variance = (21 a^2 - 21 mean^2) / 20 = a^2 (21 - 1/21) / 20
    closes = _series([100.0 if i % 2 == 0 else 101.0 for i in range(22)])
    a = math.log(1.01)
    # the first return is +a (100 -> 101): 11 positive, 10 negative
    var = a * a * (21 - 1 / 21) / 20
    assert realized_vol(closes) == pytest.approx(math.sqrt(var) * math.sqrt(252))


def test_beta_two():
    rng = np.random.default_rng(7)
    idx = _idx(300)
    r_spy = rng.normal(0.0004, 0.01, 300)
    r_spy[0] = 0.0
    spy = pd.Series(100 * np.cumprod(1 + r_spy), idx)
    a = pd.Series(100 * np.cumprod(1 + 2 * r_spy), idx)
    assert beta(a, spy) == pytest.approx(2.0, abs=1e-9)

    # 10 dates missing from a. Returns are taken over the common dates, so build a's
    # closes from spy's returns on those same common dates: beta is still exactly 2.
    keep = np.ones(300, dtype=bool)
    keep[[20, 55, 90, 120, 150, 180, 210, 240, 260, 280]] = False
    spy_common = spy[keep]
    rc = spy_common.pct_change().fillna(0.0)
    a_gappy = pd.Series(100 * np.cumprod(1 + 2 * rc.to_numpy()), spy_common.index)
    assert len(a_gappy) == 290
    assert beta(a_gappy, spy) == pytest.approx(2.0, abs=1e-9)


def test_max_drawdown():
    # peak 120 then 90: 90/120 - 1 = -0.25; later 130 is a new high
    assert max_drawdown(_series([100, 120, 90, 130])) == pytest.approx(-0.25)


def test_var95():
    # returns -0.100, -0.099, ..., 0.099 (200 of them). Sorted s[0..199], s[k] = -0.100 + 0.001 k.
    # 5th percentile, linear: position 0.05 * 199 = 9.95 -> s[9] + 0.95 (s[10] - s[9])
    # = -0.091 + 0.95 * 0.001 = -0.09005, so VaR = 0.09005.
    r = -0.100 + 0.001 * np.arange(200)
    closes = _series(100 * np.concatenate([[1.0], np.cumprod(1 + r)]))
    assert len(closes) == 201
    v = var95_1d(closes)
    assert v == pytest.approx(0.09005, abs=1e-9)
    assert type(v) is float


def test_short_history():
    closes = _series(100 + np.arange(30.0))  # 30 closes, 29 returns
    spy = _series(100 + 2 * np.arange(30.0))
    assert period_return(closes, 63) is None
    assert beta(closes, spy) is None
    assert var95_1d(closes) is None
    rv = realized_vol(closes)
    assert isinstance(rv, float) and math.isfinite(rv)
    # fewer than 21 returns: None
    assert realized_vol(closes.iloc[:21]) is None


def test_empty_and_all_nan():
    empty = pd.Series([], dtype=float)
    nans = _series([np.nan] * 5)
    for s in (empty, nans):
        assert len(log_returns(s)) == 0
        assert period_return(s, 21) is None
        assert realized_vol(s) is None
        assert beta(s, s) is None
        assert max_drawdown(s) is None
        assert var95_1d(s) is None


def test_nan_mid_series():
    rng = np.random.default_rng(3)
    vals = 100 * np.cumprod(1 + rng.normal(0, 0.01, 300))
    spy_vals = 100 * np.cumprod(1 + rng.normal(0, 0.01, 300))
    idx = _idx(300)
    full = pd.Series(vals, idx)
    spy = pd.Series(spy_vals, idx)
    holed = full.copy()
    holed.iloc[50] = np.nan
    without = full.drop(full.index[50])
    assert period_return(holed, 63) == period_return(without, 63)
    assert realized_vol(holed) == realized_vol(without)
    assert max_drawdown(holed) == max_drawdown(without)
    assert var95_1d(holed) == var95_1d(without)
    assert beta(holed, spy) == beta(without, spy)
    for f in (period_return(holed, 63), realized_vol(holed), max_drawdown(holed),
              var95_1d(holed), beta(holed, spy)):
        assert type(f) is float and math.isfinite(f)


# ---- window-length pins: an explicit small n on a series longer than the window ----

def test_realized_vol_window_n21():
    # 19 wild closes, then 22 alternating 100/101 closes. n=21 uses exactly the last 21
    # log returns (all inside the alternating part); the wild part must not leak in.
    wild = [100.0, 150.0, 90.0, 200.0, 120.0, 60.0, 180.0, 70.0, 140.0, 95.0,
            160.0, 80.0, 170.0, 85.0, 130.0, 75.0, 190.0, 110.0, 100.0]
    tail = [100.0 if i % 2 == 0 else 101.0 for i in range(22)]
    closes = _series(wild[:-1] + tail)  # 18 wild + 22 tail = 40 closes
    assert len(closes) == 40
    # independent arithmetic: 11 returns of +a, 10 of -a (a = ln 1.01)
    a = math.log(1.01)
    rets = [a if i % 2 == 0 else -a for i in range(21)]
    m = sum(rets) / 21
    sd = math.sqrt(sum((x - m) ** 2 for x in rets) / 20)
    assert realized_vol(closes, n=21) == pytest.approx(sd * math.sqrt(252))


def test_beta_window_n60():
    # 99 returns; the last 60 have r_a = 2 r_b, the first 39 have r_a = -3 r_b.
    rng = np.random.default_rng(11)
    rb = rng.normal(0.0, 0.01, 99)
    ra = np.where(np.arange(99) < 39, -3 * rb, 2 * rb)
    bench = _series(100 * np.concatenate([[1.0], np.cumprod(1 + rb)]))
    asset = _series(100 * np.concatenate([[1.0], np.cumprod(1 + ra)]))
    assert beta(asset, bench, n=60, min_obs=60) == pytest.approx(2.0, abs=1e-9)


def test_max_drawdown_window_n4():
    # window = last 4 closes [200, 100, 150, 160]: worst is 100/200 - 1 = -0.5.
    # One more close (300) would give 100/300 - 1; one fewer (100, 150, 160) gives 0.
    assert max_drawdown(_series([300, 200, 100, 150, 160]), n=4) == pytest.approx(-0.5)


def test_var95_window_n60():
    # last 60 returns are -0.030, -0.029, ..., 0.029; the 40 before are -0.30.
    # Sorted s[k] = -0.030 + 0.001 k; position 0.05 * 59 = 2.95 -> s[2] + 0.95 * 0.001
    # = -0.028 + 0.00095 = -0.02705, so VaR = 0.02705.
    r = np.concatenate([np.full(40, -0.30), -0.030 + 0.001 * np.arange(60)])
    closes = _series(100 * np.concatenate([[1.0], np.cumprod(1 + r)]))
    assert var95_1d(closes, n=60) == pytest.approx(0.02705, abs=1e-9)


# ---- edge pins ----

def test_flat_benchmark_beta_none():
    asset = _series(100 + np.arange(80.0))
    assert beta(asset, _series([50.0] * 80)) is None


def test_flat_series_vol_zero():
    assert realized_vol(_series([100.0] * 30)) == 0.0


@pytest.mark.parametrize("name", ["period_return", "realized_vol", "max_drawdown",
                                  "var95_1d", "beta"])
def test_non_positive_close_is_missing(name):
    import warnings

    rng = np.random.default_rng(5)
    n = 120
    idx = _idx(n)
    clean = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, n)), idx)
    bench = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, n)), idx)
    dirty = clean.copy()
    dirty.iloc[40] = 0.0
    dirty.iloc[80] = -7.0
    removed = clean.drop([clean.index[40], clean.index[80]])
    calls = {
        "period_return": lambda c: period_return(c, 21),
        "realized_vol": realized_vol,
        "max_drawdown": max_drawdown,
        "var95_1d": var95_1d,
        "beta": lambda c: beta(c, bench),
    }
    f = calls[name]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        got = f(dirty)
        want = f(removed)
    assert type(got) is float and math.isfinite(got)
    assert got == pytest.approx(want, abs=1e-12, rel=0)
    if name == "beta":  # the bad closes may sit in the benchmark too
        bad_bench = bench.copy()
        bad_bench.iloc[40] = 0.0
        bad_bench.iloc[80] = -7.0
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            got_b = beta(clean, bad_bench)
        want_b = beta(clean, bench.drop([bench.index[40], bench.index[80]]))
        assert got_b == pytest.approx(want_b, abs=1e-12, rel=0)
