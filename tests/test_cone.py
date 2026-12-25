"""The cone between the two logged horizons and the past monthly brackets."""

import json
import math

import numpy as np
import pandas as pd
import pytest

from core.forecast.bands import make_forecast
from core.forecast.cone import BRACKET_HORIZON, CONE_SESSIONS, MAX_BRACKETS, cone, past_brackets
from core.forecast.log import LOG_COLUMNS


def test_cone_constants():
    assert (CONE_SESSIONS, BRACKET_HORIZON, MAX_BRACKETS) == (21, 21, 12)


def test_cone_hand_values():
    c = cone(0.02, 0.04)
    assert [e["k"] for e in c] == list(range(1, 22))
    # k=1: V = 0.0004/5 = 0.00008, sqrt 0.0089443
    assert c[0] == {"k": 1, "lo68": -0.007751, "hi68": 0.007812, "lo95": -0.017378, "hi95": 0.017685}
    # k=5: sqrt(V5) = 0.02, the logged 5-session band
    assert c[4] == {"k": 5, "lo68": -0.017249, "hi68": 0.017552, "lo95": -0.038442, "hi95": 0.039978}
    # k=13: V = 0.0004 + 0.0012 * 8/16 = 0.001, sqrt 0.0316228
    assert c[12] == {"k": 13, "lo68": -0.027137, "hi68": 0.027894, "lo95": -0.060099, "hi95": 0.063942}
    # k=21: sqrt(V21) = 0.04, the logged 21-session band
    assert c[20] == {"k": 21, "lo68": -0.034201, "hi68": 0.035413, "lo95": -0.075405, "hi95": 0.081555}


def test_cone_never_narrows():
    c = cone(0.04, 0.02)                          # V21 clamped up to V5 = 0.0016
    assert c[4] == dict(c[20], k=5) == dict(c[12], k=5)
    assert all(c[i]["hi95"] <= c[i + 1]["hi95"] for i in range(20))


def test_cone_n_shortens_the_list():
    assert [e["k"] for e in cone(0.02, 0.04, n=7)] == list(range(1, 8))
    assert cone(0.02, 0.04, n=7)[6] == cone(0.02, 0.04)[6]


def test_cone_plain_floats_and_json_safe():
    c = cone(0.02, 0.04)
    for e in c:
        assert all(type(v) is float for key, v in e.items() if key != "k")
        assert type(e["k"]) is int
    json.dumps(c, allow_nan=False)
    assert math.copysign(1.0, cone(0.0, 0.0)[0]["hi68"]) == 1.0      # no negative zero
    assert cone(0.0, 0.0)[0]["lo68"] == 0.0


def test_cone_matches_make_forecast():
    rng = np.random.default_rng(7)
    closes = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 400))),
                       index=pd.bdate_range("2024-01-02", periods=400))
    fc = make_forecast(closes)
    assert fc[21]["sigma"] >= fc[5]["sigma"]      # so the clamp does not act and the ends match
    c = cone(fc[5]["sigma"], fc[21]["sigma"])
    for k, h in ((5, 5), (21, 21)):
        for key in ("lo68", "hi68", "lo95", "hi95"):
            assert abs(c[k - 1][key] - fc[h][key]) <= 1e-6


@pytest.mark.parametrize("s5,s21", [(None, 0.02), (0.02, None), (float("nan"), 0.02), (-0.01, 0.02),
                                    (0.02, float("nan")), (float("inf"), 0.02), (0.02, float("inf")),
                                    (0.02, -0.01)])
def test_cone_none_without_sigmas(s5, s21):
    assert cone(s5, s21) == []


# --- past brackets ------------------------------------------------------------------------------

S = [d.date() for d in pd.bdate_range("2026-01-05", periods=70)]
# S[0] 2026-01-05, S[21] 2026-02-03, S[42] 2026-03-04, S[62] 2026-04-01, S[63] 2026-04-02


def _row(ticker, h, d, lo95=-0.1):
    return {"date": d.isoformat(), "ticker": ticker, "horizon": h, "sigma": 0.03,
            "lo68": -0.05, "hi68": 0.05, "lo95": lo95, "hi95": 0.1,
            "base_sigma": 0.03, "base_lo68": -0.05, "base_hi68": 0.05, "base_lo95": -0.1,
            "base_hi95": 0.1, "fallback": 0, "model_version": "har-1"}


def _frame(rows):
    df = pd.DataFrame(rows, columns=LOG_COLUMNS)
    return df.astype({"horizon": int, "fallback": int})


LOG = _frame([
    _row("AAA", 21, S[0]), _row("AAA", 21, S[1]), _row("AAA", 21, S[21]), _row("AAA", 21, S[42]),
    _row("AAA", 5, S[0]), _row("BBB", 21, S[0]),
])


def test_brackets_grid_horizon_and_ticker():
    got = past_brackets(LOG, "AAA", S[0], S[:64], S[63])
    assert [(b["date"], b["outcome_date"]) for b in got] == [
        ("2026-01-05", "2026-02-03"), ("2026-02-03", "2026-03-04"), ("2026-03-04", "2026-04-02")]
    assert got[0]["lo95"] == -0.1 and set(got[0]) == {"date", "outcome_date", "lo68", "hi68", "lo95", "hi95"}


def test_brackets_other_ticker_and_horizon_are_left_out():
    got = past_brackets(LOG, "BBB", S[0], S[:64], S[63])
    assert [b["date"] for b in got] == ["2026-01-05"]
    # AAA's h5 row at S[0] shares a date with its h21 row; only one entry per date comes out
    got = past_brackets(LOG, "AAA", S[0], S[:64], S[63])
    assert len({b["date"] for b in got}) == len(got)


def test_brackets_wait_for_the_outcome_session():
    got = past_brackets(LOG, "AAA", S[0], S[:63], S[62])     # S[63] has not closed yet
    assert [b["date"] for b in got] == ["2026-01-05", "2026-02-03"]


def test_brackets_as_of_cuts_the_outcome():
    # sessions run on, but as_of is S[41]: the outcome S[42] of the S[21] row is after it
    got = past_brackets(LOG, "AAA", S[0], S, S[41])
    assert [b["date"] for b in got] == ["2026-01-05"]
    got = past_brackets(LOG, "AAA", S[0], S, S[42])          # outcome on as_of itself is kept
    assert [b["date"] for b in got] == ["2026-01-05", "2026-02-03"]


def test_brackets_first_in_log_order_wins():
    log = _frame([_row("AAA", 21, S[0], lo95=-0.2), _row("AAA", 21, S[0], lo95=-0.3)])
    got = past_brackets(log, "AAA", S[0], S, S[30])
    assert len(got) == 1 and got[0]["lo95"] == -0.2


def test_brackets_sorted_by_date_whatever_the_log_order():
    log = _frame([_row("AAA", 21, S[21]), _row("AAA", 21, S[0])])
    got = past_brackets(log, "AAA", S[0], S, S[60])
    assert [b["date"] for b in got] == ["2026-01-05", "2026-02-03"]


def test_brackets_grid_origin_follows_first_date():
    # origin S[1]: S[0] is before it, S[1] and S[22] are on the grid, S[21] is off
    log = _frame([_row("AAA", 21, S[0]), _row("AAA", 21, S[1]), _row("AAA", 21, S[21]),
                  _row("AAA", 21, S[22])])
    got = past_brackets(log, "AAA", S[1], S, S[60])
    assert [b["date"] for b in got] == [S[1].isoformat(), S[22].isoformat()]


def test_brackets_keep_the_last_twelve():
    sessions = [d.date() for d in pd.bdate_range("2024-01-02", periods=14 * 21 + 1)]
    log = _frame([_row("AAA", 21, sessions[21 * i]) for i in range(14)])
    # 14 grid rows; outcomes sessions[21..294] all closed by as_of = sessions[-1]
    got = past_brackets(log, "AAA", sessions[0], sessions, sessions[-1])
    assert len(got) == MAX_BRACKETS == 12
    assert got[0]["date"] == sessions[42].isoformat()          # the oldest two dropped
    assert got[-1]["date"] == sessions[21 * 13].isoformat()
    assert [b["date"] for b in past_brackets(log, "AAA", sessions[0], sessions, sessions[-1], limit=3)] == [
        sessions[21 * i].isoformat() for i in (11, 12, 13)]


def test_brackets_empty_log_or_no_first_date():
    empty = pd.DataFrame({c: [] for c in LOG_COLUMNS}).astype({"horizon": int})
    assert past_brackets(empty, "AAA", S[0], S, S[60]) == []
    assert past_brackets(LOG, "AAA", None, S, S[60]) == []


def test_brackets_round_and_are_json_safe():
    log = _frame([_row("AAA", 21, S[0], lo95=-0.12345678)])
    got = past_brackets(log, "AAA", S[0], S, S[60])
    assert got[0]["lo95"] == -0.123457 and type(got[0]["lo95"]) is float
    json.dumps(got, allow_nan=False)


def test_brackets_horizon_5_row_never_stands_in():
    # the h5 row comes first in log order and has other bounds: only the h21 row may be used
    log = _frame([_row("AAA", 5, S[0], lo95=-0.9), _row("AAA", 21, S[0], lo95=-0.1)])
    got = past_brackets(log, "AAA", S[0], S, S[60])
    assert len(got) == 1 and got[0]["lo95"] == -0.1
    assert past_brackets(_frame([_row("AAA", 5, S[0])]), "AAA", S[0], S, S[60]) == []
