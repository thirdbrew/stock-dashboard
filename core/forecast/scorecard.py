"""Scorecard: how often the logged bands held, and whether the model beats a trailing baseline.

Techniques: coverage with a Student-t confidence interval across forecast dates (dates are the
independent unit, since tickers on one date move together); a Diebold-Mariano test, with a
Newey-West (Bartlett kernel) long-run variance, on the per-date difference of mean Winkler
interval scores (baseline minus model, so positive favours the model). Only non-overlapping
forecasts are scored: each horizon h uses every h-th session from the first forecast date.

The pass rule is fixed in advance and named RULE ("dm-1"). The verdict is decided only on look
dates: the first forecast date plus 6, 12 and 24 months, then every 12 months. At a look the
sample is every scored date whose outcome date is on or before the look date, and the page may say
"better than the baseline" only when that sample holds at least MIN_DATES dates and the DM
statistic is at least DM_BAR. Between looks the verdict, the statistic and the sample size of the
latest look are those of that look, recomputed from the grades each night: dates that mature after
the look never enter it, but a grade written late for a date whose outcome date is on or before the
look does, so the figures of a look can change when such a grade arrives. The live figures (dates
scored, coverage, mean scores) still update every night; a live test statistic does not exist in
the output.
"""

import math
from bisect import bisect_left
from datetime import date

import numpy as np
import pandas as pd
from scipy import stats

from core.forecast.har import HORIZONS

VERDICT_BETTER = "better than the baseline"
VERDICT_NOT_SHOWN = "not shown to be better"

RULE = "dm-1"
DM_BAR = 2.0
# A floor is needed because, at small samples, a Diebold-Mariano test with an estimated long-run
# variance rejects a true "no difference" more often than its nominal rate, more so when the score
# differences are skewed. It is 45, below the roughly 50 scored dates the 5-session horizon has at
# its 12-month look, so that look clears the floor in any year.
MIN_DATES = 45
LOOK_MONTHS_FIRST = (6, 12, 24)  # then every 12 months: 36, 48, ...
_ZERO_SD = 1e-12  # a spread this small is float noise from identical values
_ZERO_LRV = 1e-18  # a long-run variance this small is float noise from identical values


def on_grid(dates, first: date, h: int, sessions: list[date]) -> set[date]:
    """Dates whose session index is a non-negative multiple of h from the grid origin.

    The origin is the position of `first` in `sessions`, or the first session after it when
    `first` is not a session. Dates that are not sessions, or lie before the origin, are off.
    """
    origin = bisect_left(sessions, first)
    pos = {d: i for i, d in enumerate(sessions)}
    out = set()
    for d in dates:
        i = pos.get(d)
        if i is not None and i >= origin and (i - origin) % h == 0:
            out.add(d)
    return out


def look_dates(first: date, as_of: date) -> tuple[date | None, date]:
    """(the latest look date on or before as_of or None, the first look date after as_of).

    Looks are first + 6, 12 and 24 months, then every 12 months (36, 48, ...), by calendar month
    arithmetic (`pd.DateOffset`, which clamps to the end of a short month)."""
    start = pd.Timestamp(first)
    latest = None
    months = 0
    while True:
        months = next((m for m in LOOK_MONTHS_FIRST if m > months), months + 12)
        look = (start + pd.DateOffset(months=months)).date()
        if look > as_of:
            return latest, look
        latest = look


def nw_lag(n: int) -> int:
    """The Newey-West lag for n observations: floor(4 * (n / 100) ** (2 / 9))."""
    # the float formula gives the exact floor for every sample size that can be reached here
    return int(math.floor(4 * (n / 100) ** (2 / 9)))


def long_run_variance(d: np.ndarray, lag: int) -> float:
    """Newey-West long-run variance with Bartlett weights, in the population form.

    gamma_j = (1/n) * sum over t > j of (d_t - dbar) * (d_(t-j) - dbar), with dbar the mean of the
    whole sample, and lrv = gamma_0 + 2 * sum over j = 1..lag of (1 - j / (lag + 1)) * gamma_j."""
    x = np.asarray(d, dtype=float)
    n = len(x)
    dev = x - x.mean()
    lrv = float(np.dot(dev, dev)) / n
    for j in range(1, lag + 1):
        gamma = float(np.dot(dev[j:], dev[:n - j])) / n
        lrv += 2.0 * (1.0 - j / (lag + 1)) * gamma
    return float(lrv)


def dm_statistic(d: np.ndarray) -> tuple[float | None, int | None]:
    """(DM, lag) for the differences d: DM = dbar / sqrt(lrv / n).

    No statistic with fewer than 2 values (both None); no statistic when the long-run variance is
    at most 1e-18 (DM None, the lag still reported)."""
    x = np.asarray(d, dtype=float)
    n = len(x)
    if n < 2:
        return None, None
    lag = nw_lag(n)
    lrv = long_run_variance(x, lag)
    if not lrv > _ZERO_LRV:
        return None, lag
    return float(x.mean() / math.sqrt(lrv / n)), lag


def _look(first_date: date | None, as_of: date, outcomes: list[date],
          diff: np.ndarray) -> tuple[str, dict]:
    """(verdict, look block) from the per-date differences `diff` (in forecast-date order) and
    the outcome date of each. Nothing here reads any date after the latest look."""
    if first_date is None:
        return VERDICT_NOT_SHOWN, {"date": None, "n_dates": 0, "dm": None, "lag": None,
                                   "next": None}
    latest, upcoming = look_dates(first_date, as_of)
    if latest is None:
        return VERDICT_NOT_SHOWN, {"date": None, "n_dates": 0, "dm": None, "lag": None,
                                   "next": upcoming.isoformat()}
    at_look = np.array([o <= latest for o in outcomes], dtype=bool)
    sample = diff[at_look]
    dm, lag = dm_statistic(sample)
    better = len(sample) >= MIN_DATES and dm is not None and dm >= DM_BAR
    return (VERDICT_BETTER if better else VERDICT_NOT_SHOWN,
            {"date": latest.isoformat(), "n_dates": int(len(sample)), "dm": dm, "lag": lag,
             "next": upcoming.isoformat()})


def _coverage(per_date: np.ndarray) -> dict:
    """Mean over dates with a clipped Student-t interval (n - 1 degrees of freedom)."""
    n = len(per_date)
    if n == 0:
        return {"mean": None, "lo": None, "hi": None}
    mean = float(per_date.mean())
    if n == 1:
        return {"mean": mean, "lo": None, "hi": None}
    sd = float(per_date.std(ddof=1))
    if sd <= _ZERO_SD:
        return {"mean": mean, "lo": mean, "hi": mean}
    half = float(stats.t.ppf(0.975, n - 1)) * sd / math.sqrt(n)
    return {"mean": mean, "lo": max(0.0, mean - half), "hi": min(1.0, mean + half)}


def _empty_horizon(first_date: date | None = None, as_of: date | None = None) -> dict:
    blank = {"mean": None, "lo": None, "hi": None}
    verdict, look = _look(first_date, as_of, [], np.array([], dtype=float))
    return {"n_dates": 0, "coverage68": dict(blank), "coverage95": dict(blank),
            "is_model_mean": None, "is_base_mean": None, "diff_mean": None,
            "verdict": verdict, "look": look,
            "calibration": [{"nominal": 0.68, "observed": None, "lo": None, "hi": None},
                            {"nominal": 0.95, "observed": None, "lo": None, "hi": None}]}


def _horizon(grades: pd.DataFrame, h: int, first_date: date, as_of: date,
             sessions: list[date]) -> dict:
    rows = grades[grades["horizon"].astype(int) == h]
    if rows.empty:
        return _empty_horizon(first_date, as_of)
    iso = {s: date.fromisoformat(str(s)) for s in rows["date"].unique()}
    rows = rows.assign(_d=rows["date"].map(iso))
    keep = on_grid(set(iso.values()), first_date, h, sessions)
    rows = rows[rows["_d"].isin(keep)]
    if rows.empty:
        return _empty_horizon(first_date, as_of)
    per_date = rows.groupby("_d")[["hit68", "hit95", "is95", "base_is95"]].mean().sort_index()
    # one outcome date per forecast date (every row of a date and horizon shares it); the latest
    # is taken, so a date counts at a look only when all of its rows have matured by then
    outcome = rows.groupby("_d")["outcome_date"].max().sort_index()
    outcomes = [date.fromisoformat(str(o)) for o in outcome]
    n = len(per_date)
    c68 = _coverage(per_date["hit68"].to_numpy(dtype=float))
    c95 = _coverage(per_date["hit95"].to_numpy(dtype=float))
    model = per_date["is95"].to_numpy(dtype=float)
    base = per_date["base_is95"].to_numpy(dtype=float)
    diff = base - model
    diff_mean = float(diff.mean())
    verdict, look = _look(first_date, as_of, outcomes, diff)
    return {"n_dates": int(n), "coverage68": c68, "coverage95": c95,
            "is_model_mean": float(model.mean()), "is_base_mean": float(base.mean()),
            "diff_mean": diff_mean, "verdict": verdict, "look": look,
            "calibration": [{"nominal": 0.68, "observed": c68["mean"], "lo": c68["lo"],
                             "hi": c68["hi"]},
                            {"nominal": 0.95, "observed": c95["mean"], "lo": c95["lo"],
                             "hi": c95["hi"]}]}


def build_scorecard(grades: pd.DataFrame, first_date: date | None, as_of: date,
                    sessions: list[date]) -> dict:
    """The scorecard.json content: plain str, int, float, None, list and dict only."""
    horizons = {}
    for h in HORIZONS:
        if first_date is None or grades is None or grades.empty:
            horizons[str(h)] = _empty_horizon(first_date, as_of)
        else:
            horizons[str(h)] = _horizon(grades, h, first_date, as_of, sessions)
    return {"rule": RULE, "as_of": as_of.isoformat(),
            "first_forecast_date": first_date.isoformat() if first_date is not None else None,
            "horizons": horizons}
