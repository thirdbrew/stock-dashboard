"""Scorecard tests: small hand-made frames, expected values worked out in the comments."""

import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.forecast.grader import GRADE_COLUMNS
from core.forecast.scorecard import (DM_BAR, LOOK_MONTHS_FIRST, MIN_DATES, RULE, VERDICT_BETTER,
                                     VERDICT_NOT_SHOWN, build_scorecard, dm_statistic,
                                     long_run_variance, look_dates, nw_lag, on_grid)

S = list(pd.bdate_range("2026-01-05", periods=400).date)  # consecutive weekday sessions
FIRST = S[0]  # 2026-01-05; the first look is six months later, 2026-07-05
LOOK2 = date(2027, 1, 5)  # first + 12 months
LATE = date(2027, 1, 1)  # after the first look, before the second


def frame(rows):
    """rows: (session_index, ticker, horizon, hit68, hit95, is95, base_is95).

    The outcome date of a forecast on session i with horizon h is session i + h."""
    recs = [{"date": S[i].isoformat(), "ticker": t, "horizon": h,
             "outcome_date": S[i + h].isoformat(),
             "realized": 0.0, "hit68": h68, "hit95": h95, "base_hit68": 0, "base_hit95": 0,
             "is95": float(m), "base_is95": float(b)}
            for i, t, h, h68, h95, m, b in rows]
    return pd.DataFrame(recs, columns=GRADE_COLUMNS)


def delta_frame(deltas, h=5):
    """One ticker per grid date, model score 0, baseline score = delta, so diff = delta."""
    step = h
    return frame([(k * step, "AAA", h, 1, 1, 0.0, d) for k, d in enumerate(deltas)])


def card(df, as_of=LATE, first=FIRST):
    return build_scorecard(df, first, as_of, S)


def h5(df, **kw):
    return card(df, **kw)["horizons"]["5"]


# ---- coverage ----------------------------------------------------------------------------

def test_coverage_interval():
    # Per-date hit68 means: date 0 -> (1+0)/2 = 0.5, date 5 -> 1.0, date 10 -> 3/4 = 0.75.
    # mean 0.75, sd 0.25, n 3, t(0.975, 2) = 4.302653, half-width 0.621034.
    # lo = 0.128966, hi = 1.371034 clipped to 1.0.
    df = frame([(0, "AAA", 5, 1, 1, 1, 1), (0, "BBB", 5, 0, 1, 1, 1),
                (5, "AAA", 5, 1, 1, 1, 1), (5, "BBB", 5, 1, 1, 1, 1),
                (10, "AAA", 5, 1, 1, 1, 1), (10, "BBB", 5, 1, 1, 1, 1),
                (10, "CCC", 5, 1, 1, 1, 1), (10, "DDD", 5, 0, 1, 1, 1)])
    c = h5(df)["coverage68"]
    assert c["mean"] == pytest.approx(0.75)
    assert c["lo"] == pytest.approx(0.128966, abs=1e-6)
    assert c["hi"] == 1.0
    assert h5(df)["n_dates"] == 3


def test_coverage_lower_bound_clipped_to_zero():
    # Per-date means 0, 0, 0.5: mean 1/6, sd 0.288675, hw = 4.302653*0.288675/1.732051 = 0.7171
    # so lo would be -0.55 and is clipped to 0.0.
    df = frame([(0, "AAA", 5, 0, 0, 1, 1), (5, "AAA", 5, 0, 0, 1, 1),
                (10, "AAA", 5, 1, 1, 1, 1), (10, "BBB", 5, 0, 0, 1, 1)])
    c = h5(df)["coverage68"]
    assert c["lo"] == 0.0
    assert 0.0 <= c["mean"] <= c["hi"] <= 1.0


def test_coverage_bounds_stay_in_unit_interval():
    df = frame([(0, "AAA", 5, 0, 1, 1, 1), (5, "AAA", 5, 1, 0, 1, 1), (10, "AAA", 5, 1, 1, 1, 1)])
    for key in ("coverage68", "coverage95"):
        c = h5(df)[key]
        assert 0.0 <= c["lo"] <= c["mean"] <= c["hi"] <= 1.0


def test_zero_spread_coverage_collapses_to_the_mean():
    df = frame([(0, "AAA", 5, 1, 1, 1, 1), (5, "AAA", 5, 1, 1, 1, 1)])
    c = h5(df)["coverage68"]
    assert c["mean"] == c["lo"] == c["hi"] == 1.0


def test_dates_are_the_unit_not_rows():
    # Date 0 has 1 ticker (hit), date 5 has 9 tickers of which 3 hit.
    # Per-date means 1.0 and 1/3 -> mean 2/3 = 0.666667; the pooled mean over 10 rows would be 0.4.
    rows = [(0, "AAA", 5, 1, 1, 1, 1)]
    rows += [(5, "T%d" % k, 5, 1 if k < 3 else 0, 1, 1, 1) for k in range(9)]
    c = h5(frame(rows))["coverage68"]
    assert c["mean"] == pytest.approx(2 / 3)
    assert abs(c["mean"] - 0.4) > 0.2


# ---- grid --------------------------------------------------------------------------------

def test_on_grid_multiples_of_h():
    got = on_grid([S[0], S[5], S[10], S[4], S[6]], FIRST, 5, S)
    assert got == {S[0], S[5], S[10]}


def test_on_grid_origin_is_first_session_after_a_non_session_first():
    sat = date(2026, 1, 10)  # Saturday; S[4] is Fri Jan 9, S[5] is Mon Jan 12
    assert S[5] == date(2026, 1, 12) and S[4] == date(2026, 1, 9)
    got = on_grid([S[4], S[5], S[9], S[10], S[0]], sat, 5, S)
    assert got == {S[5], S[10]}  # S[0] lies before the origin, S[4] and S[9] are off the grid


def test_on_grid_rejects_non_session_dates():
    assert on_grid([date(2026, 1, 10)], FIRST, 5, S) == set()  # a Saturday


def test_off_grid_row_ignored():
    # The extra rows sit 2 sessions after first (index 2), off the 5-grid, and would change
    # coverage and the scores if counted.
    base = frame([(0, "AAA", 5, 1, 1, 1, 2), (5, "AAA", 5, 0, 0, 1, 3)])
    extra = frame([(0, "AAA", 5, 1, 1, 1, 2), (5, "AAA", 5, 0, 0, 1, 3),
                   (2, "AAA", 5, 0, 0, 9, 0), (2, "BBB", 5, 0, 0, 9, 0)])
    assert card(base) == card(extra)


def test_each_horizon_uses_its_own_grid():
    # Index 5 is on the 5-grid but not the 21-grid. Index 21 is on the 21-grid, not the 5-grid.
    df = frame([(0, "AAA", 21, 1, 1, 0, 2), (5, "AAA", 21, 0, 0, 0, 2),
                (0, "AAA", 5, 1, 1, 0, 2), (21, "AAA", 5, 0, 0, 0, 2)])
    hs = card(df)["horizons"]
    assert hs["21"]["n_dates"] == 1  # only index 0
    assert hs["21"]["coverage68"]["mean"] == 1.0
    assert hs["5"]["n_dates"] == 1  # only index 0
    assert hs["5"]["coverage68"]["mean"] == 1.0


def test_horizon_21_counts_its_own_grid_dates():
    df = frame([(0, "AAA", 21, 1, 1, 0, 1), (21, "AAA", 21, 0, 0, 0, 1),
                (42, "AAA", 21, 1, 1, 0, 1)])
    h = card(df)["horizons"]["21"]
    assert h["n_dates"] == 3
    assert h["coverage68"]["mean"] == pytest.approx(2 / 3)


# ---- the statistic: hand values and an independent check ---------------------------------

def test_long_run_variance_hand_value():
    # d = 1, -1, 1, -1: dbar 0, gamma_0 = 4/4 = 1, gamma_1 = ((-1) + (-1) + (-1))/4 = -3/4.
    # With lag 1 the weight of gamma_1 is 1 - 1/2, so lrv = 1 + 2 * (1/2) * (-3/4) = 0.25.
    assert long_run_variance(np.array([1.0, -1.0, 1.0, -1.0]), 1) == pytest.approx(0.25, abs=1e-15)


def test_long_run_variance_at_lag_zero_is_the_population_variance():
    # d = 1, 2, 4, 8: mean 3.75, squared deviations 7.5625 + 3.0625 + 0.0625 + 18.0625 = 28.75,
    # divided by n = 4 (not n - 1) gives 7.1875.
    d = np.array([1.0, 2.0, 4.0, 8.0])
    assert long_run_variance(d, 0) == pytest.approx(7.1875, abs=1e-12)
    assert long_run_variance(d, 0) == pytest.approx(float(np.var(d, ddof=0)), abs=1e-12)


@pytest.mark.parametrize("n, want", [(20, 2), (25, 2), (50, 3), (100, 4), (400, 5)])
def test_nw_lag_hand_values(n, want):
    # floor(4 * (n/100)^(2/9)): 2.80, 2.94, 3.43, 4.00, 5.44
    assert nw_lag(n) == want and type(nw_lag(n)) is int


def ref_lrv(d, lag):
    """The rule's formula as a plain double loop, written apart from the code under test."""
    n = len(d)
    m = sum(d) / n

    def gamma(j):
        return sum((d[t] - m) * (d[t - j] - m) for t in range(j, n)) / n

    return gamma(0) + 2 * sum((1 - j / (lag + 1)) * gamma(j) for j in range(1, lag + 1))


def ref_dm(d):
    n = len(d)
    k = int(math.floor(4 * (n / 100) ** (2 / 9)))
    return (sum(d) / n) / math.sqrt(ref_lrv(d, k) / n), k


def test_long_run_variance_matches_a_plain_double_loop():
    d = list(np.random.default_rng(11).normal(0.3, 1.0, 60))
    for lag in range(0, 6):
        assert long_run_variance(np.array(d), lag) == pytest.approx(ref_lrv(d, lag), abs=1e-12)


def test_dm_statistic_matches_the_plain_loop_and_reports_its_lag():
    d = list(np.random.default_rng(5).normal(0.2, 1.0, 40))
    dm, lag = dm_statistic(np.array(d))
    want, want_lag = ref_dm(d)
    assert dm == pytest.approx(want, abs=1e-12) and lag == want_lag == 3
    assert type(dm) is float and type(lag) is int


def test_alternating_series_has_a_known_long_run_variance():
    # n = 20 values of +1, -1, ...: dbar 0, gamma_0 = 1, gamma_1 = -19/20, gamma_2 = 18/20, lag 2:
    # lrv = 1 + 2 * ((2/3) * (-0.95) + (1/3) * 0.90) = 1 - 2/3 = 1/3.
    alt = np.array([1.0, -1.0] * 10)
    assert long_run_variance(alt, nw_lag(20)) == pytest.approx(1 / 3, abs=1e-12)
    # adding a constant moves dbar but not the variance, so DM = c / sqrt((1/3) / 20) = c * sqrt(60)
    dm, lag = dm_statistic(alt + 0.25)
    assert lag == 2 and dm == pytest.approx(0.25 * math.sqrt(60), abs=1e-12)


def test_dm_statistic_has_no_value_without_a_spread_or_a_pair():
    assert dm_statistic(np.array([])) == (None, None)
    assert dm_statistic(np.array([3.0])) == (None, None)
    assert dm_statistic(np.array([1.0, 1.0, 1.0, 1.0])) == (None, 1)  # lrv 0: no statistic
    assert dm_statistic(np.array([1.0, 1.0 + 1e-12, 1.0, 1.0 + 1e-12])) == (None, 1)  # lrv ~ 1e-25


def test_serial_correlation_shrinks_dm_below_the_plain_t():
    # d = 0.2 + e, e = +0.5 for 5 dates then -0.5 for 5 dates, four times over: n = 40.
    # Consecutive differences share a sign, so the plain t understates the standard error.
    d = np.array(([0.7] * 5 + [-0.3] * 5) * 4)
    plain_t = float(d.mean() / (d.std(ddof=1) / math.sqrt(len(d))))
    dm, lag = dm_statistic(d)
    assert lag == 3
    assert plain_t == pytest.approx(0.2 / (np.std(d, ddof=1) / math.sqrt(40)))
    assert 0 < dm < plain_t
    assert dm == pytest.approx(ref_dm(list(d))[0], abs=1e-12)


# ---- look dates --------------------------------------------------------------------------

def test_look_dates_hand_values():
    first = date(2027, 1, 4)
    assert look_dates(first, date(2027, 7, 3)) == (None, date(2027, 7, 4))
    assert look_dates(first, date(2027, 7, 4)) == (date(2027, 7, 4), date(2028, 1, 4))
    assert look_dates(first, date(2029, 1, 4)) == (date(2029, 1, 4), date(2030, 1, 4))
    assert look_dates(first, date(2030, 6, 1)) == (date(2030, 1, 4), date(2031, 1, 4))


def test_look_dates_sequence_is_6_12_24_then_every_12_months():
    first = date(2027, 1, 4)
    assert LOOK_MONTHS_FIRST == (6, 12, 24)
    got = []
    probe = first
    for _ in range(7):  # walk through the looks one by one by asking for the next look date
        probe = look_dates(first, probe)[1]
        got.append(probe)
    assert got == [date(2027, 7, 4), date(2028, 1, 4), date(2029, 1, 4), date(2030, 1, 4),
                   date(2031, 1, 4), date(2032, 1, 4), date(2033, 1, 4)]


def test_look_dates_between_looks_and_month_end():
    first = date(2027, 1, 4)
    assert look_dates(first, date(2028, 1, 3)) == (date(2027, 7, 4), date(2028, 1, 4))
    assert look_dates(first, date(2028, 12, 31)) == (date(2028, 1, 4), date(2029, 1, 4))
    # pd.DateOffset clamps to the end of a short month: 31 August + 6 months is 28 February
    assert look_dates(date(2026, 8, 31), date(2027, 2, 28)) == (date(2027, 2, 28), date(2027, 8, 31))
    out = look_dates(first, date(2027, 7, 4))
    assert type(out[0]) is date and type(out[1]) is date


# ---- verdict -----------------------------------------------------------------------------
# The tests on S use a calendar of every weekday (261 sessions a year), where the 5-session horizon
# holds 52 dates at the 12-month look, 2027-01-05 (outcome sessions up to index 261). The public
# claims about how many dates each horizon has at each look are tested on a calendar of 252
# sessions a year further down. AFTER2 is a date after that look and before the next one.

LOOK3 = date(2028, 1, 5)  # first + 24 months
AFTER2 = date(2027, 3, 1)


def noisy(n, mean, seed=3, sd=0.05):
    return list(np.random.default_rng(seed).normal(mean, sd, n))


def test_rule_constants():
    assert (RULE, DM_BAR, MIN_DATES) == ("dm-1", 2.0, 45)
    assert card(delta_frame([1, 2, 3]))["rule"] == "dm-1"


def test_better_at_a_passed_look_with_the_hand_checked_statistic():
    d = noisy(57, 0.5)  # 57 scored dates; the first 52 have an outcome date on or before the look
    h = h5(delta_frame(d), as_of=AFTER2)
    want, lag = ref_dm(d[:52])
    assert want > 2.0  # a constant plus small noise is far above the bar
    assert h["look"] == {"date": "2027-01-05", "n_dates": 52, "dm": pytest.approx(want, abs=1e-9),
                         "lag": lag, "next": "2028-01-05"}
    assert h["verdict"] == VERDICT_BETTER
    assert h["n_dates"] == 57  # the live count includes the five dates that mature later


def test_one_day_before_the_first_look_nothing_is_decided():
    df = delta_frame(noisy(57, 0.5))
    h = h5(df, as_of=date(2026, 7, 4))
    assert h["verdict"] == VERDICT_NOT_SHOWN
    assert h["look"] == {"date": None, "n_dates": 0, "dm": None, "lag": None, "next": "2026-07-05"}
    assert h["n_dates"] == 57  # the live descriptive figures are still there


def year_calendar(per_year, years=5):
    """Sessions with exactly `per_year` of them between yearly anniversaries of 2026-01-05: in
    each year the weekdays are thinned evenly (the first and last weekday are kept)."""
    start = pd.Timestamp("2026-01-05")
    out = []
    for y in range(years):
        lo = start + pd.DateOffset(years=y)
        hi = start + pd.DateOffset(years=y + 1) - pd.Timedelta(days=1)
        days = list(pd.bdate_range(lo, hi))
        pick = np.round(np.linspace(0, len(days) - 1, per_year)).astype(int)
        assert len(set(pick)) == per_year
        out += [days[i].date() for i in pick]
    return out


def horizon_frame(sessions, h, diffs):
    """One ticker per grid date, model score 0, baseline score = diff; outcome h sessions later."""
    rows = [{"date": sessions[k * h].isoformat(), "ticker": "AAA", "horizon": h,
             "outcome_date": sessions[k * h + h].isoformat(), "realized": 0.0, "hit68": 1,
             "hit95": 1, "base_hit68": 0, "base_hit95": 0, "is95": 0.0, "base_is95": float(x)}
            for k, x in enumerate(diffs)]
    return pd.DataFrame(rows, columns=GRADE_COLUMNS)


def at_look(df, sessions, h, look):
    return build_scorecard(df, sessions[0], look, sessions)["horizons"][str(h)]


def test_the_5_session_horizon_with_252_sessions_a_year():
    cal = year_calendar(252)
    assert sum(1 for s in cal if date(2026, 1, 5) <= s < date(2027, 1, 5)) == 252
    df = horizon_frame(cal, 5, noisy(55, 0.5))
    six = at_look(df, cal, 5, date(2026, 7, 5))   # the first look: well below the floor
    assert six["look"]["date"] == "2026-07-05" and 20 <= six["look"]["n_dates"] < MIN_DATES
    assert six["look"]["dm"] > 2.0 and six["verdict"] == VERDICT_NOT_SHOWN
    twelve = at_look(df, cal, 5, date(2027, 1, 5))
    assert twelve["look"]["date"] == "2027-01-05" and twelve["look"]["n_dates"] == 50
    assert twelve["look"]["dm"] > 2.0 and twelve["verdict"] == VERDICT_BETTER
    # one day before the 12-month look the first look still stands
    assert at_look(df, cal, 5, date(2027, 1, 4))["look"] == six["look"]


def test_the_5_session_horizon_in_a_short_year_has_49_dates_and_still_clears_the_floor():
    cal = year_calendar(249)
    twelve = at_look(horizon_frame(cal, 5, noisy(55, 0.5)), cal, 5, date(2027, 1, 5))
    assert twelve["look"]["n_dates"] == 49 and MIN_DATES < 49
    assert twelve["verdict"] == VERDICT_BETTER


def test_the_21_session_horizon_with_252_sessions_a_year():
    cal = year_calendar(252)
    df = horizon_frame(cal, 21, noisy(50, 1.0))
    at12 = at_look(df, cal, 21, date(2027, 1, 5))
    at36 = at_look(df, cal, 21, date(2029, 1, 5))
    at48 = at_look(df, cal, 21, date(2030, 1, 5))
    assert at12["look"]["n_dates"] == 12 and at12["verdict"] == VERDICT_NOT_SHOWN
    # 36 scored dates at the 36-month look: below the floor even with a statistic far above 2
    assert at36["look"]["date"] == "2029-01-05" and at36["look"]["n_dates"] == 36
    assert at36["look"]["dm"] > 2.0 and at36["verdict"] == VERDICT_NOT_SHOWN
    # at the 48-month look the count is whatever the calendar gives (47 here; 48 when the
    # look falls on a session), and it clears the floor
    assert at48["look"]["date"] == "2030-01-05" and at48["look"]["n_dates"] == 47
    assert at48["look"]["dm"] > 2.0 and at48["verdict"] == VERDICT_BETTER


def test_the_floor_of_forty_five_dates():
    # Differences 5 +/- 1 alternating: a huge DM, so only the floor decides.
    d44 = [5.0 + (1.0 if k % 2 == 0 else -1.0) for k in range(44)]
    h = h5(delta_frame(d44), as_of=AFTER2)
    assert h["look"]["n_dates"] == 44 and h["look"]["dm"] > 10
    assert h["look"]["dm"] == pytest.approx(ref_dm(d44)[0], abs=1e-9)
    assert h["verdict"] == VERDICT_NOT_SHOWN
    d45 = d44 + [4.0]
    h = h5(delta_frame(d45), as_of=AFTER2)
    assert h["look"]["n_dates"] == 45 and h["look"]["dm"] > 10
    assert h["look"]["dm"] == pytest.approx(ref_dm(d45)[0], abs=1e-9)
    assert h["verdict"] == VERDICT_BETTER


def alt60(level):
    """60 dates of level +1, level -1, ...: dbar = level. With lag 3 the weighted autocovariances
    give lrv = 1 + 2 * (0.75 * (-59/60) + 0.5 * (58/60) + 0.25 * (-57/60)) = 1/60, so
    DM = level / sqrt((1/60) / 60) = 60 * level."""
    return [level + (1.0 if k % 2 == 0 else -1.0) for k in range(60)]


def test_the_bar_is_two_computed_on_either_side():
    below = h5(delta_frame(alt60(0.0331)), as_of=LOOK3)["look"]   # 60 * 0.0331 = 1.986
    above = h5(delta_frame(alt60(0.0334)), as_of=LOOK3)["look"]   # 60 * 0.0334 = 2.004
    assert below["dm"] == pytest.approx(60 * 0.0331, abs=1e-9) and 1.98 < below["dm"] < 2.0
    assert above["dm"] == pytest.approx(60 * 0.0334, abs=1e-9) and 2.0 < above["dm"] < 2.01
    assert below["n_dates"] == above["n_dates"] == 60 and below["lag"] == above["lag"] == 3
    assert h5(delta_frame(alt60(0.0331)), as_of=LOOK3)["verdict"] == VERDICT_NOT_SHOWN
    assert h5(delta_frame(alt60(0.0334)), as_of=LOOK3)["verdict"] == VERDICT_BETTER


def test_a_strongly_negative_statistic_is_not_shown():
    h = h5(delta_frame(noisy(57, -0.5)), as_of=AFTER2)
    assert h["look"]["n_dates"] == 52 and h["look"]["dm"] < -10
    assert h["verdict"] == VERDICT_NOT_SHOWN
    assert h["diff_mean"] < 0


def test_zero_variance_differences_prove_nothing():
    h = h5(delta_frame([1.0] * 52), as_of=AFTER2)
    assert h["look"]["n_dates"] == 52 and h["look"]["dm"] is None and h["look"]["lag"] == 3
    assert h["verdict"] == VERDICT_NOT_SHOWN
    assert h["diff_mean"] == pytest.approx(1.0)


def test_no_peeking_dates_that_mature_after_the_look_change_only_the_live_figures():
    d = noisy(52, 0.5)
    early = h5(delta_frame(d), as_of=AFTER2)
    # five more dates, each with an outcome date after the look, with huge negative differences
    later = h5(delta_frame(d + [-50.0] * 5), as_of=AFTER2)
    assert later["n_dates"] == 57 and early["n_dates"] == 52
    assert later["diff_mean"] < early["diff_mean"] and later["is_base_mean"] != early["is_base_mean"]
    assert later["look"] == early["look"]
    assert later["verdict"] == early["verdict"] == VERDICT_BETTER
    assert later["look"]["n_dates"] == 52 and later["look"]["dm"] == early["look"]["dm"]


def test_the_verdict_does_not_move_between_looks_then_moves_at_the_next():
    df = delta_frame(noisy(57, 0.5))
    second = h5(df, as_of=LOOK2)
    assert h5(df, as_of=date(2027, 6, 30))["look"] == second["look"]
    assert h5(df, as_of=date(2028, 1, 4))["look"] == second["look"]
    third = h5(df, as_of=LOOK3)
    assert third["look"]["date"] == "2028-01-05" and third["look"]["n_dates"] == 57
    assert third["look"]["dm"] != second["look"]["dm"]
    assert third["look"]["next"] == "2029-01-05"


def test_a_late_matured_row_with_an_outcome_before_the_look_is_in_that_look():
    d = noisy(52, 0.5)
    without = h5(delta_frame(d[:51]), as_of=AFTER2)["look"]   # the 52nd grade has not been written yet
    with_it = h5(delta_frame(d), as_of=AFTER2)["look"]        # it arrives later; its outcome is S[255]
    assert without["n_dates"] == 51 and with_it["n_dates"] == 52
    assert with_it["date"] == without["date"] == "2027-01-05"
    assert with_it["dm"] == pytest.approx(ref_dm(d)[0], abs=1e-9)


def test_a_late_grade_for_a_date_already_in_the_look_changes_that_look_but_later_dates_do_not():
    d = noisy(57, 0.5)
    first = delta_frame(d)                                   # one ticker per date
    late = frame([(100, "BBB", 5, 1, 1, 0.0, 2.0)])          # BBB's grade for date index 100 arrives
    second = pd.concat([first, late], ignore_index=True)
    after = frame([(i, "AAA", 5, 1, 1, 0.0, x) for i, x in zip((285, 290, 295), noisy(3, 0.5, seed=9))])
    third = pd.concat([second, after], ignore_index=True)           # outcomes after the look
    a, b, c = (h5(x, as_of=AFTER2) for x in (first, second, third))
    assert a["look"]["n_dates"] == b["look"]["n_dates"] == 52   # same dates in the look
    assert a["look"]["dm"] != b["look"]["dm"]                   # but the date's mean changed
    assert a["diff_mean"] != b["diff_mean"]
    assert b["n_dates"] == 57 and c["n_dates"] == 60            # dates maturing after the look
    assert c["look"] == b["look"] and c["verdict"] == b["verdict"]  # change nothing in the look
    # date 20 now averages two tickers: (d[20] + 2.0) / 2 instead of d[20]
    sample = [(x + 2.0) / 2 if k == 20 else x for k, x in enumerate(d[:52])]
    assert b["look"]["dm"] == pytest.approx(ref_dm(sample)[0], abs=1e-9)


def test_outcome_date_decides_membership_to_the_day():
    df = delta_frame(noisy(52, 0.5))
    last = df["date"] == S[255].isoformat()                   # outcome S[260], look at S[261]
    on = df.assign(outcome_date=df["outcome_date"].mask(last, LOOK2.isoformat()))
    after = df.assign(outcome_date=df["outcome_date"].mask(last, "2027-01-06"))
    assert h5(on, as_of=AFTER2)["look"]["n_dates"] == 52      # an outcome on the look date counts
    assert h5(after, as_of=AFTER2)["look"]["n_dates"] == 51   # the day after does not


def test_a_date_counts_at_a_look_only_when_all_its_rows_have_matured():
    # Rows of one date should share an outcome date; if they ever differ, the latest decides.
    rows = [(k * 5, t, 5, 1, 1, 0.0, d) for k, d in enumerate(noisy(52, 0.5)) for t in ("AAA", "BBB")]
    df = frame(rows)
    split = (df["date"] == S[250].isoformat()) & (df["ticker"] == "BBB")
    df = df.assign(outcome_date=df["outcome_date"].mask(split, "2027-01-06"))  # a day after
    assert h5(df, as_of=AFTER2)["look"]["n_dates"] == 51 and h5(df, as_of=AFTER2)["n_dates"] == 52


def test_each_horizon_gets_its_own_look():
    df = pd.concat([delta_frame(noisy(57, 0.5)), delta_frame([1.0, 2.0, 4.0], h=21)],
                   ignore_index=True)
    hs = card(df, as_of=AFTER2)["horizons"]
    assert hs["5"]["verdict"] == VERDICT_BETTER and hs["5"]["look"]["n_dates"] == 52
    assert hs["21"]["verdict"] == VERDICT_NOT_SHOWN and hs["21"]["look"]["n_dates"] == 3


def test_no_live_t_in_the_output_and_exact_key_sets():
    sc = card(delta_frame(noisy(57, 0.5)))
    assert set(sc) == {"rule", "as_of", "first_forecast_date", "horizons"}
    for h in sc["horizons"].values():
        assert set(h) == {"n_dates", "coverage68", "coverage95", "is_model_mean", "is_base_mean",
                          "diff_mean", "verdict", "look", "calibration"}
        assert set(h["look"]) == {"date", "n_dates", "dm", "lag", "next"}


def test_scores_are_means_of_per_date_means():
    # Date 0: model scores 1 and 3 (mean 2), baseline 2 and 4 (mean 3).
    # Date 5: one ticker, model 4, baseline 7.  is_model_mean = (2+4)/2 = 3, is_base_mean = 5,
    # diff_mean = ((3-2) + (7-4))/2 = 2.
    df = frame([(0, "AAA", 5, 1, 1, 1, 2), (0, "BBB", 5, 1, 1, 3, 4), (5, "AAA", 5, 1, 1, 4, 7)])
    h = h5(df)
    assert h["is_model_mean"] == pytest.approx(3.0)
    assert h["is_base_mean"] == pytest.approx(5.0)
    assert h["diff_mean"] == pytest.approx(2.0)


def test_calibration_block():
    df = frame([(0, "AAA", 5, 1, 0, 1, 1), (5, "AAA", 5, 0, 1, 1, 1), (10, "AAA", 5, 1, 1, 1, 1)])
    h = h5(df)
    assert [c["nominal"] for c in h["calibration"]] == [0.68, 0.95]
    for c, key in zip(h["calibration"], ("coverage68", "coverage95")):
        assert c["observed"] == h[key]["mean"]
        assert c["lo"] == h[key]["lo"] and c["hi"] == h[key]["hi"]


# ---- degenerate input --------------------------------------------------------------------

NO_LOOK = {"date": None, "n_dates": 0, "dm": None, "lag": None, "next": None}


def assert_empty_horizon(h, look=NO_LOOK):
    assert h["n_dates"] == 0
    assert h["look"] == look and "t" not in h
    for key in ("coverage68", "coverage95"):
        assert h[key] == {"mean": None, "lo": None, "hi": None}
    assert h["is_model_mean"] is None and h["is_base_mean"] is None
    assert h["diff_mean"] is None
    assert h["verdict"] == VERDICT_NOT_SHOWN
    for c in h["calibration"]:
        assert c["observed"] is None and c["lo"] is None and c["hi"] is None


def test_empty():
    sc = build_scorecard(pd.DataFrame(columns=GRADE_COLUMNS), FIRST, LATE, S)
    assert set(sc["horizons"]) == {"5", "21"}
    assert sc["first_forecast_date"] == FIRST.isoformat() and sc["rule"] == "dm-1"
    # the first look has passed (no dates matured yet) and the second is the next one
    passed = {"date": "2026-07-05", "n_dates": 0, "dm": None, "lag": None, "next": "2027-01-05"}
    for h in sc["horizons"].values():
        assert_empty_horizon(h, passed)


def test_first_date_none():
    df = delta_frame([1, 2, 3])
    sc = build_scorecard(df, None, LATE, S)
    assert sc["first_forecast_date"] is None
    assert sc["as_of"] == LATE.isoformat() and sc["rule"] == "dm-1"
    for h in sc["horizons"].values():
        assert_empty_horizon(h)  # no first forecast date: no look and no next look


def test_horizon_without_rows_is_empty_while_the_other_is_not():
    sc = card(delta_frame([1, 2, 3]))
    assert_empty_horizon(sc["horizons"]["21"], {"date": "2026-07-05", "n_dates": 0, "dm": None,
                                                "lag": None, "next": "2027-01-05"})
    assert sc["horizons"]["5"]["n_dates"] == 3


def test_single_date_gives_means_but_no_interval_or_dm():
    df = frame([(0, "AAA", 5, 1, 1, 1, 4), (0, "BBB", 5, 0, 1, 3, 4)])
    h = h5(df)
    assert h["n_dates"] == 1
    assert h["coverage68"] == {"mean": 0.5, "lo": None, "hi": None}
    assert h["coverage95"] == {"mean": 1.0, "lo": None, "hi": None}
    assert h["is_model_mean"] == pytest.approx(2.0)
    assert h["is_base_mean"] == pytest.approx(4.0)
    assert h["diff_mean"] == pytest.approx(2.0)
    assert h["look"] == {"date": "2026-07-05", "n_dates": 1, "dm": None, "lag": None,
                         "next": "2027-01-05"}
    assert h["verdict"] == VERDICT_NOT_SHOWN


# ---- JSON safety -------------------------------------------------------------------------

def leaves(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from leaves(v)
    elif isinstance(x, list):
        for v in x:
            yield from leaves(v)
    else:
        yield x


def test_json_safe_in_empty_single_and_normal_cases():
    empty = build_scorecard(pd.DataFrame(columns=GRADE_COLUMNS), None, LATE, S)
    single = card(frame([(0, "AAA", 5, 1, 1, 1, 2)]))
    normal = card(pd.concat([delta_frame(noisy(30, 0.5)), delta_frame([1, 2, 3, 4], h=21)],
                            ignore_index=True))
    before_look = card(delta_frame(noisy(30, 0.5)), as_of=date(2026, 7, 4))
    for sc in (empty, single, normal, before_look):
        text = json.dumps(sc, allow_nan=False)
        assert json.loads(text) == sc
        for leaf in leaves(sc):
            assert type(leaf) in (str, int, float, bool, type(None))
            if isinstance(leaf, float):
                assert math.isfinite(leaf)
    h = normal["horizons"]["5"]
    assert type(h["n_dates"]) is int
    assert type(h["look"]["dm"]) is float and type(h["look"]["lag"]) is int
    assert type(h["look"]["n_dates"]) is int and type(h["look"]["date"]) is str
    assert type(h["look"]["next"]) is str and type(h["verdict"]) is str
    assert type(normal["rule"]) is str
    assert type(h["coverage68"]["mean"]) is float
    assert type(h["calibration"][0]["observed"]) is float
    assert type(normal["as_of"]) is str
