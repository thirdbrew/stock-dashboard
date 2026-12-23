"""Rate sensitivity: how a ticker's daily returns moved with a Treasury fund's, in the past.

The model is an ordinary least squares fit of the ticker's daily LOG return on

    r_ticker = a + beta_rates * r_rates + beta_market * r_market + e

where r_rates is the daily log return of a rates proxy (a Treasury fund) and r_market is the
daily log return of a market fund (optional; without it the fit has one factor). Every
regressor is the SAME session's return as the ticker's, so the fit describes how the series
moved together on past days and nothing else: it says nothing about later sessions.

The fit uses the last `WINDOW` (252) sessions on which all the series have a usable return.
A close is usable when it is finite and positive. The log closes of the series are joined on the
union of their dates and only then differenced, so a return always spans one step of the joined
calendar: a bad close, or a date absent from any one series, removes the two returns that touch
it for all of them. Fewer than `MIN_SESSIONS` (120) common sessions give no fit.

The standard error of `beta_rates` is the heteroskedasticity-robust one (White's estimator,
bread * meat * bread, times the small-sample factor n / (n - k) with k the number of fitted
coefficients). `t_rates` is the slope over that standard error, and is None when the standard
error rounds to zero (a perfect fit has no meaningful t).

Every number returned is finite and rounded to six decimals, or the function returns None.
"""

import math

import numpy as np
import pandas as pd

WINDOW = 252
MIN_SESSIONS = 120
_COLLINEAR = 1.0 - 1e-9


def _log_closes(closes) -> pd.Series | None:
    """Log closes by date, sorted; a close that is not finite and positive is NaN (missing)."""
    if not isinstance(closes, pd.Series) or closes.empty:
        return None
    try:
        c = closes.astype(float)
        c = c[~c.index.duplicated(keep="last")].sort_index()
    except (TypeError, ValueError):
        return None
    usable = np.isfinite(c.to_numpy()) & (c.to_numpy() > 0)
    with np.errstate(all="ignore"):
        return pd.Series(np.where(usable, np.log(np.where(usable, c.to_numpy(), 1.0)), np.nan), index=c.index)


def _round(x) -> float | None:
    x = float(x)
    return round(x, 6) + 0.0 if math.isfinite(x) else None


def rate_sensitivity(closes, rates_closes, market_closes=None, window: int = WINDOW) -> dict | None:
    """Two-factor (or one-factor) regression of a ticker's daily log returns; see the module docstring."""
    try:
        if isinstance(window, bool) or int(window) < 1:
            return None
        window = int(window)
    except (TypeError, ValueError, OverflowError):
        return None

    series = {"y": _log_closes(closes), "rates": _log_closes(rates_closes)}
    if market_closes is not None:
        series["market"] = _log_closes(market_closes)
    if any(s is None for s in series.values()):
        return None
    # join the log closes on the union of the dates, difference, and keep the rows in which every
    # series has a return: a return spans one step of the joined calendar
    joined = pd.concat(series, axis=1, join="outer", sort=True)
    frame = joined.diff().dropna().tail(window)
    n = len(frame)
    if n < MIN_SESSIONS:
        return None

    y = frame["y"].to_numpy(dtype=float)
    cols = [frame["rates"].to_numpy(dtype=float)]
    if "market" in frame:
        cols.append(frame["market"].to_numpy(dtype=float))
    if np.ptp(y) == 0.0 or any(np.ptp(c) == 0.0 for c in cols):
        return None

    k = 1 + len(cols)
    with np.errstate(all="ignore"):
        if len(cols) == 2 and abs(np.corrcoef(cols[0], cols[1])[0, 1]) >= _COLLINEAR:
            return None
        z = np.column_stack([(c - c.mean()) / c.std() for c in cols])
        if not np.isfinite(z).all() or np.linalg.matrix_rank(z) < len(cols):
            return None
        X = np.column_stack([np.ones(n)] + cols)
        try:
            coef, *_ = np.linalg.lstsq(X, y, rcond=None)
            bread = np.linalg.inv(X.T @ X)
        except np.linalg.LinAlgError:
            return None
        resid = y - X @ coef
        cov = bread @ ((X.T * resid ** 2) @ X) @ bread * n / (n - k)
        se = math.sqrt(max(float(cov[1, 1]), 0.0))
        tss = float(((y - y.mean()) ** 2).sum())
        r2 = 1.0 - float(resid @ resid) / tss
        corr = float(np.corrcoef(y, cols[0])[0, 1])
        t_raw = float(coef[1]) / se if se > 0 else float("nan")

    se_out = _round(se)
    t_out = _round(t_raw) if se_out is not None and se_out != 0.0 else None
    out = {
        "n": int(n),
        "beta_rates": _round(coef[1]),
        "se_rates": se_out,
        "t_rates": t_out,
        "beta_market": _round(coef[2]) if len(cols) == 2 else None,
        "r2": _round(r2),
        "corr_rates": _round(corr),
    }
    required = ("beta_rates", "se_rates", "r2", "corr_rates") + (("beta_market",) if len(cols) == 2 else ())
    if any(out[key] is None for key in required):
        return None
    return out
