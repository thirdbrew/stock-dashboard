"""Radar arithmetic: what is true today, stated against the model's own range.

Three things are measured, all from adjusted closes:

* how the last session's move (or the last few sessions' move) compares with the range the
  volatility model implied BEFORE that move: the model is fitted only on the closes that
  came before the stretch being judged, so the range could not have seen it;
* whether the last close is the highest or lowest of the last 252 sessions (a yes or no,
  never a price level);
* a short list of named conditions that are present now.

Nothing here looks at what prices did after a condition appeared: Radar only describes the
present and the past. A close that is NaN, infinite or <= 0 is bad data and is dropped first,
as in the risk metrics. Every number returned is finite, or the function returns None.
"""

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from core.forecast.bands import make_forecast

Z68 = 0.87
Z95 = 1.96
WINDOW_52W = 252
SOON_WEEKDAYS = 5
RISE_SESSIONS = 5

EARNINGS_SOON = "EARNINGS_SOON"
HIGH_52W = "HIGH_52W"
LOW_52W = "LOW_52W"
OUTSIDE_TWICE = "OUTSIDE_TWICE"
CROWDED_SHORT_RISING = "CROWDED_SHORT_RISING"
KINDS = (EARNINGS_SOON, HIGH_52W, LOW_52W, OUTSIDE_TWICE, CROWDED_SHORT_RISING)


def _clean(closes: pd.Series) -> pd.Series:
    c = closes.astype(float)
    return c[np.isfinite(c) & (c > 0)]


def _sigma(forecast_result, horizon: int) -> float | None:
    """The sigma of one horizon of a forecast result, or None unless finite and positive."""
    if not isinstance(forecast_result, dict):
        return None
    block = forecast_result.get(horizon)
    if not isinstance(block, dict):
        return None
    s = block.get("sigma")
    if isinstance(s, bool) or not isinstance(s, (int, float, np.floating, np.integer)):
        return None
    s = float(s)
    return s if math.isfinite(s) and s > 0 else None


def sigma_one_day(forecast) -> float | None:
    """The 5-session sigma over the square root of 5: the straight line of variance the cone draws."""
    s = _sigma(forecast, 5)
    return None if s is None else s / math.sqrt(5)


def outside(z) -> int | None:
    """95 when |z| reaches the wide range, 68 when it reaches the narrow one, else 0."""
    if z is None or isinstance(z, bool):
        return None
    try:
        z = float(z)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(z):
        return None
    if abs(z) >= Z95:
        return 95
    if abs(z) >= Z68:
        return 68
    return 0


def _move(start: float, end: float, sigma: float) -> dict | None:
    """A move as {"ret", "z", "outside"}: `ret` and `z` are kept to six decimals (no negative zero)
    and `outside` is decided on the STORED `z` rounded to two decimals, the size the page shows."""
    ret = end / start - 1.0
    z = math.log(end / start) / sigma
    if not (math.isfinite(ret) and math.isfinite(z)):
        return None
    stored = round(z, 6) + 0.0
    return {"ret": round(ret, 6) + 0.0, "z": stored, "outside": outside(round(stored, 2))}


def session_z(closes: pd.Series, back: int = 0, forecast=make_forecast) -> dict | None:
    """The session `back` sessions before the last, against the one-day sigma set before it."""
    if back < 0:
        return None
    c = _clean(closes)
    i = len(c) - 1 - back
    if i < 1:
        return None
    sigma = sigma_one_day(forecast(c.iloc[:i]))
    if sigma is None:
        return None
    return _move(float(c.iloc[i - 1]), float(c.iloc[i]), sigma)


def rise_z(closes: pd.Series, sessions: int = RISE_SESSIONS, forecast=make_forecast) -> dict | None:
    """The move over the last `sessions` sessions, against the 5-session sigma set before them."""
    if sessions < 1:
        return None
    c = _clean(closes)
    n = len(c)
    if n < sessions + 1:
        return None
    sigma = _sigma(forecast(c.iloc[:n - sessions]), 5)
    if sigma is None:
        return None
    return _move(float(c.iloc[n - 1 - sessions]), float(c.iloc[-1]), sigma)


def extreme_52w(closes: pd.Series, window: int = WINDOW_52W) -> dict:
    """Sessions whose close is a high or a low of the `window` closes ending at them."""
    out = {"high": False, "low": False, "high_sessions": 0, "low_sessions": 0, "sessions": 0}
    c = _clean(closes)
    if window < 1 or len(c) < window:
        return out
    hi = c.rolling(window).max().iloc[window - 1:]
    lo = c.rolling(window).min().iloc[window - 1:]
    last = c.iloc[window - 1:]
    is_high = (last >= hi).to_numpy()
    is_low = (last <= lo).to_numpy()
    out["high"] = bool(is_high[-1])
    out["low"] = bool(is_low[-1])
    out["high_sessions"] = int(is_high.sum())
    out["low_sessions"] = int(is_low.sum())
    out["sessions"] = int(len(last))
    return out


def weekdays_until(start: date, end: date) -> int:
    """Weekdays after `start` up to and including `end`; 0 when `end` is not later."""
    if end <= start:
        return 0
    return sum(1 for k in range(1, (end - start).days + 1)
               if (start + timedelta(days=k)).weekday() < 5)


def conditions(move, prev, rise, extreme, earnings_weekdays, short_top_tenth) -> list[str]:
    """The named conditions present now, in the order of KINDS. Any argument may be None."""
    found = []
    if (isinstance(earnings_weekdays, int) and not isinstance(earnings_weekdays, bool)
            and 1 <= earnings_weekdays <= SOON_WEEKDAYS):
        found.append(EARNINGS_SOON)
    if extreme and extreme.get("high"):
        found.append(HIGH_52W)
    if extreme and extreme.get("low"):
        found.append(LOW_52W)
    if move and prev and move.get("outside") == 95 and prev.get("outside") == 95:
        found.append(OUTSIDE_TWICE)
    if (short_top_tenth is True and rise and rise.get("outside") == 95
            and rise.get("z") is not None and rise["z"] > 0):
        found.append(CROWDED_SHORT_RISING)
    return found
