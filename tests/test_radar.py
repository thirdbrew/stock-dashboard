import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.metrics import radar as R


def series(values):
    idx = pd.bdate_range("2026-01-05", periods=len(values))
    return pd.Series([float(v) for v in values], index=idx, name="close")


def fixed(sigma5):
    """A stand-in for make_forecast that records the series it was given."""
    seen = []

    def forecast(closes):
        seen.append(list(closes))
        return {5: {"sigma": sigma5}, 21: {"sigma": 2 * sigma5}}

    forecast.seen = seen
    return forecast


def test_sigma_one_day_is_the_five_session_sigma_over_root_five():
    assert R.sigma_one_day({5: {"sigma": 0.05}}) == pytest.approx(0.05 / math.sqrt(5))
    for bad in (None, {}, {5: {}}, {5: {"sigma": 0.0}}, {5: {"sigma": float("nan")}},
                {5: {"sigma": -0.1}}, {21: {"sigma": 0.1}}, {5: {"sigma": "0.05"}}):
        assert R.sigma_one_day(bad) is None, bad


def test_outside_uses_the_models_two_ranges():
    assert [R.outside(z) for z in (0.0, 0.86, -0.86)] == [0, 0, 0]
    assert [R.outside(z) for z in (0.87, -1.5, 1.95)] == [68, 68, 68]
    assert [R.outside(z) for z in (1.96, -3.0)] == [95, 95]
    assert R.outside(None) is None and R.outside(float("inf")) is None


def test_session_z_measures_the_last_session_against_the_range_before_it():
    f = fixed(0.05)
    out = R.session_z(series([100, 101, 100, 102]), forecast=f)
    assert f.seen == [[100.0, 101.0, 100.0]]                 # the forecast never sees the session it judges
    z = math.log(102 / 100) / (0.05 / math.sqrt(5))
    assert out == {"ret": 0.02, "z": round(z, 6), "outside": 68}    # z is 0.89
    f = fixed(0.05)
    out = R.session_z(series([100, 101, 100, 102]), back=1, forecast=f)
    assert f.seen == [[100.0, 101.0]]
    assert out["ret"] == round(100 / 101 - 1, 6) and out["z"] < 0


def test_session_z_outside_flags_and_its_empty_cases():
    big = R.session_z(series([100, 100, 100, 106]), forecast=fixed(0.05))
    assert big["outside"] == 95 and big["z"] == round(math.log(1.06) / (0.05 / math.sqrt(5)), 6)
    assert R.session_z(series([100, 100]), forecast=lambda c: None) is None
    assert R.session_z(series([100]), forecast=fixed(0.05)) is None
    assert R.session_z(series([100, 101]), back=1, forecast=fixed(0.05)) is None
    for sigma in (0.0, float("nan"), None):
        assert R.session_z(series([100, 101, 102]), forecast=lambda c, s=sigma: {5: {"sigma": s}}) is None
    flat = R.session_z(series([100, 100, 100]), forecast=fixed(0.05))
    assert flat == {"ret": 0.0, "z": 0.0, "outside": 0}
    json.dumps(big, allow_nan=False)
    dirty = pd.Series([100.0, float("nan"), -5.0, 101.0, 103.0], index=pd.bdate_range("2026-01-05", periods=5))
    f = fixed(0.05)
    assert R.session_z(dirty, forecast=f)["ret"] == round(103 / 101 - 1, 6)
    assert f.seen == [[100.0, 101.0]]


def _move_of_size(z_true, sigma_one_day=0.01, sign=1.0):
    """Closes whose last session has exactly this z against a fixed one-day sigma."""
    end = 100.0 * math.exp(sign * z_true * sigma_one_day)
    out = R.session_z(series([100, 100, 100, end]), forecast=fixed(sigma_one_day * math.sqrt(5)))
    return out


def test_z_is_stored_at_full_precision_and_the_flag_follows_the_size_shown():
    shown_95 = _move_of_size(1.957)
    assert shown_95["z"] == pytest.approx(1.957, abs=1e-6) and round(shown_95["z"], 6) == shown_95["z"]
    assert shown_95["z"] != round(shown_95["z"], 2)                      # not the shown size
    assert shown_95["outside"] == 95                                      # 1.957 is shown as 1.96
    below = _move_of_size(1.954)
    assert below["z"] == pytest.approx(1.954, abs=1e-6) and below["outside"] == 68
    assert _move_of_size(0.867)["outside"] == 68                          # shown as 0.87
    assert _move_of_size(0.864)["outside"] == 0                           # shown as 0.86
    down = _move_of_size(1.957, sign=-1.0)
    assert down["z"] == pytest.approx(-1.957, abs=1e-6) and down["outside"] == 95
    for out in (shown_95, below, down):
        json.dumps(out, allow_nan=False)


def test_the_flag_is_decided_on_the_stored_size_rounded_to_two_decimals():
    sigma = R.sigma_one_day({5: {"sigma": 0.01 * math.sqrt(5)}})
    for raw_z, stored_z, flag in ((1.9549996, 1.955, 95), (0.8650004, 0.865, 0)):
        end = 100.0 * math.exp(raw_z * 0.01)
        raw = math.log(end / 100.0) / sigma
        assert round(raw, 7) == raw_z                                     # the raw size, asserted first
        assert round(raw, 2) != round(round(raw, 6), 2)                   # the two roundings differ here
        out = _move_of_size(raw_z)
        assert out["z"] == stored_z
        assert out["outside"] == R.outside(round(stored_z, 2)) == flag    # as Python rounds the stored size
        assert round(stored_z, 2) == (1.96 if flag == 95 else 0.86)


def test_a_tiny_move_prints_as_zero_never_negative_zero():
    tiny = R.session_z(series([100, 100, 100, 100 * (1 - 1e-9)]), forecast=fixed(0.05))
    assert tiny["ret"] == 0.0 and tiny["z"] == 0.0
    assert math.copysign(1.0, tiny["ret"]) == 1.0 and math.copysign(1.0, tiny["z"]) == 1.0
    assert str(tiny["ret"]) == "0.0" and str(tiny["z"]) == "0.0"
    json.dumps(tiny, allow_nan=False)
    rise = R.rise_z(series([100, 100, 100, 100, 100, 100, 100 * (1 - 1e-9)]), forecast=fixed(0.05))
    assert math.copysign(1.0, rise["z"]) == 1.0 and math.copysign(1.0, rise["ret"]) == 1.0


def test_crowded_short_follows_the_flag_not_the_stored_z():
    top = R.conditions(None, None, {"ret": 0.1, "z": 1.957, "outside": 95}, None, None, True)
    assert top == [R.CROWDED_SHORT_RISING]                                # 1.957 is shown as 1.96
    down = R.conditions(None, None, {"ret": -0.1, "z": -2.5, "outside": 95}, None, None, True)
    assert down == []
    assert R.conditions(None, None, {"ret": 0.1, "z": 1.954, "outside": 68}, None, None, True) == []
    assert R.conditions(None, None, {"ret": 0.1, "z": 1.957, "outside": 95}, None, None, False) == []


def test_rise_z_uses_the_five_session_sigma_of_a_forecast_made_before_the_rise():
    f = fixed(0.05)
    closes = series([100, 100, 100, 101, 102, 103, 104, 112])
    out = R.rise_z(closes, forecast=f)
    assert f.seen == [[100.0, 100.0, 100.0]]
    assert out == {"ret": 0.12, "z": round(math.log(1.12) / 0.05, 6), "outside": 95}
    assert R.rise_z(series([100, 101, 102]), forecast=fixed(0.05)) is None


def test_extreme_52w_counts_sessions_at_a_window_high_or_low():
    out = R.extreme_52w(series([1, 2, 3, 2, 5, 4, 6, 1]), window=5)
    assert out == {"high": False, "low": True, "high_sessions": 2, "low_sessions": 1, "sessions": 4}
    assert R.extreme_52w(series([1, 2, 3, 4, 5]), window=5)["high"] is True
    assert R.extreme_52w(series([3, 3, 3, 3, 3]), window=5) == {
        "high": True, "low": True, "high_sessions": 1, "low_sessions": 1, "sessions": 1}
    assert R.extreme_52w(series([1, 2, 3]), window=5) == {
        "high": False, "low": False, "high_sessions": 0, "low_sessions": 0, "sessions": 0}
    assert R.extreme_52w(series(range(1, 400)))["high"] is True          # the default window is 252


def test_weekdays_until_skips_weekends():
    fri, mon = date(2026, 12, 4), date(2026, 12, 7)
    assert R.weekdays_until(fri, mon) == 1
    assert R.weekdays_until(fri, date(2026, 12, 11)) == 5
    assert R.weekdays_until(fri, date(2026, 12, 6)) == 0                  # a Sunday
    assert R.weekdays_until(mon, mon) == 0 and R.weekdays_until(mon, fri) == 0


def test_conditions_in_order_and_only_when_present():
    hi = {"high": True, "low": False, "high_sessions": 9, "low_sessions": 0, "sessions": 100}
    out95, in68 = {"ret": 0.05, "z": 2.4, "outside": 95}, {"ret": 0.001, "z": 0.1, "outside": 0}
    assert R.conditions(out95, out95, {"ret": 0.1, "z": 2.0, "outside": 95}, hi, 3, True) == [
        R.EARNINGS_SOON, R.HIGH_52W, R.OUTSIDE_TWICE, R.CROWDED_SHORT_RISING]
    assert R.conditions(out95, in68, None, None, None, None) == []
    assert R.conditions(None, None, {"ret": -0.1, "z": -2.5, "outside": 95}, None, 0, True) == []
    assert R.conditions(None, None, {"ret": 0.1, "z": 2.5, "outside": 95}, None, 6, False) == []
    low = dict(hi, high=False, low=True)
    assert R.conditions(None, None, None, low, 5, None) == [R.EARNINGS_SOON, R.LOW_52W]
    assert R.KINDS == (R.EARNINGS_SOON, R.HIGH_52W, R.LOW_52W, R.OUTSIDE_TWICE, R.CROWDED_SHORT_RISING)


def test_the_real_model_gives_a_finite_block_and_none_on_short_history():
    rng = np.random.default_rng(7)
    closes = pd.Series(100 * np.cumprod(1 + rng.normal(0.0003, 0.012, 400)),
                       index=pd.bdate_range("2025-01-01", periods=400))
    for out in (R.session_z(closes), R.session_z(closes, back=1), R.rise_z(closes)):
        assert set(out) == {"ret", "z", "outside"} and out["outside"] in (0, 68, 95)
        json.dumps(out, allow_nan=False)
    assert R.session_z(closes.iloc[:22]) is None                         # 21 closes before the session: no forecast


def test_the_module_computes_nothing_about_later_returns():
    text = (R.__file__ and open(R.__file__, encoding="utf-8").read()).lower()
    for word in ("forward", "next five", "hit rate", "shift(-"):
        assert word not in text, word
