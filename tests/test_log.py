from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.forecast.log import (LOG_COLUMNS, MODEL_VERSION, append_forecasts, cutoff,
                               forecast_rows, may_write, read_log)

NY = ZoneInfo("America/New_York")
FRI = date(2026, 12, 4)
FRI_NIGHT = datetime(2026, 12, 4, 23, 0, tzinfo=NY)


def make_fc(scale=1.0):
    def rec(s, fallback=0):
        return {"sigma": 0.02 * s, "lo68": -0.02 * s, "hi68": 0.02 * s, "lo95": -0.04 * s,
                "hi95": 0.04 * s, "base_sigma": 0.025 * s, "base_lo68": -0.025 * s,
                "base_hi68": 0.025 * s, "base_lo95": -0.05 * s, "base_hi95": 0.05 * s,
                "fallback": fallback}
    return {5: rec(scale), 21: rec(2 * scale, 1)}


def rows_for(as_of, tickers=("AAA", "BBB")):
    return [r for t in tickers for r in forecast_rows(as_of, t, make_fc())]


def log_file(root, month):
    return root / "forecasts" / "log" / f"{month}.csv"


def test_cutoff():
    assert cutoff(date(2026, 12, 4)) == datetime(2026, 12, 7, 9, 30, tzinfo=NY)


def test_cutoff_summer_time_and_friday():
    c = cutoff(date(2026, 7, 1))
    assert c == datetime(2026, 7, 2, 9, 30, tzinfo=NY)
    assert c.utcoffset() == timedelta(hours=-4)
    assert cutoff(date(2026, 7, 3)).date() == date(2026, 7, 6)  # Friday -> Monday
    assert cutoff(date(2026, 7, 4)).date() == date(2026, 7, 6)  # Saturday -> Monday


def test_cutoff_boundary():
    c = cutoff(FRI)
    assert not may_write(FRI, c)
    assert may_write(FRI, c - timedelta(seconds=1))
    utc = c.astimezone(timezone.utc)
    assert not may_write(FRI, utc)
    assert may_write(FRI, utc - timedelta(seconds=1))
    with pytest.raises(ValueError):
        may_write(FRI, datetime(2026, 12, 4, 23, 0))


def test_late_run_refused(tmp_path):
    with pytest.raises(ValueError):
        append_forecasts(tmp_path, rows_for(FRI), FRI, datetime(2026, 12, 7, 9, 31, tzinfo=NY))
    assert not (tmp_path / "forecasts").exists()


def test_rerun_and_weekend_add_nothing(tmp_path):
    rows = rows_for(FRI)
    assert append_forecasts(tmp_path, rows, FRI, FRI_NIGHT) == 4
    assert append_forecasts(tmp_path, rows, FRI, datetime(2026, 12, 5, 10, 0, tzinfo=NY)) == 0
    assert len(read_log(tmp_path)) == 4


def test_repeats_inside_rows_skipped(tmp_path):
    rows = rows_for(FRI, ("AAA",))
    assert append_forecasts(tmp_path, rows + rows, FRI, FRI_NIGHT) == 2


def test_wrong_date_row_raises_and_file_untouched(tmp_path):
    bad = rows_for(FRI) + forecast_rows(date(2026, 12, 3), "CCC", make_fc())
    with pytest.raises(ValueError):
        append_forecasts(tmp_path, bad, FRI, FRI_NIGHT)
    assert not log_file(tmp_path, "2026-12").exists()
    append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT)
    before = log_file(tmp_path, "2026-12").read_bytes()
    with pytest.raises(ValueError):
        append_forecasts(tmp_path, bad, FRI, FRI_NIGHT)
    assert log_file(tmp_path, "2026-12").read_bytes() == before


def test_month_split(tmp_path):
    a, b = date(2026, 12, 31), date(2027, 1, 4)
    assert append_forecasts(tmp_path, rows_for(a), a, datetime(2026, 12, 31, 22, tzinfo=NY)) == 4
    assert append_forecasts(tmp_path, rows_for(b), b, datetime(2027, 1, 4, 22, tzinfo=NY)) == 4
    assert log_file(tmp_path, "2026-12").exists() and log_file(tmp_path, "2027-01").exists()
    df = read_log(tmp_path)
    assert list(df["date"].unique()) == ["2026-12-31", "2027-01-04"]


def test_old_bytes_stay_a_prefix(tmp_path):
    append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT)
    p = log_file(tmp_path, "2026-12")
    old = p.read_bytes()
    mon = date(2026, 12, 7)
    append_forecasts(tmp_path, rows_for(mon), mon, datetime(2026, 12, 7, 22, tzinfo=NY))
    new = p.read_bytes()
    assert new.startswith(old) and len(new) > len(old)
    assert b"\r" not in new
    assert new.count(b"date,ticker") == 1  # header written once


def test_missing_final_newline_is_repaired_by_append(tmp_path):
    append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT)
    p = log_file(tmp_path, "2026-12")
    p.write_bytes(p.read_bytes().rstrip(b"\n"))
    old = p.read_bytes()
    mon = date(2026, 12, 7)
    append_forecasts(tmp_path, rows_for(mon), mon, datetime(2026, 12, 7, 22, tzinfo=NY))
    new = p.read_bytes()
    assert new.startswith(old) and new[len(old):len(old) + 1] == b"\n"
    assert len(read_log(tmp_path)) == 8


def test_row_columns_and_format():
    rows = forecast_rows(FRI, "AAA", make_fc())
    assert [r["horizon"] for r in rows] == [5, 21]
    assert all(list(r) == LOG_COLUMNS for r in rows)
    assert rows[0]["sigma"] == "0.020000" and rows[0]["fallback"] == 0
    assert rows[1]["fallback"] == 1 and rows[0]["model_version"] == MODEL_VERSION
    assert rows[0]["date"] == "2026-12-04"


def test_read_log_empty_and_types(tmp_path):
    df = read_log(tmp_path)
    assert list(df.columns) == LOG_COLUMNS and df.empty
    append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT)
    df = read_log(tmp_path)
    assert list(df.columns) == LOG_COLUMNS
    assert df["date"].iloc[0] == "2026-12-04"
    assert df["horizon"].dtype.kind == "i" and df["fallback"].dtype.kind == "i"
    assert df["sigma"].dtype.kind == "f"


def test_read_log_keeps_ticker_na(tmp_path):
    append_forecasts(tmp_path, rows_for(FRI, ("NA", "NAN")), FRI, FRI_NIGHT)
    assert set(read_log(tmp_path)["ticker"]) == {"NA", "NAN"}
    # and the key check sees them too: a rerun adds nothing
    assert append_forecasts(tmp_path, rows_for(FRI, ("NA", "NAN")), FRI, FRI_NIGHT) == 0


def test_month_comes_from_as_of_not_now(tmp_path):
    a = date(2026, 12, 31)  # Thursday; cutoff is Friday 2027-01-01 09:30
    now = datetime(2027, 1, 1, 0, 30, tzinfo=NY)
    assert append_forecasts(tmp_path, rows_for(a), a, now) == 4
    assert log_file(tmp_path, "2026-12").exists()
    assert not log_file(tmp_path, "2027-01").exists()


@pytest.mark.parametrize("break_row", [
    lambda r: {**r, "extra": "x"},
    lambda r: {k: v for k, v in r.items() if k != "sigma"},
])
def test_malformed_row_raises_and_file_untouched(tmp_path, break_row):
    good = rows_for(FRI, ("AAA",))
    bad = [good[0], break_row(good[1])]
    with pytest.raises(ValueError):
        append_forecasts(tmp_path, bad, FRI, FRI_NIGHT)
    assert not log_file(tmp_path, "2026-12").exists()
    append_forecasts(tmp_path, rows_for(FRI, ("BBB",)), FRI, FRI_NIGHT)
    before = log_file(tmp_path, "2026-12").read_bytes()
    with pytest.raises(ValueError):
        append_forecasts(tmp_path, bad, FRI, FRI_NIGHT)
    assert log_file(tmp_path, "2026-12").read_bytes() == before


def test_gitattributes_protects_forecast_files():
    path = Path(__file__).resolve().parent.parent / ".gitattributes"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert "forecasts/** -text" in lines


def test_cutoff_before_spring_clock_change():
    c = cutoff(date(2027, 3, 12))  # Friday; clocks change on Sunday 2027-03-14
    assert c == datetime(2027, 3, 15, 9, 30, tzinfo=NY)
    assert c.utcoffset() == timedelta(hours=-4)


def test_cutoff_sunday_gives_monday():
    assert cutoff(date(2026, 12, 6)) == datetime(2026, 12, 7, 9, 30, tzinfo=NY)


def test_header_only_file_reads_empty_and_gets_one_header(tmp_path):
    p = log_file(tmp_path, "2026-12")
    p.parent.mkdir(parents=True)
    p.write_bytes((",".join(LOG_COLUMNS) + "\n").encode("utf-8"))
    df = read_log(tmp_path)
    assert df.empty and list(df.columns) == LOG_COLUMNS
    assert append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT) == 4
    assert p.read_bytes().count(b"date,ticker") == 1
    assert len(read_log(tmp_path)) == 4


# ---- a line with the wrong number of fields is skipped wherever it is; nothing else is ------

MON = date(2026, 12, 7)
MON_NIGHT = datetime(2026, 12, 7, 22, tzinfo=NY)


def good_file(tmp_path):
    append_forecasts(tmp_path, rows_for(FRI), FRI, FRI_NIGHT)
    return log_file(tmp_path, "2026-12")


@pytest.mark.parametrize("fragment", [b"2026-12-07,AAA,5", b"2026-12-07,AAA,5,0.02,-0.0",
                                      b"2026-12-07,AAA,5," + b"0.02," * 20])
def test_a_cut_short_line_then_a_new_night(tmp_path, fragment):
    p = good_file(tmp_path)
    p.write_bytes(p.read_bytes() + fragment)                     # a write cut short, no newline
    old = p.read_bytes()
    # the fragment's key must not count as logged: tonight's AAA rows are still new
    assert append_forecasts(tmp_path, rows_for(MON), MON, MON_NIGHT) == 4
    new = p.read_bytes()
    assert new.startswith(old) and b"\r" not in new               # old bytes stay a prefix
    seen = {}
    df = read_log(tmp_path, damaged=seen)
    assert len(df) == 8 and set(df["date"]) == {"2026-12-04", "2026-12-07"}
    assert seen == {"2026-12.csv": 1}
    assert len(read_log(tmp_path)) == 8                           # the keyword is optional
    assert p.read_bytes() == new                                  # reading never rewrites


def test_a_complete_last_row_without_a_newline_is_kept(tmp_path):
    p = good_file(tmp_path)
    p.write_bytes(p.read_bytes().rstrip(b"\n"))
    seen = {}
    assert len(read_log(tmp_path, damaged=seen)) == 4 and seen == {}


@pytest.mark.parametrize("middle", [b"2026-12-04,AAA,5,0.02\n",
                                    b"2026-12-04,AAA,5," + b"0.02," * 20 + b"\n", b"x\n"])
def test_a_middle_line_with_the_wrong_field_count_is_skipped_and_counted(tmp_path, middle):
    p = good_file(tmp_path)
    lines = p.read_bytes().splitlines(keepends=True)
    p.write_bytes(b"".join(lines[:2]) + middle + b"".join(lines[2:]))
    before = p.read_bytes()
    seen = {}
    df = read_log(tmp_path, damaged=seen)
    assert len(df) == 4 and seen == {"2026-12.csv": 1}
    assert p.read_bytes() == before


def test_several_damaged_lines_in_several_files_are_counted_per_file(tmp_path):
    p = good_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"a,b\nc\n")
    other = log_file(tmp_path, "2027-01")
    jan = date(2027, 1, 4)
    append_forecasts(tmp_path, rows_for(jan), jan, datetime(2027, 1, 4, 22, tzinfo=NY))
    seen = {}
    assert len(read_log(tmp_path, damaged=seen)) == 8
    assert seen == {"2026-12.csv": 2} and other.exists()


def test_a_right_sized_line_with_a_bad_value_still_raises(tmp_path):
    p = good_file(tmp_path)
    lines = p.read_bytes().splitlines(keepends=True)
    fields = lines[1].rstrip(b"\n").split(b",")
    fields[3] = b"not-a-number"                                   # sigma
    p.write_bytes(lines[0] + b",".join(fields) + b"\n" + b"".join(lines[2:]))
    with pytest.raises(ValueError):
        read_log(tmp_path)


def test_a_wrong_header_still_raises(tmp_path):
    p = good_file(tmp_path)
    lines = p.read_bytes().splitlines(keepends=True)
    p.write_bytes(lines[0].replace(b"sigma", b"sigmb") + b"".join(lines[1:]))
    with pytest.raises(ValueError, match=r"2026-12\.csv: the header is not the expected one"):
        read_log(tmp_path)
    p.write_bytes(b"date,ticker\n2026-12-04,AAA\n")
    with pytest.raises(ValueError):
        read_log(tmp_path)
