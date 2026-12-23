"""Risk and compare metrics from adjusted closes.

Every input is a pandas Series of adjusted closes with a date index. A close that is NaN,
infinite or <= 0 is bad data and is treated as missing: it is dropped first, in every
function, so a gap is bridged and the return across it spans the missing session.
Every function returns a plain float or None (None when history is too short). Nothing
raises on short or empty input and nothing returns NaN.
"""

import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252
MIN_RETURNS_VOL = 21
MIN_RETURNS_VAR = 60


def _clean(closes: pd.Series) -> pd.Series:
    c = closes.astype(float)
    return c[np.isfinite(c) & (c > 0)]


def _num(x) -> float | None:
    """Plain float, or None if x is not finite."""
    x = float(x)
    return x if math.isfinite(x) else None


def log_returns(closes: pd.Series) -> pd.Series:
    """r_t = ln(P_t / P_{t-1}) on the NaN-free closes."""
    c = _clean(closes)
    return np.log(c / c.shift(1)).dropna()


def period_return(closes: pd.Series, n: int) -> float | None:
    """P[-1] / P[-1-n] - 1. None unless there are at least n + 1 closes."""
    c = _clean(closes)
    if len(c) < n + 1:
        return None
    return _num(c.iloc[-1] / c.iloc[-1 - n] - 1.0)


def realized_vol(closes: pd.Series, n: int = TRADING_DAYS) -> float | None:
    """Sample std (ddof 1) of the last min(n, available) log returns, times sqrt(252).

    Needs at least 21 log returns.
    """
    r = log_returns(closes).iloc[-n:]
    if len(r) < MIN_RETURNS_VOL:
        return None
    return _num(r.std(ddof=1) * math.sqrt(TRADING_DAYS))


def beta(closes: pd.Series, bench: pd.Series, n: int = TRADING_DAYS,
         min_obs: int = 60) -> float | None:
    """cov(r_a, r_b) / var(r_b), ddof 1, on daily simple returns of the last n common dates.

    The two close series are first cut to the dates both have, then
    r_t = P_t / P_{t-1} - 1 is taken on that common calendar. None if fewer than
    min_obs returns, or the benchmark has zero variance. The window is the last n
    RETURNS on the common dates (n + 1 common closes), as in the other functions.
    """
    both = pd.concat([_clean(closes), _clean(bench)], axis=1, join="inner")
    if len(both) < 2:
        return None
    r = both.pct_change().dropna().iloc[-n:]
    if len(r) < min_obs:
        return None
    ra = r.iloc[:, 0].to_numpy()
    rb = r.iloc[:, 1].to_numpy()
    var_b = np.var(rb, ddof=1)
    if var_b == 0:
        return None
    return _num(np.cov(ra, rb, ddof=1)[0, 1] / var_b)


def max_drawdown(closes: pd.Series, n: int = TRADING_DAYS) -> float | None:
    """min over the last n closes of (P_t / running max up to t - 1); a value <= 0.

    The running max starts at the first of the n closes. Needs at least 2 closes.
    """
    c = _clean(closes).iloc[-n:]
    if len(c) < 2:
        return None
    return _num((c / c.cummax() - 1.0).min())


def var95_1d(closes: pd.Series, n: int = TRADING_DAYS) -> float | None:
    """1-day historical VaR at 95%: minus the 5th percentile (numpy linear
    interpolation) of the last n daily simple returns. Needs at least 60 returns.
    """
    c = _clean(closes)
    r = (c / c.shift(1) - 1.0).dropna().iloc[-n:]
    if len(r) < MIN_RETURNS_VAR:
        return None
    return _num(-np.percentile(r.to_numpy(), 5))
