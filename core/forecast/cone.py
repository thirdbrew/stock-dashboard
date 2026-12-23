"""The forecast cone and the past monthly brackets, as pure functions.

The cone is drawn for the eye between the two logged horizons (5 and 21 sessions): it is built
from the two logged sigmas and is never logged or graded. The past brackets are picked from the
forecast log: the 21-session range of one ticker at each date it came due on the monthly grid.
Every number is a fraction (0.02 means 2 percent) rounded to 6 decimals, a plain float.
"""

import math
from datetime import date

import pandas as pd

from core.forecast.bands import Z68, Z95, band
from core.forecast.grader import outcome_date
from core.forecast.scorecard import on_grid

CONE_SESSIONS = 21
BRACKET_HORIZON = 21
MAX_BRACKETS = 12

_BOUNDS = ("lo68", "hi68", "lo95", "hi95")


def _r6(x: float) -> float:
    return round(float(x), 6) + 0.0          # + 0.0 turns a negative zero into 0.0


def _valid(sigma) -> bool:
    return (sigma is not None and not isinstance(sigma, bool)
            and math.isfinite(sigma) and sigma >= 0)


def cone(sigma5: float | None, sigma21: float | None, n: int = CONE_SESSIONS) -> list[dict]:
    """Bounds for sessions 1 to n from the 5 and 21 session sigmas, or [] when either is unusable.

    Variance grows in a straight line from 0: V_k = V5 k / 5 up to k = 5, then straight on to
    V21 at k = 21 (V21 is raised to V5 when it is lower, so the cone never narrows). Entry k
    holds the 68 and 95 percent bounds of band(sqrt(V_k), z).
    """
    if not _valid(sigma5) or not _valid(sigma21):
        return []
    v5 = float(sigma5) ** 2
    v21 = max(float(sigma21) ** 2, v5)
    out = []
    for k in range(1, n + 1):
        v = v5 * k / 5 if k <= 5 else v5 + (v21 - v5) * (k - 5) / 16
        s = math.sqrt(v)
        try:
            lo68, hi68 = band(s, Z68)
            lo95, hi95 = band(s, Z95)
        except OverflowError:
            return []
        entry = {"k": k, "lo68": _r6(lo68), "hi68": _r6(hi68), "lo95": _r6(lo95), "hi95": _r6(hi95)}
        if not all(math.isfinite(entry[b]) for b in _BOUNDS):
            return []
        out.append(entry)
    return out


def past_brackets(log: pd.DataFrame, ticker: str, first_date: date | None, sessions: list[date],
                  as_of: date, limit: int = MAX_BRACKETS) -> list[dict]:
    """The 21-session ranges of one ticker on its monthly grid whose outcome session has closed.

    Rows of `ticker` with horizon 21 whose date is on the grid that starts at `first_date`; the
    outcome date is the 21st session after the row's date and must exist and be on or before
    `as_of`. One entry per date (the first in log order), oldest first, the last `limit` kept.
    """
    if first_date is None or log is None or len(log) == 0:
        return []
    rows = log[(log["ticker"] == ticker) & (log["horizon"] == BRACKET_HORIZON)]
    if len(rows) == 0:
        return []
    by_date: dict[date, object] = {}
    for rec in rows.itertuples(index=False):
        by_date.setdefault(date.fromisoformat(str(rec.date)), rec)
    grid = on_grid(list(by_date), first_date, BRACKET_HORIZON, sessions)
    out = []
    for d in sorted(grid):
        o = outcome_date(d, BRACKET_HORIZON, sessions)
        if o is None or o > as_of:
            continue
        rec = by_date[d]
        out.append({"date": d.isoformat(), "outcome_date": o.isoformat(),
                    **{b: _r6(getattr(rec, b)) for b in _BOUNDS}})
    return out[-limit:] if limit > 0 else []
