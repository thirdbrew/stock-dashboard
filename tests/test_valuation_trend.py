"""Tests for trend_metrics().

Run: python -B -X utf8 -m pytest tests/test_valuation_trend.py -q

Synthetic data only -- no network. trend_metrics is a DESCRIPTION of price trend: not a gate, not
a tested signal. The tests pin two things:
  1. the arithmetic (200-day average, 12-1 momentum with the 21-day skip, R-squared on ln price),
  2. the edge cases (short history, non-positive closes, NaNs, flat series).
"""

import math

import numpy as np
import pandas as pd

from core.metrics.valuation_lib import trend_metrics, TREND_SMA_DAYS, TREND_LOOKBACK, TREND_SKIP

KEYS = {"vs_200d", "mom_12_1", "trend_r2", "state"}


def expo(rate, n=300, start=100.0):
    t = np.arange(n)
    return pd.Series(start * np.exp(rate * t))


def isnan(x):
    return isinstance(x, float) and math.isnan(x)


def assert_na(res):
    assert set(res) == KEYS
    assert isnan(res["vs_200d"]) and isnan(res["mom_12_1"]) and isnan(res["trend_r2"])
    assert res["state"] == "n/a"


# ---- a. / b. exact exponentials -------------------------------------------------------

def test_constants():
    assert (TREND_SMA_DAYS, TREND_LOOKBACK, TREND_SKIP) == (200, 252, 21)


def test_exact_exponential_rise():
    res = trend_metrics(expo(0.001))
    assert abs(res["trend_r2"] - 1.0) < 1e-9
    assert abs(res["mom_12_1"] - (math.exp(0.001 * 231) - 1)) < 1e-9
    assert res["vs_200d"] > 0
    assert res["state"] == "rising"


def test_exact_exponential_fall():
    res = trend_metrics(expo(-0.001))
    assert abs(res["trend_r2"] - 1.0) < 1e-9
    assert abs(res["mom_12_1"] - (math.exp(-0.001 * 231) - 1)) < 1e-9
    assert res["vs_200d"] < 0
    assert res["state"] == "falling"


# ---- c. / d. window arithmetic ---------------------------------------------------------

def test_vs_200d_uses_exactly_the_last_200_closes():
    s = pd.Series([100.0] * 299 + [110.0])
    res = trend_metrics(s)
    assert abs(res["vs_200d"] - (110 / 100.05 - 1)) < 1e-12


def test_momentum_skips_the_last_month():
    s = pd.Series([100.0] * 300)
    s.iloc[-21:] = 200.0
    res = trend_metrics(s)
    assert res["mom_12_1"] == 0.0
    assert res["vs_200d"] > 0
    assert res["state"] == "mixed"


# ---- e. history length -----------------------------------------------------------------

def test_too_short_history_is_na_and_minimum_is_finite():
    assert_na(trend_metrics(expo(0.001, n=252)))
    res = trend_metrics(expo(0.001, n=253))
    assert set(res) == KEYS
    assert all(math.isfinite(res[k]) for k in ("vs_200d", "mom_12_1", "trend_r2"))
    assert res["state"] == "rising"


# ---- f. NaNs ---------------------------------------------------------------------------

def test_nans_are_dropped():
    rng = np.random.default_rng(1)
    clean = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, 320))))
    dirty = clean.copy()
    for i in (0, 1, 2, 3, 4, 17, 90, 91, 200, 250, 301, 319):
        dirty.iloc[i] = np.nan
    res_dirty = trend_metrics(dirty)
    res_clean = trend_metrics(dirty.dropna())
    assert res_dirty == res_clean
    assert all(math.isfinite(res_dirty[k]) for k in ("vs_200d", "mom_12_1", "trend_r2"))
    # and it really differs from the un-dropped series (the NaNs were not silently ignored)
    assert res_dirty != trend_metrics(clean)


# ---- g. steadiness (R-squared) -----------------------------------------------------------

def _with_history(last252):
    """300 closes: 48 flat warm-up closes at the first value, then the 252 of interest."""
    return pd.Series(np.concatenate([np.full(48, last252[0]), last252]))


def test_v_shaped_path_has_low_r2():
    i = np.arange(252)
    logp = math.log(0.7) * (1 - np.abs(i - 125.5) / 125.5)   # -30% over 126 days, then back
    res = trend_metrics(_with_history(100 * np.exp(logp)))
    assert res["trend_r2"] < 0.1


def test_random_walk_is_less_steady_than_a_straight_line():
    n = 252
    target = math.log(1.2)
    line = 100 * np.exp(target * np.arange(n) / (n - 1))
    rng = np.random.default_rng(0)
    steps = rng.normal(0.0, 0.02, n - 1)
    steps = steps - steps.mean() + target / (n - 1)           # bridge: same start and end
    walk = 100 * np.exp(np.concatenate([[0.0], np.cumsum(steps)]))
    assert abs(walk[-1] / line[-1] - 1) < 1e-9
    r2_line = trend_metrics(_with_history(line))["trend_r2"]
    r2_walk = trend_metrics(_with_history(walk))["trend_r2"]
    assert abs(r2_line - 1.0) < 1e-9
    assert r2_walk < r2_line


# ---- h. bad prices, flat series ---------------------------------------------------------

def test_non_positive_close_in_window_is_na():
    for bad in (0.0, -5.0):
        for pos in (-1, -100, -253):
            s = expo(0.001, n=320)
            s.iloc[pos] = bad
            assert_na(trend_metrics(s))


def test_non_positive_close_before_window_is_ignored():
    s = expo(0.001, n=400)
    s.iloc[0] = 0.0
    res = trend_metrics(s)
    assert all(math.isfinite(res[k]) for k in ("vs_200d", "mom_12_1", "trend_r2"))


def test_flat_series():
    res = trend_metrics(pd.Series([100.0] * 300))
    assert isnan(res["trend_r2"])
    assert res["vs_200d"] == 0.0
    assert res["mom_12_1"] == 0.0
    assert res["state"] == "mixed"


# ---- i. return type ---------------------------------------------------------------------

def test_return_types():
    res = trend_metrics(expo(0.001))
    assert set(res) == KEYS
    for k in ("vs_200d", "mom_12_1", "trend_r2"):
        assert type(res[k]) is float
    assert type(res["state"]) is str


def test_empty_and_all_nan_do_not_raise():
    assert_na(trend_metrics(pd.Series([], dtype=float)))
    assert_na(trend_metrics(pd.Series([np.nan] * 400)))
    # na dict also has plain-float NaNs
    assert type(trend_metrics(pd.Series([], dtype=float))["vs_200d"]) is float
