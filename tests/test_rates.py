import json
import math

import numpy as np
import pandas as pd
import pytest

from core.metrics import rates as M


def closes_from(returns, start=100.0, first="2025-01-02"):
    """Closes whose daily log returns are exactly `returns`."""
    idx = pd.bdate_range(first, periods=len(returns) + 1)
    return pd.Series(start * np.exp(np.concatenate([[0.0], np.cumsum(returns)])), index=idx)


def world(n=300, seed=3, noise=0.0, b_rates=-0.8, b_mkt=0.5):
    rng = np.random.default_rng(seed)
    rm, rb = rng.normal(0.0004, 0.01, n), rng.normal(0.0, 0.004, n)
    e = rng.normal(0.0, noise, n) if noise else np.zeros(n)
    return closes_from(0.0001 + b_mkt * rm + b_rates * rb + e), closes_from(rb), closes_from(rm), (rm, rb, e)


def test_exact_data_gives_back_the_two_slopes():
    y, bond, mkt, _ = world()
    out = M.rate_sensitivity(y, bond, mkt)
    assert out["n"] == 252 and out["beta_market"] == pytest.approx(0.5, abs=1e-6)
    assert out["beta_rates"] == pytest.approx(-0.8, abs=1e-6) and out["r2"] == pytest.approx(1.0, abs=1e-6)
    assert out["se_rates"] == pytest.approx(0.0, abs=1e-6)
    assert set(out) == {"n", "beta_rates", "se_rates", "t_rates", "beta_market", "r2", "corr_rates"}
    json.dumps(out, allow_nan=False)


def test_noisy_data_matches_an_independent_least_squares_and_white_errors():
    y, bond, mkt, (rm, rb, e) = world(noise=0.006)
    out = M.rate_sensitivity(y, bond, mkt)
    ry = (0.0001 + 0.5 * rm - 0.8 * rb + e)[-252:]
    X = np.column_stack([np.ones(252), rb[-252:], rm[-252:]])
    coef, *_ = np.linalg.lstsq(X, ry, rcond=None)
    resid = ry - X @ coef
    bread = np.linalg.inv(X.T @ X)
    cov = bread @ (X.T * resid ** 2) @ X @ bread * 252 / (252 - 3)
    assert out["beta_rates"] == pytest.approx(coef[1], abs=1e-6)
    assert out["beta_market"] == pytest.approx(coef[2], abs=1e-6)
    assert out["se_rates"] == pytest.approx(math.sqrt(cov[1, 1]), abs=1e-6)
    assert out["t_rates"] == pytest.approx(coef[1] / math.sqrt(cov[1, 1]), abs=1e-4)
    assert out["r2"] == pytest.approx(1 - resid @ resid / ((ry - ry.mean()) @ (ry - ry.mean())), abs=1e-6)
    assert out["corr_rates"] == pytest.approx(np.corrcoef(ry, rb[-252:])[0, 1], abs=1e-6)
    assert 0.0 < out["r2"] < 1.0 and out["se_rates"] > 0


def test_without_a_market_series_it_is_a_one_factor_fit():
    y, bond, _mkt, (rm, rb, e) = world(noise=0.006)
    out = M.rate_sensitivity(y, bond)
    ry = (0.0001 + 0.5 * rm - 0.8 * rb + e)[-252:]
    slope = np.polyfit(rb[-252:], ry, 1)[0]
    assert out["beta_market"] is None and out["beta_rates"] == pytest.approx(slope, abs=1e-6)
    # the rest of the one-factor fit, independently: White's estimator with n / (n - 2)
    X = np.column_stack([np.ones(252), rb[-252:]])
    coef, *_ = np.linalg.lstsq(X, ry, rcond=None)
    resid = ry - X @ coef
    bread = np.linalg.inv(X.T @ X)
    cov = bread @ (X.T * resid ** 2) @ X @ bread * 252 / (252 - 2)
    se = math.sqrt(cov[1, 1])
    assert out["se_rates"] == pytest.approx(se, abs=1e-6)
    assert out["t_rates"] == pytest.approx(coef[1] / se, abs=1e-4)
    assert out["r2"] == pytest.approx(1 - resid @ resid / ((ry - ry.mean()) @ (ry - ry.mean())), abs=1e-6)
    assert out["r2"] == pytest.approx(np.corrcoef(ry, rb[-252:])[0, 1] ** 2, abs=1e-6)   # one regressor


def test_scaling_the_proxy_scales_the_slope_and_leaves_t_alone():
    y, bond, mkt, (_rm, rb, _e) = world(noise=0.006)
    a = M.rate_sensitivity(y, bond, mkt)
    b = M.rate_sensitivity(y, closes_from(2 * rb), mkt)
    assert b["beta_rates"] == pytest.approx(a["beta_rates"] / 2, abs=1e-5)
    assert b["t_rates"] == pytest.approx(a["t_rates"], abs=1e-3)


def test_the_window_is_the_last_sessions_the_series_share():
    y, bond, mkt, _ = world(n=300)
    assert M.rate_sensitivity(y, bond, mkt, window=150)["n"] == 150
    late = bond.iloc[100:]                                   # the proxy starts later: 200 returns shared
    assert M.rate_sensitivity(y, late, mkt)["n"] == 200
    holes = y.copy()
    holes.iloc[250] = float("nan")                           # one bad close removes two returns
    assert M.rate_sensitivity(holes, bond, mkt)["n"] == 252
    assert M.rate_sensitivity(holes, bond, mkt, window=400)["n"] == 298


def test_cases_with_no_fit_give_none_and_never_raise():
    y, bond, mkt, _ = world(n=300)
    assert M.rate_sensitivity(y.iloc[:100], bond, mkt) is None            # 99 returns: under 120
    assert M.rate_sensitivity(y, bond.iloc[:100], mkt) is None
    flat = pd.Series(50.0, index=y.index)
    assert M.rate_sensitivity(flat, bond, mkt) is None                    # the ticker never moved
    assert M.rate_sensitivity(y, flat, mkt) is None                       # the proxy never moved
    assert M.rate_sensitivity(y, bond, bond) is None                      # market and proxy are one series
    assert M.rate_sensitivity(None, bond, mkt) is None and M.rate_sensitivity(y, None, mkt) is None
    assert M.rate_sensitivity(pd.Series(dtype=float), bond, mkt) is None
    bad = pd.Series([1.0, -2.0, 0.0, float("inf"), float("nan")] * 60, index=pd.bdate_range("2025-01-02", periods=300))
    assert M.rate_sensitivity(bad, bond, mkt) is None
    other_dates = pd.Series(y.to_numpy(), index=pd.bdate_range("2010-01-04", periods=len(y)))
    assert M.rate_sensitivity(other_dates, bond, mkt) is None             # no session in common


def test_a_series_that_is_also_a_regressor_gives_a_perfect_fit_and_no_t():
    _y, bond, mkt, _ = world(noise=0.006)
    own = M.rate_sensitivity(bond, bond, mkt)                             # the proxy on itself
    assert own["beta_rates"] == pytest.approx(1.0, abs=1e-6) and own["r2"] == pytest.approx(1.0, abs=1e-6)
    assert own["se_rates"] == 0.0 and own["t_rates"] is None
    mk = M.rate_sensitivity(mkt, bond, mkt)                               # the market on itself
    assert mk["beta_market"] == pytest.approx(1.0, abs=1e-6) and mk["beta_rates"] == pytest.approx(0.0, abs=1e-6)
    assert mk["se_rates"] == 0.0 and mk["t_rates"] is None
    json.dumps(own, allow_nan=False)
    json.dumps(mk, allow_nan=False)


def test_every_number_is_rounded_to_six_decimals_and_has_no_negative_zero():
    y, bond, mkt, _ = world(noise=0.006)
    out = M.rate_sensitivity(y, bond, mkt)
    for key, value in out.items():
        if isinstance(value, float):
            assert math.isfinite(value) and value == round(value, 6), key
            assert value != 0.0 or math.copysign(1.0, value) == 1.0, key


def test_a_slope_that_rounds_to_negative_zero_is_stored_as_positive_zero():
    y, bond, mkt, (_rm, rb, _e) = world(b_rates=-1e-9)       # exact data, a slope of -1e-9
    X = np.column_stack([np.ones(252), rb[-252:], _rm[-252:]])
    ry = (0.0001 + 0.5 * _rm - 1e-9 * rb)[-252:]
    raw = np.linalg.lstsq(X, ry, rcond=None)[0][1]
    assert raw < 0.0 and round(raw, 6) == 0.0 and math.copysign(1.0, round(raw, 6)) == -1.0
    out = M.rate_sensitivity(y, bond, mkt)
    assert out["beta_rates"] == 0.0 and math.copysign(1.0, out["beta_rates"]) == 1.0


def test_an_unusable_window_gives_no_fit_even_when_it_is_infinite():
    y, bond, mkt, _ = world()
    for bad in (float("inf"), float("-inf"), float("nan"), 0, -5, True, None, "x"):
        assert M.rate_sensitivity(y, bond, mkt, window=bad) is None, bad


def test_a_date_missing_from_one_series_is_the_same_as_a_bad_close_on_that_date():
    y, bond, mkt, _ = world(noise=0.006)
    gone = y.drop(y.index[[100, 200]])                       # two interior sessions are absent
    nan = y.copy()
    nan.iloc[[100, 200]] = float("nan")                      # the same two sessions have no usable close
    a = M.rate_sensitivity(gone, bond, mkt, window=400)
    b = M.rate_sensitivity(nan, bond, mkt, window=400)
    assert a is not None and a == b


def test_returns_span_one_step_of_the_joined_calendar_so_a_missing_date_removes_two_sessions():
    y, bond, mkt, _ = world(noise=0.006)                     # 300 returns
    gone = y.drop(y.index[[100, 200]])
    out = M.rate_sensitivity(gone, bond, mkt, window=400)
    assert out["n"] == 296                                   # differencing each series alone would give 298
    # independently: join the log closes on the union of the dates, difference, drop, fit
    logs = pd.concat({"y": np.log(gone), "r": np.log(bond), "m": np.log(mkt)}, axis=1, sort=True)
    frame = logs.diff().dropna()
    assert len(frame) == 296
    X = np.column_stack([np.ones(296), frame["r"], frame["m"]])
    coef = np.linalg.lstsq(X, frame["y"].to_numpy(), rcond=None)[0]
    assert out["beta_rates"] == pytest.approx(coef[1], abs=1e-6)
    assert out["beta_market"] == pytest.approx(coef[2], abs=1e-6)
    # the other pairing: each series differenced alone, then matched by date
    old = pd.concat({"y": np.log(gone).diff(), "r": np.log(bond).diff(), "m": np.log(mkt).diff()},
                    axis=1, join="inner").dropna()
    assert len(old) == 298
    Xo = np.column_stack([np.ones(298), old["r"], old["m"]])
    coef_old = np.linalg.lstsq(Xo, old["y"].to_numpy(), rcond=None)[0]
    assert abs(coef_old[1] - coef[1]) > 1e-4                 # a different answer, not a rounding
