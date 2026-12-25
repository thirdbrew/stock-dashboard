import math
import warnings

import numpy as np
import pandas as pd
import pytest

from core.forecast import har
from core.forecast.bands import Z68, Z95, band, make_forecast

KEYS = {"sigma", "lo68", "hi68", "lo95", "hi95", "base_sigma", "base_lo68", "base_hi68",
        "base_lo95", "base_hi95", "fallback"}


def _closes(n, seed=0):
    r = np.random.default_rng(seed).normal(0, 0.01, n)
    return pd.Series(100 * np.exp(np.cumsum(r)), index=pd.bdate_range("2020-01-01", periods=n))


def test_band():
    assert band(0.1, 1.0) == pytest.approx((math.exp(-0.1) - 1, math.exp(0.1) - 1))
    assert (Z68, Z95) == (0.87, 1.96)


def test_long_history_uses_model():
    f = make_forecast(_closes(1000))
    assert set(f) == {5, 21}
    for h, rec in f.items():
        assert set(rec) == KEYS and rec["fallback"] == 0 and isinstance(rec["fallback"], int)
        assert all(type(v) is float and math.isfinite(v) for k, v in rec.items() if k != "fallback")
        assert rec["sigma"] != rec["base_sigma"]
        assert rec["lo68"] < 0 < rec["hi68"]


def test_deterministic():
    c = _closes(600)
    assert make_forecast(c) == make_forecast(c)


def test_short_history_falls_back():
    f = make_forecast(_closes(200))
    for rec in f.values():
        assert rec["fallback"] == 1 and rec["sigma"] == rec["base_sigma"]
        assert rec["lo95"] == rec["base_lo95"] and rec["hi68"] == rec["base_hi68"]


def test_negative_v_falls_back(monkeypatch):
    monkeypatch.setattr(har, "ols", lambda X, y: np.array([-1.0, 0, 0, 0]))
    f = make_forecast(_closes(600))
    assert all(rec["fallback"] == 1 and rec["sigma"] == rec["base_sigma"] for rec in f.values())


def test_closes_count_boundary():
    f = make_forecast(_closes(22))
    assert set(f) == {5, 21} and all(rec["fallback"] == 1 for rec in f.values())
    assert make_forecast(_closes(21)) is None
    assert make_forecast(pd.Series([], dtype=float)) is None


def test_nan_zero_negative_closes_equal_rows_removed():
    clean = _closes(400)
    dirty = clean.copy()
    bad = [50, 120, 121, 300]
    dirty.iloc[50] = np.nan
    dirty.iloc[120] = 0.0
    dirty.iloc[121] = -5.0
    dirty.iloc[300] = np.inf
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        got = make_forecast(dirty)
        want = make_forecast(clean.drop(clean.index[bad]))
    assert got is not None and got == want
    for rec in got.values():
        assert all(math.isfinite(v) for v in rec.values())


def test_all_bad_closes_is_none():
    assert make_forecast(pd.Series([np.nan, 0.0, -1.0] * 20)) is None


def test_95_contains_68_and_log_symmetry():
    for c in (_closes(1000), _closes(100, 3)):
        for rec in make_forecast(c).values():
            for p in ("", "base_"):
                lo68, hi68 = rec[p + "lo68"], rec[p + "hi68"]
                lo95, hi95 = rec[p + "lo95"], rec[p + "hi95"]
                assert lo95 < lo68 < 0 < hi68 < hi95
                assert math.log1p(rec[p + "hi68"]) == pytest.approx(-math.log1p(lo68), rel=1e-12)
                assert math.log1p(hi95) == pytest.approx(-math.log1p(lo95), rel=1e-12)
