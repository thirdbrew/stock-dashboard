"""Tests for core.events.calendar. Offline; synthetic data only."""

from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from core.events.calendar import (
    KINDS, holidays, horizon_warning, index_rebalance, load_calendar,
    market_events, monthly_opex, past_events, sessions_after, short_interest_dates, ticker_events,
)
from core.metrics import squeeze_radar as sr

HEADER = "date,kind,label,source"
SRC = "https://example.org/page"
REPO_CAL = Path(__file__).resolve().parent.parent / "config" / "calendar.csv"


def row(d, kind="FOMC", label="Something"):
    return {"date": d, "kind": kind, "label": label, "source": SRC}


def write(tmp_path, text):
    p = tmp_path / "cal.csv"
    p.write_bytes(text.encode("utf-8"))
    return p


# ---- opex and rebalance -------------------------------------------------

def test_opex():
    assert monthly_opex(2026, 12, set()) == date(2026, 12, 18)


def test_opex_good_friday():
    assert monthly_opex(2025, 4, {date(2025, 4, 18)}) == date(2025, 4, 17)


def test_opex_thursday_also_holiday_gives_wednesday():
    hol = {date(2025, 4, 18), date(2025, 4, 17)}
    assert monthly_opex(2025, 4, hol) == date(2025, 4, 16)


def test_rebalance():
    assert index_rebalance(2027, 3, set()) == date(2027, 3, 19)
    assert index_rebalance(2027, 2, set()) is None
    for m in (6, 9, 12):
        assert index_rebalance(2027, m, set()) == monthly_opex(2027, m, set())


# ---- short-interest dates -----------------------------------------------

def test_short_interest_dates_follow_radar():
    ev = short_interest_dates(2026, 11)
    settles = sr.settlement_dates_for_month(2026, 11)
    assert [e["date"] for e in ev] == [sr.public_date(s).isoformat() for s in settles]
    assert ev[0]["kind"] == "SHORT_INTEREST"
    assert ev[0]["label"] == f"Short interest published (settlement {settles[0].isoformat()})"
    assert ev[0]["source"] == ""


# ---- load_calendar ------------------------------------------------------

def test_load_sorted_and_typed(tmp_path):
    p = write(tmp_path, f"{HEADER}\n2027-01-05,NFP,B,{SRC}\n2027-01-05,FOMC,A,{SRC}\n"
                        f"2026-12-01,CPI,C,{SRC}\n")
    rows = load_calendar(p)
    assert [(r["date"], r["kind"]) for r in rows] == [
        (date(2026, 12, 1), "CPI"), (date(2027, 1, 5), "FOMC"), (date(2027, 1, 5), "NFP")]
    assert rows[0] == {"date": date(2026, 12, 1), "kind": "CPI", "label": "C", "source": SRC}


def test_load_skips_comments_and_blanks_and_names_physical_line(tmp_path):
    p = write(tmp_path, f"# one\n# two\n{HEADER}\n\n# mid\n2026-13-01,FOMC,A,{SRC}\n")
    with pytest.raises(ValueError, match=r"line 6\b"):
        load_calendar(p)
    ok = write(tmp_path, f"# one\n\n{HEADER}\n# mid\n2026-12-01,FOMC,A,{SRC}\n\n")
    assert len(load_calendar(ok)) == 1


def test_load_header_required(tmp_path):
    p = write(tmp_path, f"# c\ndate,kind,label\n2026-12-01,FOMC,A,{SRC}\n")
    with pytest.raises(ValueError, match=r"line 2\b"):
        load_calendar(p)


@pytest.mark.parametrize("bad,lineno", [
    ("2026-12-01,FOMC,A,http://example.org/x", 3),   # not https
    ("2026-12-01,WAT,A,https://example.org/x", 3),   # unknown kind
    ("2026-12-01,FOMC,A", 3),                        # missing field
    ("2026-12-01,FOMC,A,https://example.org/x,extra", 3),  # extra field
    ("2026-12-01,FOMC,,https://example.org/x", 3),   # empty label
])
def test_load_bad_row_names_line(tmp_path, bad, lineno):
    p = write(tmp_path, f"# c\n{HEADER}\n{bad}\n")
    with pytest.raises(ValueError, match=rf"line {lineno}\b"):
        load_calendar(p)


def test_load_duplicate_names_second_line(tmp_path):
    p = write(tmp_path, f"{HEADER}\n2026-12-01,FOMC,A,{SRC}\n2026-12-02,CPI,B,{SRC}\n"
                        f"2026-12-01,FOMC,C,{SRC}\n")
    with pytest.raises(ValueError, match=r"line 4\b"):
        load_calendar(p)


def test_holidays_set():
    rows = [row(date(2026, 12, 25), "HOLIDAY"), row(date(2026, 12, 9), "FOMC")]
    assert holidays(rows) == {date(2026, 12, 25)}


def test_repo_calendar_loads():
    assert load_calendar(REPO_CAL)


def test_repo_calendar_shape():
    """Structural checks only: routine upkeep of the file (adding or dropping dates) must never
    fail the test step that gates the nightly build."""
    rows = load_calendar(REPO_CAL)
    assert len(rows) >= 40
    keys = [(r["date"], r["kind"]) for r in rows]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
    assert set(r["kind"] for r in rows) <= KINDS
    assert set(Counter(r["kind"] for r in rows)) == KINDS           # at least one row of each
    assert all(r["source"].startswith("https://") for r in rows)
    assert b"\r" not in REPO_CAL.read_bytes()
    assert rows[0]["date"] <= date(2026, 12, 31)


def test_load_accepts_a_byte_order_mark_and_keeps_physical_line_numbers(tmp_path):
    body = f"{HEADER}\n2026-12-01,FOMC,A,{SRC}\n"
    p = tmp_path / "bom.csv"
    p.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    assert len(load_calendar(p)) == 1
    bad = tmp_path / "bom_bad.csv"
    bad.write_bytes(b"\xef\xbb\xbf" + (body + f"2026-13-01,CPI,B,{SRC}\n").encode("utf-8"))
    with pytest.raises(ValueError, match=r"line 3\b"):
        load_calendar(bad)


# ---- market_events ------------------------------------------------------

def test_market_events_window_inclusive_and_holidays_hidden():
    today = date(2027, 1, 4)
    end = today + timedelta(days=60)
    rows = [
        row(today - timedelta(days=1), "CPI", "out-low"),
        row(today, "CPI", "on-today"),
        row(end, "NFP", "on-end"),
        row(end + timedelta(days=1), "NFP", "out-high"),
        row(today + timedelta(days=3), "HOLIDAY", "Closed"),
    ]
    labels = {e["label"] for e in market_events(today, rows)}
    assert "on-today" in labels and "on-end" in labels
    assert "out-low" not in labels and "out-high" not in labels
    assert "Closed" not in labels
    assert all(e["kind"] != "HOLIDAY" for e in market_events(today, rows))


def test_market_events_shape_sorted_unique():
    today = date(2026, 12, 6)
    rows = [row(date(2026, 12, 9), "FOMC", "FOMC decision")]
    ev = market_events(today, rows)
    assert all(set(e) == {"date", "kind", "label", "source"} for e in ev)
    assert all(isinstance(e["date"], str) for e in ev)
    assert [(e["date"], e["kind"]) for e in ev] == sorted((e["date"], e["kind"]) for e in ev)
    assert len({(e["date"], e["kind"], e["label"]) for e in ev}) == len(ev)
    kinds = {e["kind"] for e in ev}
    assert {"FOMC", "OPEX", "REBALANCE", "SHORT_INTEREST"} <= kinds
    opex = [e for e in ev if e["kind"] == "OPEX"][0]
    assert opex["date"] == "2026-12-18" and opex["label"] == "Monthly option expiry"
    assert opex["source"] == ""
    assert [e for e in ev if e["kind"] == "FOMC"][0]["source"] == SRC


def test_market_events_opex_steps_back_for_holiday():
    rows = [row(date(2026, 12, 18), "HOLIDAY", "Closed")]
    ev = market_events(date(2026, 12, 6), rows, days=20)
    assert [e["date"] for e in ev if e["kind"] == "OPEX"] == ["2026-12-17"]


def test_market_events_finds_next_month_publication_of_late_settlement():
    # Settlement 2026-11-30 publishes in December; window starts Dec 1.
    settle = sr.settlement_dates_for_month(2026, 11)[1]
    pub = sr.public_date(settle)
    assert pub.month == 12 and pub.day > 1
    ev = market_events(date(2026, 12, 1), [])
    si = [e for e in ev if e["kind"] == "SHORT_INTEREST"]
    assert pub.isoformat() in [e["date"] for e in si]
    assert any(settle.isoformat() in e["label"] for e in si)


def test_market_events_no_rows_does_not_raise():
    assert isinstance(market_events(date(2026, 12, 6), []), list)


# ---- ticker_events ------------------------------------------------------

TODAY = date(2026, 12, 6)


def fund(**extra):
    return {"extra": extra}


def test_ticker_none_and_missing_extra():
    assert ticker_events(None, TODAY) == []
    assert ticker_events({}, TODAY) == []
    assert ticker_events({"extra": None}, TODAY) == []
    assert ticker_events({"extra": "junk"}, TODAY) == []


def test_ticker_earnings_boundary():
    assert ticker_events(fund(next_earnings=TODAY.isoformat()), TODAY) == [
        {"date": "2026-12-06", "kind": "EARNINGS", "label": "Earnings (expected)", "source": ""}]
    y = (TODAY - timedelta(days=1)).isoformat()
    assert ticker_events(fund(next_earnings=y), TODAY) == []


def test_ticker_ex_dividend_boundary():
    ev = ticker_events(fund(ex_dividend=TODAY.isoformat()), TODAY)
    assert [(e["kind"], e["label"]) for e in ev] == [("EX_DIVIDEND", "Ex-dividend")]
    assert ticker_events(fund(ex_dividend=(TODAY - timedelta(days=1)).isoformat()), TODAY) == []


def test_ticker_split_window_365():
    d365 = (TODAY - timedelta(days=365)).isoformat()
    d366 = (TODAY - timedelta(days=366)).isoformat()
    assert [e["date"] for e in ticker_events(fund(last_split={"date": d365, "ratio": 2.0}), TODAY)] == [d365]
    assert ticker_events(fund(last_split={"date": d366, "ratio": 2.0}), TODAY) == []
    future = (TODAY + timedelta(days=1)).isoformat()
    assert ticker_events(fund(last_split={"date": future, "ratio": 2.0}), TODAY) == []


def test_ticker_split_labels():
    d = TODAY.isoformat()
    lab = lambda r: ticker_events(fund(last_split={"date": d, "ratio": r}), TODAY)[0]["label"]
    assert lab(2.0) == "Split 2-for-1"
    assert lab(10) == "Split 10-for-1"
    assert lab(1.5) == "Split, ratio 1.5000"
    assert lab(0.5) == "Split, ratio 0.5000"
    assert lab(0.1 + 0.2) == "Split, ratio 0.3000"


def test_ticker_malformed_values_skipped():
    f = fund(next_earnings="not-a-date", ex_dividend=5, last_split={"date": "2026-12-01", "ratio": "x"})
    assert ticker_events(f, TODAY) == []
    assert ticker_events(fund(last_split="bad"), TODAY) == []
    assert ticker_events(fund(last_split={"ratio": 2}), TODAY) == []
    assert ticker_events(fund(last_split={"date": TODAY.isoformat(), "ratio": float("nan")}), TODAY) == []
    assert ticker_events(fund(last_split={"date": TODAY.isoformat(), "ratio": True}), TODAY) == []


def test_ticker_events_sorted_and_json_ready():
    f = fund(next_earnings="2026-12-20", ex_dividend="2026-12-10",
             last_split={"date": "2026-06-01", "ratio": 4})
    ev = ticker_events(f, TODAY)
    assert [e["date"] for e in ev] == ["2026-06-01", "2026-12-10", "2026-12-20"]
    assert all(set(e) == {"date", "kind", "label", "source"} for e in ev)


# ---- horizon_warning ----------------------------------------------------

def test_warning_boundary():
    last = date(2026, 12, 31)
    rows = [row(last, "CPI")]
    msg = horizon_warning(rows, date(2026, 12, 6))
    assert msg == "Calendar dates are listed through 2026-12-31; later dates are not shown yet."
    assert "retype" not in msg and "config" not in msg
    assert msg.isascii() and "\n" not in msg
    assert horizon_warning(rows, last - timedelta(days=60)) is None
    assert horizon_warning(rows, last - timedelta(days=59)) is not None


def test_warning_ignores_holiday_rows_and_empty():
    rows = [row(date(2026, 12, 20), "CPI"), row(date(2029, 1, 1), "HOLIDAY")]
    msg = horizon_warning(rows, date(2026, 12, 6))
    assert msg and "2026-12-20" in msg
    for none in ([], [row(date(2029, 1, 1), "HOLIDAY")]):
        msg = horizon_warning(none, date(2026, 12, 6))
        assert msg == "No calendar dates are listed yet." and msg.isascii()


YEAR_END = [row(date(2027, 11, 17), "FOMC"), row(date(2027, 12, 3), "NFP"), row(date(2027, 12, 10), "CPI")]


def test_warning_when_every_kind_runs_out():
    assert horizon_warning(YEAR_END, date(2027, 11, 20)) is not None


@pytest.mark.parametrize("today,fed", [
    (date(2027, 11, 20), [date(2028, 1, 26)]),                      # one Fed date of the next year
    (date(2028, 3, 1), [date(2028, 3, 15), date(2028, 12, 13)]),    # only the Fed's new dates typed
])
def test_warning_is_not_hidden_by_a_kind_that_reaches_further(today, fed):
    """The Fed lists its dates further ahead than the Bureau of Labor Statistics, and they do not
    stand in for the CPI and jobs-report dates."""
    msg = horizon_warning(YEAR_END + [row(d, "FOMC") for d in fed], today)
    assert msg is not None
    assert "through 2027-12-03" in msg and "some later dates are not shown yet" in msg
    assert msg.isascii() and "\n" not in msg


def test_warning_counts_from_the_kind_that_ends_first():
    rows = YEAR_END + [row(date(2028, 1, 26), "FOMC")]
    first_end = date(2027, 12, 3)
    assert horizon_warning(rows, first_end - timedelta(days=60)) is None
    assert horizon_warning(rows, first_end - timedelta(days=59)) is not None


# ---- sessions ahead and past decision days -------------------------------

def test_sessions_after_skips_weekends_and_holidays():
    hol = {date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18)}
    s = sessions_after(date(2026, 12, 18), hol)
    assert len(s) == 21 and s[0] == date(2026, 12, 21)
    assert s[4] == date(2026, 12, 28)          # 21, 22, 23, 24, then the 25th is a holiday
    assert s[-1] == date(2027, 1, 21)          # Jan 18 skipped; without it the 21st session is Jan 20
    assert not set(s) & hol and all(d.weekday() < 5 for d in s)


def test_sessions_after_a_saturday():
    assert sessions_after(date(2026, 12, 5), set(), 1) == [date(2026, 12, 7)]


def test_past_events_window():
    rows = [row(date(2021, 12, 5)), row(date(2021, 12, 6)), row(date(2026, 12, 6)),
            row(date(2026, 12, 7)), row(date(2026, 11, 4), "CPI")]
    got = past_events(date(2026, 12, 7), rows)
    assert [e["date"] for e in got] == ["2021-12-06", "2026-12-06"]   # 2026-12-07 minus 1827 days is 2021-12-06; today excluded; CPI never


def test_repo_calendar_past_rows_are_fomc():
    rows = load_calendar(REPO_CAL)
    past = [r for r in rows if r["date"] < date(2026, 12, 1)]
    assert len(past) >= 35 and {r["kind"] for r in past} == {"FOMC"}
