import math
import warnings

import numpy as np
import pytest

from core.forecast import har
from core.forecast.har import baseline_sigma, har_design, har_sigma, ols


def _rets(n, seed=0, scale=0.01):
    return np.random.default_rng(seed).normal(0, scale, n)


def _hand_sigma(r, h, rows):
    """Hand fit on exactly the last `rows` rows of the design."""
    X, y, x_last = har_design(r, h)
    b = ols(X[-rows:], y[-rows:])
    return math.sqrt(h * float(b @ np.concatenate([[1.0], x_last])))


def test_design_hand_rows():
    r = np.arange(1, 31) * 0.001
    X, y, x_last = har_design(r, 5)
    assert len(X) == 4 and y[0] == pytest.approx(np.mean(r[22:27] ** 2))
    assert X[0] == pytest.approx([r[21] ** 2, np.mean(r[17:22] ** 2), np.mean(r[0:22] ** 2)])
    assert x_last == pytest.approx([r[29] ** 2, np.mean(r[25:30] ** 2), np.mean(r[8:30] ** 2)])
    assert X.shape == (4, 3) and y.shape == (4,)
    assert y[-1] == pytest.approx(np.mean(r[25:30] ** 2))


def test_design_too_short_is_empty():
    X, y, x_last = har_design(_rets(21), 5)
    assert X.shape == (0, 3) and len(y) == 0 and x_last.shape == (3,)
    X, y, x_last = har_design(_rets(26), 5)  # 26 - 5 - 21 = 0 rows
    assert len(X) == 0 and np.all(np.isfinite(x_last))


def test_ols_recovers():
    rng = np.random.default_rng(1)
    X = rng.uniform(0, 1e-3, (200, 3))
    y = 1e-5 + 0.3 * X[:, 0] + 0.4 * X[:, 1] + 0.2 * X[:, 2]
    b = ols(X, y)
    assert len(b) == 4
    assert b == pytest.approx([1e-5, 0.3, 0.4, 0.2], abs=1e-10)


def test_constant_magnitude():
    r = np.tile([0.01, -0.01], 500)
    assert har_sigma(r, 5) == pytest.approx(0.01 * 5 ** 0.5, rel=1e-9)
    assert baseline_sigma(r, 21) == pytest.approx(0.01 * 21 ** 0.5)


def test_negative_v_returns_none(monkeypatch):
    monkeypatch.setattr(har, "ols", lambda X, y: np.array([-1.0, 0, 0, 0]))
    assert har_sigma(_rets(600), 5) is None


def test_non_finite_coefficient_returns_none(monkeypatch):
    monkeypatch.setattr(har, "ols", lambda X, y: np.array([1e-5, np.nan, 0, 0]))
    assert har_sigma(_rets(600), 5) is None


def test_non_finite_returns_give_none_without_warning():
    r = _rets(600)
    r[300] = np.nan
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert har_sigma(r, 5) is None


def test_window_uses_exactly_the_last_window_rows():
    # early part is a clearly different regime, so every extra row moves the fit
    r = np.concatenate([_rets(300, 1, 0.04), _rets(300, 2, 0.005)])
    h, W = 5, 100
    got = har_sigma(r, h, window=W, min_rows=50)
    assert got == pytest.approx(_hand_sigma(r, h, W), rel=1e-12)
    assert got != pytest.approx(_hand_sigma(r, h, W + 1), rel=1e-9)
    assert got != pytest.approx(_hand_sigma(r, h, W - 1), rel=1e-9)


def test_min_rows_boundary():
    h, mr = 5, 100
    rows_needed = mr + h + 21  # returns that give exactly mr rows
    assert len(har_design(_rets(rows_needed), h)[0]) == mr
    assert har_sigma(_rets(rows_needed), h, min_rows=mr) is not None
    assert har_sigma(_rets(rows_needed - 1), h, min_rows=mr) is None


def test_baseline_uses_exactly_the_last_21_returns():
    base = np.full(40, 0.01)
    ref = baseline_sigma(base, 5)
    assert ref == pytest.approx(0.01 * 5 ** 0.5)
    out = base.copy(); out[-22] = 0.2
    assert baseline_sigma(out, 5) == ref
    inn = base.copy(); inn[-21] = 0.2
    assert baseline_sigma(inn, 5) != pytest.approx(ref, rel=1e-6)


def test_baseline_length_boundary():
    assert baseline_sigma(np.full(20, 0.01), 5) is None
    assert isinstance(baseline_sigma(np.full(21, 0.01), 5), float)


def test_the_horizons_are_defined_once_and_shared():
    import re
    from pathlib import Path

    import build
    from core.forecast import bands, har, scorecard
    import panels.bands
    import panels.scorecard
    assert har.HORIZONS == (5, 21)
    for module in (bands, scorecard, panels.bands, panels.scorecard, build):
        assert module.HORIZONS is har.HORIZONS, module.__name__
    root = Path(__file__).resolve().parent.parent
    definitions = [p.relative_to(root).as_posix() for folder in ("core", "panels", "local")
                   for p in sorted((root / folder).rglob("*.py"))
                   if re.search(r"^HORIZONS\s*=", p.read_text(encoding="utf-8"), re.M)]
    if re.search(r"^HORIZONS\s*=", (root / "build.py").read_text(encoding="utf-8"), re.M):
        definitions.append("build.py")
    assert definitions == ["core/forecast/har.py"]
