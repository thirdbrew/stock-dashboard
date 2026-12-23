"""Tests for core/events/moves.py: ticker events and the move around each past one."""

import json
from datetime import date

import pandas as pd

from core.events.moves import MIN_REPORTS, chart_events, event_moves, typical_earnings_move

# Business days 2026-07-27 to 2026-08-07, a tz-naive normalized DatetimeIndex like prices.py makes.
_DAYS = pd.bdate_range("2026-07-27", "2026-08-07")
CLOSES = pd.Series([100, 100, 100, 100, 100, 110, 121, 121, 108.9, 108.9], index=_DAYS, dtype=float)
AS_OF = date(2026, 8, 7)


def test_min_reports_is_four():
    assert MIN_REPORTS == 4


def test_weekend_event_uses_next_session():
    assert event_moves(CLOSES, date(2026, 8, 1)) == (0.1, 0.1)      # Sat -> Mon: 110/100-1, 121/110-1


def test_moves_at_the_edges():
    assert event_moves(CLOSES, date(2026, 8, 6)) == (-0.1, 0.0)     # 108.9/121-1, then flat
    assert event_moves(CLOSES, date(2026, 8, 7)) == (0.0, None)     # last close: no next session
    assert event_moves(CLOSES, date(2026, 7, 27)) == (None, 0.0)    # first close: no previous
    assert event_moves(CLOSES, date(2026, 8, 8)) == (None, None)    # after the last close


def test_event_moves_on_a_session_day_uses_that_day():
    # "on or after d": Aug 3 itself is the session, so 110/100-1 and 121/110-1.
    assert event_moves(CLOSES, date(2026, 8, 3)) == (0.1, 0.1)


def test_event_moves_cleans_bad_closes_and_unsorted_input():
    # NaN and non-positive closes are dropped before looking for the neighbours; order is not assumed.
    s = pd.Series([float("nan"), 50.0, 0.0, 100.0, -3.0, 110.0],
                  index=pd.to_datetime(["2026-08-03", "2026-08-07", "2026-08-05",
                                        "2026-08-04", "2026-08-06", "2026-08-10"]))
    # Valid sorted: Aug 4 100, Aug 7 50, Aug 10 110.  Event Aug 7: 50/100-1 = -0.5, 110/50-1 = 1.2
    assert event_moves(s, date(2026, 8, 7)) == (-0.5, 1.2)
    assert event_moves(s, date(2026, 8, 5)) == (-0.5, 1.2)           # first valid close on or after
    assert event_moves(s, date(2026, 8, 4)) == (None, -0.5)          # first valid close: no previous


def test_event_moves_junk_never_raises():
    assert event_moves(None, date(2026, 8, 1)) == (None, None)
    assert event_moves(pd.Series([], dtype=float), date(2026, 8, 1)) == (None, None)
    assert event_moves("x", date(2026, 8, 1)) == (None, None)


def test_event_moves_returns_plain_floats_without_negative_zero():
    flat = pd.Series([100.0, 100.0, 100.0], index=pd.bdate_range("2026-08-03", periods=3))
    got = event_moves(flat, date(2026, 8, 4))
    assert got == (0.0, 0.0)
    assert all(type(v) is float for v in got)
    assert str(got[0]) == "0.0" and str(got[1]) == "0.0"


def test_chart_events_past_and_coming():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-08-01", "2026-08-20", "bad"],
            "next_earnings": "2026-08-20", "ex_dividends": ["2026-08-06", "2026-07-01"],
            "ex_dividend": "2026-08-14", "splits": [{"date": "2026-08-03", "ratio": 2.0},
                                                    {"date": "2026-08-04", "ratio": "x"}]}}
    assert chart_events(fund, CLOSES, AS_OF) == [
        {"date": "2026-08-01", "kind": "EARNINGS", "label": "Earnings", "day_move": 0.1, "next_move": 0.1},
        {"date": "2026-08-03", "kind": "SPLIT", "label": "Split 2-for-1", "day_move": 0.1, "next_move": 0.1},
        {"date": "2026-08-06", "kind": "EX_DIVIDEND", "label": "Ex-dividend", "day_move": -0.1, "next_move": 0.0},
        {"date": "2026-08-14", "kind": "EX_DIVIDEND", "label": "Ex-dividend", "day_move": None, "next_move": None},
        {"date": "2026-08-20", "kind": "EARNINGS", "label": "Earnings (expected)", "day_move": None, "next_move": None}]
    # 2026-07-01 is before the first close (dropped); 2026-08-20 appears once; "bad" and ratio "x" skipped


def test_as_of_day_itself_is_past():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-08-07", "2026-08-08"]}}
    got = chart_events(fund, CLOSES, AS_OF)
    # 08-07 <= as_of is past (label "Earnings", moves (0.0, None)); 08-08 is coming.
    assert got == [
        {"date": "2026-08-07", "kind": "EARNINGS", "label": "Earnings", "day_move": 0.0, "next_move": None},
        {"date": "2026-08-08", "kind": "EARNINGS", "label": "Earnings (expected)", "day_move": None,
         "next_move": None}]


def test_first_close_day_is_kept_and_the_day_before_is_dropped():
    fund = {"kind": "stock", "extra": {"ex_dividends": ["2026-07-26", "2026-07-27"]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert got == [{"date": "2026-07-27", "kind": "EX_DIVIDEND", "label": "Ex-dividend",
                    "day_move": None, "next_move": 0.0}]


def test_two_events_on_one_day_are_both_kept():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-08-06"], "ex_dividends": ["2026-08-06"]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert [(e["date"], e["kind"]) for e in got] == [("2026-08-06", "EARNINGS"), ("2026-08-06", "EX_DIVIDEND")]
    assert all(e["day_move"] == -0.1 and e["next_move"] == 0.0 for e in got)


def test_duplicate_dates_in_one_kind_collapse():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-08-06", "2026-08-06"],
                                       "ex_dividends": ["2026-08-06"], "ex_dividend": "2026-08-06",
                                       "splits": [{"date": "2026-08-03", "ratio": 2.0},
                                                  {"date": "2026-08-03", "ratio": 2.0}]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert [(e["date"], e["kind"]) for e in got] == [
        ("2026-08-03", "SPLIT"), ("2026-08-06", "EARNINGS"), ("2026-08-06", "EX_DIVIDEND")]


def test_first_entry_wins_for_a_repeated_date_and_kind():
    fund = {"kind": "stock", "extra": {"splits": [{"date": "2026-08-03", "ratio": 2.0},
                                                  {"date": "2026-08-03", "ratio": 3.0}]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert [e["label"] for e in got] == ["Split 2-for-1"]


def test_fund_has_no_earnings():
    fund = {"kind": "etf", "extra": {"earnings_dates": ["2026-08-06", "2026-08-20"],
                                     "next_earnings": "2026-08-20", "ex_dividends": ["2026-08-06"]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert [e["kind"] for e in got] == ["EX_DIVIDEND"]


def test_old_record_without_history():
    fund = {"kind": "stock", "extra": {"next_earnings": "2026-08-20"}}
    assert chart_events(fund, CLOSES, AS_OF) == [
        {"date": "2026-08-20", "kind": "EARNINGS", "label": "Earnings (expected)",
         "day_move": None, "next_move": None}]
    old = {"kind": "stock", "extra": {"ex_dividend": "2026-08-14"}}
    assert [e["kind"] for e in chart_events(old, CLOSES, AS_OF)] == ["EX_DIVIDEND"]


def test_old_record_next_earnings_in_the_past_gets_moves():
    fund = {"kind": "stock", "extra": {"next_earnings": "2026-08-04"}}
    got = chart_events(fund, CLOSES, AS_OF)
    # Aug 4: 121/110-1 = 0.1, then 121/121-1 = 0.0
    assert got == [{"date": "2026-08-04", "kind": "EARNINGS", "label": "Earnings",
                    "day_move": 0.1, "next_move": 0.0}]


def test_non_integer_split_ratio_label():
    fund = {"kind": "stock", "extra": {"splits": [{"date": "2026-08-04", "ratio": 0.5}]}}
    got = chart_events(fund, CLOSES, AS_OF)
    assert got[0]["label"] == "Split, ratio 0.5000"


def test_none_and_junk_never_raise():
    assert chart_events(None, CLOSES, AS_OF) == []
    assert chart_events({}, CLOSES, AS_OF) == []
    assert chart_events({"extra": "x"}, CLOSES, AS_OF) == []
    assert chart_events({"kind": "stock", "extra": {"earnings_dates": ["2026-08-06"]}},
                        pd.Series([], dtype=float), AS_OF) == []
    assert chart_events({"kind": "stock", "extra": {"earnings_dates": ["2026-08-06"]}}, None, AS_OF) == []
    junk = {"kind": ["etf"], "extra": {"earnings_dates": "2026-08-06", "ex_dividends": 5,
                                       "splits": [None, 3, "x", {"date": 7, "ratio": 2.0},
                                                  {"date": "2026-08-04"}, {"date": "2026-08-04", "ratio": True}],
                                       "next_earnings": 20260820, "ex_dividend": {"a": 1}}}
    assert chart_events(junk, CLOSES, AS_OF) == []
    mixed = {"kind": "stock", "extra": {"earnings_dates": [None, 5, ["2026-08-06"], "2026-08-06"]}}
    assert [e["date"] for e in chart_events(mixed, CLOSES, AS_OF)] == ["2026-08-06"]


def test_empty_closes_still_lists_coming_events():
    fund = {"kind": "stock", "extra": {"next_earnings": "2026-08-20"}}
    got = chart_events(fund, pd.Series([], dtype=float), AS_OF)
    assert [e["date"] for e in got] == ["2026-08-20"]


def test_output_is_json_clean():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-08-01", "2026-08-20"]}}
    text = json.dumps(chart_events(fund, CLOSES, AS_OF), allow_nan=False)
    assert "NaN" not in text and "-0.0" not in text


def test_typical_move_median_and_floor():
    ev = [{"kind": "EARNINGS", "day_move": a, "next_move": b}
          for a, b in [(0.1, 0.1), (-0.05, 0.0), (0.02, -0.03), (0.0, 0.04)]]
    # two-session moves 0.21, -0.05, -0.0106 (1.02 * 0.97 - 1), 0.04 -> abs sorted 0.0106, 0.04, 0.05, 0.21
    assert typical_earnings_move(ev) == {"median": 0.045, "count": 4}
    assert typical_earnings_move(ev[:3]) is None                           # under four reports
    assert typical_earnings_move(ev + [{"kind": "EARNINGS", "day_move": 0.3, "next_move": None},
                                       {"kind": "EX_DIVIDEND", "day_move": 0.3, "next_move": 0.3}])["count"] == 4


def test_typical_move_min_reports_argument_and_odd_count():
    ev = [{"kind": "EARNINGS", "day_move": a, "next_move": 0.0} for a in (0.1, -0.2, 0.05)]
    # abs 0.1, 0.2, 0.05 -> median 0.1
    assert typical_earnings_move(ev, min_reports=3) == {"median": 0.1, "count": 3}
    assert typical_earnings_move(ev, min_reports=4) is None
    assert typical_earnings_move([]) is None
    assert typical_earnings_move(None) is None


NOV_CLOSES = pd.Series(range(100, 100 + len(pd.bdate_range("2026-11-02", "2026-12-04"))),
                       index=pd.bdate_range("2026-11-02", "2026-12-04"), dtype=float)
DEC_4 = date(2026, 12, 4)


def _coming(got):
    return [(e["date"], e["kind"]) for e in got if e["date"] > DEC_4.isoformat()]


def test_a_calendar_date_a_day_before_the_history_date_is_the_same_ex_dividend():
    fund = {"kind": "stock", "extra": {"ex_dividends": ["2026-11-12"], "ex_dividend": "2026-11-11"}}
    got = chart_events(fund, NOV_CLOSES, DEC_4)
    assert [(e["date"], e["kind"]) for e in got] == [("2026-11-12", "EX_DIVIDEND")]


def test_a_calendar_date_a_day_off_a_coming_history_date_is_one_earnings_marker():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-10-29", "2027-01-29"],
                                       "next_earnings": "2027-01-28"}}
    got = chart_events(fund, NOV_CLOSES, DEC_4)
    assert _coming(got) == [("2027-01-29", "EARNINGS")]
    assert [e["label"] for e in got if e["date"] == "2027-01-29"] == ["Earnings (expected)"]


def test_a_coming_calendar_date_is_kept_when_the_history_has_only_past_dates():
    fund = {"kind": "stock", "extra": {"earnings_dates": ["2026-11-05", "2026-11-19"],
                                       "next_earnings": "2027-01-28"}}
    got = chart_events(fund, NOV_CLOSES, DEC_4)
    assert _coming(got) == [("2027-01-28", "EARNINGS")]
    assert [e["date"] for e in got if e["date"] <= DEC_4.isoformat()] == ["2026-11-05", "2026-11-19"]


def test_two_days_apart_keeps_both_dates_and_one_day_apart_keeps_one():
    for single, want in (("2027-01-28", ["2027-01-29"]), ("2027-01-29", ["2027-01-29"]),
                         ("2027-01-30", ["2027-01-29"]),
                         ("2027-01-27", ["2027-01-27", "2027-01-29"]),
                         ("2027-01-31", ["2027-01-29", "2027-01-31"])):
        fund = {"kind": "stock", "extra": {"earnings_dates": ["2027-01-29"], "next_earnings": single}}
        assert [d for d, _ in _coming(chart_events(fund, NOV_CLOSES, DEC_4))] == want, single
