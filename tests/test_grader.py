from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from core.forecast.grader import (GRADE_COLUMNS, grade_matured, grade_row, interval_score,
                                  outcome_date, read_grades)
from core.forecast.log import append_forecasts, forecast_rows, read_log

NY = ZoneInfo("America/New_York")
D = date(2026, 11, 25)
SESS = [d for d in pd.bdate_range("2026-11-20", "2026-12-10").date if d != date(2026, 11, 26)]


def closes_from(mapping):
    idx = pd.DatetimeIndex([pd.Timestamp(k) for k in mapping])
    return pd.Series(list(mapping.values()), index=idx, dtype=float)


def flat_closes(base=100.0, last=None):
    s = pd.Series(base, index=pd.DatetimeIndex(pd.bdate_range("2026-11-20", "2026-12-10")))
    if last is not None:
        s.loc["2026-12-03"] = last
    return s


def fc(lo95=-0.04, hi95=0.04, lo68=-0.02, hi68=0.02):
    rec = {"sigma": 0.02, "lo68": lo68, "hi68": hi68, "lo95": lo95, "hi95": hi95,
           "base_sigma": 0.03, "base_lo68": -0.03, "base_hi68": 0.03, "base_lo95": -0.06,
           "base_hi95": 0.06, "fallback": 0}
    return {5: rec}


def log_one(root, ticker="AAA", **kw):
    rows = forecast_rows(D, ticker, fc(**kw))
    append_forecasts(root, rows, D, datetime(2026, 11, 25, 22, tzinfo=NY))
    return rows[0]


def test_outcome_skips_holiday():
    assert outcome_date(date(2026, 11, 25), 5, SESS) == date(2026, 12, 3)


def test_outcome_needs_enough_sessions():
    s = [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)]
    assert outcome_date(date(2026, 11, 30), 3, s) == date(2026, 12, 3)
    assert outcome_date(date(2026, 11, 30), 4, s) is None
    assert outcome_date(date(2026, 12, 3), 1, s) is None
    assert outcome_date(date(2026, 12, 1), 1, s) == date(2026, 12, 2)  # d itself in the list


def test_interval_score():
    assert interval_score(-0.1, 0.1, 0.15) == pytest.approx(2.2)
    assert interval_score(-0.1, 0.1, -0.15) == pytest.approx(2.2)
    assert interval_score(-0.1, 0.1, 0.0) == pytest.approx(0.2)


def test_grade_row_values():
    row = forecast_rows(D, "AAA", fc())[0]
    g = grade_row(row, flat_closes(last=103.0), SESS)
    assert list(g) == GRADE_COLUMNS
    assert g["outcome_date"] == "2026-12-03" and g["horizon"] == 5
    assert g["realized"] == "0.030000"
    assert (g["hit68"], g["hit95"], g["base_hit68"], g["base_hit95"]) == (0, 1, 1, 1)
    assert g["is95"] == "%.6f" % (0.08) and g["base_is95"] == "%.6f" % 0.12


def test_not_matured_not_graded(tmp_path):
    log_one(tmp_path)
    early = [d for d in SESS if d < date(2026, 12, 3)]
    assert grade_matured(tmp_path, {"AAA": flat_closes()}, early) == 0
    assert read_grades(tmp_path).empty


def test_graded_once(tmp_path):
    log_one(tmp_path)
    cl = {"AAA": flat_closes(last=101.0)}
    assert grade_matured(tmp_path, cl, SESS) == 1
    assert grade_matured(tmp_path, cl, SESS) == 0
    assert len(read_grades(tmp_path)) == 1


@pytest.mark.parametrize("bad", [np.nan, np.inf, 0.0, -5.0])
def test_unusable_closes_wait(bad):
    row = forecast_rows(D, "AAA", fc())[0]
    assert grade_row(row, flat_closes(last=bad), SESS) is None
    s = flat_closes()
    s.loc["2026-11-25"] = bad
    assert grade_row(row, s, SESS) is None


def test_missing_outcome_close_waits(tmp_path):
    log_one(tmp_path)
    s = flat_closes(last=101.0).drop(pd.Timestamp("2026-12-03"))
    assert grade_matured(tmp_path, {"AAA": s}, SESS) == 0
    assert grade_matured(tmp_path, {"AAA": flat_closes(last=101.0)}, SESS) == 1


def test_no_series_or_base_close_waits_then_grades_once(tmp_path):
    log_one(tmp_path)
    assert grade_matured(tmp_path, {}, SESS) == 0
    assert grade_matured(tmp_path, {"BBB": flat_closes()}, SESS) == 0
    no_base = flat_closes(last=101.0).drop(pd.Timestamp(D))
    assert grade_matured(tmp_path, {"AAA": no_base}, SESS) == 0
    assert read_grades(tmp_path).empty
    full = {"AAA": flat_closes(last=101.0)}
    assert grade_matured(tmp_path, full, SESS) == 1
    assert grade_matured(tmp_path, full, SESS) == 0
    assert len(read_grades(tmp_path)) == 1


def test_grade_files_prefix_and_month(tmp_path):
    a = date(2026, 12, 31)
    sess = list(pd.bdate_range("2026-12-28", "2027-01-15").date)
    idx = pd.DatetimeIndex(pd.bdate_range("2026-12-28", "2027-01-15"))
    cl = {t: pd.Series(100.0, index=idx) for t in ("AAA", "BBB")}
    append_forecasts(tmp_path, forecast_rows(a, "AAA", fc()), a,
                     datetime(2026, 12, 31, 22, tzinfo=NY))
    assert grade_matured(tmp_path, cl, sess) == 1
    p = tmp_path / "forecasts" / "grades" / "2026-12.csv"
    assert p.exists() and not (tmp_path / "forecasts" / "grades" / "2027-01.csv").exists()
    assert read_grades(tmp_path)["outcome_date"].iloc[0] == "2027-01-07"  # next month's date
    old = p.read_bytes()
    append_forecasts(tmp_path, forecast_rows(a, "BBB", fc()), a,
                     datetime(2026, 12, 31, 23, tzinfo=NY))
    assert grade_matured(tmp_path, cl, sess) == 1
    new = p.read_bytes()
    assert new.startswith(old) and len(new) > len(old) and b"\r" not in new
    assert new.count(b"outcome_date") == 1


def test_grades_recomputable_from_files(tmp_path):
    # realized = 0.0200004 rounds to 0.020000, exactly onto hi68; the unrounded value is above it
    log_one(tmp_path)
    assert grade_matured(tmp_path, {"AAA": flat_closes(last=102.00004)}, SESS) == 1
    g = read_grades(tmp_path).iloc[0]
    lg = read_log(tmp_path).iloc[0]
    assert g["realized"] == pytest.approx(0.02) and g["hit68"] == 1
    y = g["realized"]
    assert g["hit68"] == int(lg["lo68"] <= y <= lg["hi68"])
    assert g["hit95"] == int(lg["lo95"] <= y <= lg["hi95"])
    assert g["base_hit68"] == int(lg["base_lo68"] <= y <= lg["base_hi68"])
    assert g["base_hit95"] == int(lg["base_lo95"] <= y <= lg["base_hi95"])
    assert g["is95"] == pytest.approx(float("%.6f" % interval_score(lg["lo95"], lg["hi95"], y)))
    assert g["base_is95"] == pytest.approx(
        float("%.6f" % interval_score(lg["base_lo95"], lg["base_hi95"], y)))


def test_negative_zero_realized_is_plain_zero():
    row = forecast_rows(D, "AAA", fc())[0]
    g = grade_row(row, flat_closes(last=99.9999999), SESS)
    assert g["realized"] == "0.000000"


def test_read_grades_empty_and_na_ticker(tmp_path):
    df = read_grades(tmp_path)
    assert list(df.columns) == GRADE_COLUMNS and df.empty
    log_one(tmp_path, ticker="NA")
    assert grade_matured(tmp_path, {"NA": flat_closes(last=101.0)}, SESS) == 1
    assert list(read_grades(tmp_path)["ticker"]) == ["NA"]
    assert grade_matured(tmp_path, {"NA": flat_closes(last=101.0)}, SESS) == 0


def test_a_cut_short_grades_line_never_blocks_grading_and_rows_are_graded_once(tmp_path):
    log_one(tmp_path)
    log_one(tmp_path, ticker="BBB")
    cl = {"AAA": flat_closes(last=101.0), "BBB": flat_closes(last=99.0)}
    assert grade_matured(tmp_path, {"AAA": cl["AAA"]}, SESS) == 1
    path = tmp_path / "forecasts" / "grades" / "2026-11.csv"
    path.write_bytes(path.read_bytes() + b"2026-11-25,BBB,5,2026-12-0")      # cut short, no newline
    old = path.read_bytes()
    assert grade_matured(tmp_path, cl, SESS) == 1                              # BBB is graded now
    assert grade_matured(tmp_path, cl, SESS) == 0                              # and only once
    assert path.read_bytes().startswith(old)
    seen = {}
    g = read_grades(tmp_path, damaged=seen)
    assert sorted(g["ticker"]) == ["AAA", "BBB"] and seen == {"2026-11.csv": 1}


def test_a_wrong_grades_header_still_raises(tmp_path):
    folder = tmp_path / "forecasts" / "grades"
    folder.mkdir(parents=True)
    (folder / "2026-12.csv").write_bytes(b"date,ticker,horizon\n2026-12-04,AAA,5\n")
    with pytest.raises(ValueError, match="header"):
        read_grades(tmp_path)
