"""HAR volatility model: tomorrow's variance explained by yesterday's, last week's
and last month's average squared log return.

r_t is the daily log return and q_t = r_t ** 2. The regressors at day t are
d_t = q_t, w_t = mean(q over the last 5 days) and m_t = mean(q over the last 22 days).
The target for horizon h is y_t = mean(q_{t+1..t+h}).

Every function is pure and deterministic, and none raises on bad data: a fallback case
returns None.
"""

import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

HORIZONS = (5, 21)
W_DAYS = 5
M_DAYS = 22
BASELINE_DAYS = 21


def _windows(q: np.ndarray, k: int) -> np.ndarray:
    """Mean of every run of k consecutive values; entry i covers q[i : i + k]."""
    return sliding_window_view(q, k).mean(axis=1)


def har_design(logret: np.ndarray, h: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(X, y, x_last): X has columns d, w, m (no intercept), one row per day t that has
    22 days of history and h days after it; x_last is the same three regressors at the
    last day. With fewer than 22 returns X is empty and x_last is NaN.
    """
    r = np.asarray(logret, dtype=float)
    n = len(r)
    if n < M_DAYS:
        return np.empty((0, 3)), np.empty(0), np.full(3, np.nan)
    q = r * r
    # regressors at every day t = 21 .. n - 1
    d = q[M_DAYS - 1:]
    w = _windows(q, W_DAYS)[M_DAYS - W_DAYS:]
    m = _windows(q, M_DAYS)
    x_all = np.column_stack([d, w, m])
    x_last = x_all[-1]
    rows = n - h - (M_DAYS - 1)
    if rows <= 0:
        return np.empty((0, 3)), np.empty(0), x_last
    y = _windows(q, h)[M_DAYS:][:rows]
    return x_all[:rows], y, x_last


def ols(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Least squares with an intercept: returns [b0, b1, ..., bk], intercept first.
    Minimum-norm solution when the columns are collinear (numpy.linalg.lstsq).
    """
    A = np.column_stack([np.ones(len(X)), X])
    return np.linalg.lstsq(A, y, rcond=None)[0]


def har_sigma(logret: np.ndarray, h: int, window: int = 756,
              min_rows: int = 252) -> float | None:
    """sqrt(h * v), where v is the HAR forecast of mean daily variance over the next h
    days, fitted on the last `window` usable rows. None means fall back: fewer than
    min_rows rows, a non-finite coefficient, or v not positive and finite.
    """
    r = np.asarray(logret, dtype=float)
    if not np.all(np.isfinite(r)):
        return None
    X, y, x_last = har_design(r, h)
    if len(X) < min_rows or len(X) == 0:
        return None
    try:
        b = np.asarray(ols(X[-window:], y[-window:]), dtype=float)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(b)):
        return None
    v = float(b @ np.concatenate([[1.0], x_last]))
    if not math.isfinite(v) or v <= 0:
        return None
    sigma = math.sqrt(h * v)
    return sigma if math.isfinite(sigma) else None


def baseline_sigma(logret: np.ndarray, h: int) -> float | None:
    """sqrt(mean q over the last 21 returns) * sqrt(h). None with fewer than 21 returns."""
    r = np.asarray(logret, dtype=float)[-BASELINE_DAYS:]
    if len(r) < BASELINE_DAYS:
        return None
    sigma = math.sqrt(float(np.mean(r * r)) * h)
    return sigma if math.isfinite(sigma) else None
