"""The trading days of a build: the typed holiday calendar, checked against the prices.

The price source leaves out a day now and then, for the benchmark alone or for nearly every ticker,
and gives it back days later. A grade is never rewritten, so a lost day must not move an outcome
date, and a day nobody can vouch for must hold the grades back. Offline, with a made-up world."""

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

import build as build_mod
import test_build as tb
from build import build
from core.events.calendar import holidays, load_calendar, sessions_after
from core.forecast.grader import GRADE_COLUMNS, read_grades
from core.forecast.log import LOG_COLUMNS, append_csv_rows, month_file, read_log
from core.forecast.scorecard import VERDICT_BETTER

HOLIDAYS = holidays(load_calendar(tb.REPO / "config" / "calendar.csv"))
DAYS = pd.DatetimeIndex([d for d in pd.bdate_range("2025-06-02", "2028-03-31")
                         if d.date() not in HOLIDAYS])
MADE = date(2027, 1, 8)                # a Friday; its fifth session is Friday the 15th
LOST = date(2027, 1, 13)               # the Wednesday between them
FIFTH = date(2027, 1, 15)
KING = date(2027, 1, 18)               # a typed holiday, the Monday after
AFTER = date(2027, 1, 19)              # the session after the fifth
NAMES = ("SPY", "QQQ", "AAA", "BBB", "ETF1")


def _prices(seed, index=DAYS):
    steps = np.random.default_rng(seed).normal(0.0003, 0.01, len(index))
    return pd.Series(100.0 * np.cumprod(1.0 + steps), index=index, name="close")


FULL = {t: _prices(seed) for seed, t in enumerate(NAMES, start=21)}


def world(end, lost=(), day=LOST):
    """Every series up to `end`; the tickers in `lost` lack `day`."""
    out = {t: s[s.index <= pd.Timestamp(end)] for t, s in FULL.items()}
    return {t: s.drop(pd.Timestamp(day)) if t in lost and day <= end else s
            for t, s in out.items()}


def night(tmp_path, day, data):
    """One nightly build in the evening of `day`, a date or a day of January 2027; returns the
    page's warnings."""
    day = day if isinstance(day, date) else date(2027, 1, day)
    root, cache = tmp_path / "root", tmp_path / "cache"
    if not root.exists():
        tb.make_root(tmp_path), tb.make_cache(tmp_path)
    clock = tb.SeqClock(datetime(day.year, day.month, day.day, 22, 15, tzinfo=tb.NY))
    assert build("public", tmp_path / "out", cache, root, clock,
                 fetchers=tb.Fake(data).fetchers(), env=tb.BLOCK_ENV) == 0
    return tb.load(tmp_path / "out" / "data" / "index.json")["warnings"]


def outcomes(tmp_path, made=MADE):
    """{ticker: outcome date} of the 5-session forecasts of `made` that have a grade."""
    g = read_grades(tmp_path / "root")
    g = g[(g["date"] == made.isoformat()) & (g["horizon"] == 5)]
    assert g["ticker"].is_unique
    return dict(zip(g["ticker"], g["outcome_date"]))


def everyone(day, but=()):
    return {t: day.isoformat() for t in NAMES if t not in but}


def doubted(warnings, day=LOST):
    return [w for w in warnings if day.isoformat() in w]


# ---- a day the price source lost ---------------------------------------------------------

def test_a_forecast_is_graded_on_its_fifth_session(tmp_path):
    assert sessions_after(MADE, HOLIDAYS, 5)[-1] == FIFTH
    for day in (8, 13, 15, 19):
        warnings = night(tmp_path, day, world(date(2027, 1, day)))
    assert outcomes(tmp_path) == everyone(FIFTH) and doubted(warnings) == []
    grade = read_grades(tmp_path / "root").set_index(["date", "ticker", "horizon"]).loc[
        (MADE.isoformat(), "AAA", 5)]
    aaa = FULL["AAA"]
    assert grade["realized"] == pytest.approx(
        aaa[pd.Timestamp(FIFTH)] / aaa[pd.Timestamp(MADE)] - 1, abs=1e-6)


@pytest.mark.parametrize("lost_from", [13, 15], ids=["from its own night on", "from a later night on"])
@pytest.mark.parametrize("lost", [("SPY",), ("SPY", "QQQ", "AAA", "BBB"), NAMES],
                         ids=["the benchmark", "most tickers", "every ticker"])
def test_a_lost_day_never_moves_an_outcome_date(tmp_path, lost, lost_from):
    for day in (8, 13, 15, 19):
        data = world(date(2027, 1, day), lost if day >= lost_from else ())
        warnings = night(tmp_path, day, data)
        assert set(outcomes(tmp_path).values()) <= {FIFTH.isoformat()}, "graded over six sessions"
    # held only while nothing vouches for the day: no close of most tickers and no forecast of it
    held = lost != ("SPY",) and lost_from == 13
    assert outcomes(tmp_path) == ({} if held else everyone(FIFTH))
    assert len(doubted(warnings)) == int(held)
    # the source gives the day back: the grades that waited are written, on the right day
    assert doubted(night(tmp_path, 20, world(date(2027, 1, 20)))) == []
    assert outcomes(tmp_path) == everyone(FIFTH)


def test_a_lost_outcome_day_is_waited_for(tmp_path):
    for day in (8, 13, 15, 19):
        night(tmp_path, day, world(date(2027, 1, day), ("SPY",), day=FIFTH))
    assert outcomes(tmp_path) == everyone(FIFTH, but=("SPY",))     # SPY has no close to grade with
    night(tmp_path, 20, world(date(2027, 1, 20)))
    assert outcomes(tmp_path) == everyone(FIFTH)


# ---- a day the exchange was closed --------------------------------------------------------

@pytest.mark.parametrize("stray", [(), ("BBB",)], ids=["no bar", "a stray bar of one ticker"])
def test_an_untyped_closure_holds_the_grades_until_it_is_typed(tmp_path, stray):
    lost = tuple(t for t in NAMES if t not in stray)
    for day in (8, 12, 15, 19):
        warnings = night(tmp_path, day, world(date(2027, 1, day), lost))
        assert outcomes(tmp_path) == {}
    assert len(doubted(warnings)) == 1
    calendar = tmp_path / "root" / "config" / "calendar.csv"
    with calendar.open("a", encoding="utf-8", newline="") as f:
        f.write(f"{LOST.isoformat()},HOLIDAY,Day of mourning,https://www.nyse.com/\n")
    assert doubted(night(tmp_path, 20, world(date(2027, 1, 20), lost))) == []
    assert outcomes(tmp_path) == everyone(AFTER)       # 11, 12, 14, 15 and 19 January


@pytest.mark.parametrize("stray", [(), ("BBB",)], ids=["no bar", "a stray bar of one ticker"])
def test_a_day_that_no_series_ever_gets_back_was_a_closure(tmp_path, stray):
    lost = tuple(t for t in NAMES if t not in stray)
    later = [d.date() for d in DAYS if d.date() > LOST]
    assert build_mod.SILENT_SESSIONS == 21
    for day in (MADE, date(2027, 1, 12), FIFTH, later[19]):
        assert len(doubted(night(tmp_path, day, world(day, lost)))) == (day > LOST)
        assert outcomes(tmp_path) == {}
    warnings = night(tmp_path, later[20], world(later[20], lost))
    # one series with a bar leaves the day in doubt: it may be the only one that has it back
    assert outcomes(tmp_path) == ({} if stray else everyone(AFTER))
    assert len(doubted(warnings)) == len(stray)
    # once grades were counted without the day it stays out, also when stray bars turn up later
    if not stray:
        spy = world(later[21], lost)["SPY"]
        sessions, doubt = build_mod.market_sessions(spy, [FULL["AAA"]], tmp_path / "root")
        assert sessions[-1] == later[21] and LOST not in sessions and doubt is None


def test_a_stray_bar_of_the_benchmark_on_a_typed_holiday_is_no_session(tmp_path):
    made, fifth = date(2027, 1, 12), date(2027, 1, 20)     # 13, 14, 15, 19 and 20 January
    for day in (12, 19, 20):
        data = world(date(2027, 1, day))
        if day > KING.day:
            data["SPY"] = pd.concat([data["SPY"], pd.Series({pd.Timestamp(KING): 100.0})]).sort_index()
        warnings = night(tmp_path, day, data)
    assert outcomes(tmp_path, made) == everyone(fifth) and doubted(warnings, KING) == []


# ---- the scoring grid and a look already passed -------------------------------------------

def weekly_block(tmp_path, lost=None, missed=False):
    """The 5-session block of the scorecard 14 months after the first forecast, with every series
    lacking the day `lost`. One forecast was logged and graded per session, except on `lost` when
    its night was `missed`. On the scored dates
    (every fifth) the baseline's score is worse than the model's by 0.1 and 0.3 in turn, on the
    sessions between them by 0.1 and -0.1 in turn."""
    end = date(2028, 2, 28)
    sessions = [d.date() for d in DAYS if date(2026, 12, 28) <= d.date() <= end]
    root = tb.make_root(tmp_path)
    logged, graded = {}, {}
    for i, d in enumerate(sessions[:-5]):
        if missed and d == lost:
            continue
        month = d.isoformat()[:7]
        logged.setdefault(month, []).append(tb.log_row(d.isoformat(), horizon=5))
        gain = (0.1, 0.3)[i // 5 % 2] if i % 5 == 0 else (0.1, -0.1)[i // 5 % 2]
        graded.setdefault(month, []).append(
            {"date": d.isoformat(), "ticker": "AAA", "horizon": 5,
             "outcome_date": sessions[i + 5].isoformat(), "realized": 0.0, "hit68": 1, "hit95": 1,
             "base_hit68": 1, "base_hit95": 1, "is95": 0.2, "base_is95": round(0.2 + gain, 6)})
    for month in logged:
        append_csv_rows(month_file(root, "log", month), LOG_COLUMNS, logged[month])
        append_csv_rows(month_file(root, "grades", month), GRADE_COLUMNS, graded[month])
    data = world(end, NAMES if lost else (), day=lost or LOST)
    shared = build_mod.prepare_shared("public", tb.make_cache(tmp_path), root,
                                      tb.Fake(data).fetchers(), set(),
                                      datetime(2028, 2, 28, 22, 15, tzinfo=tb.NY))
    assert shared.as_of == end
    return shared.scorecard["horizons"]["5"]


@pytest.mark.parametrize("missed", [False, True], ids=["logged", "its night was missed"])
def test_a_look_already_passed_does_not_change_when_an_old_day_is_lost(tmp_path, missed):
    full = weekly_block(tmp_path / "full")
    assert full["look"]["date"] == "2027-12-28" and full["verdict"] == VERDICT_BETTER
    lost = weekly_block(tmp_path / "lost", lost=date(2027, 11, 3), missed=missed)
    assert lost["verdict"] == full["verdict"] and lost["look"] == full["look"]


# ---- market_sessions on its own -----------------------------------------------------------

def dated(*days):
    return pd.Series(1.0, index=pd.DatetimeIndex(days), name="close")


def own(series):
    return [d.date() for d in series.index]


def test_the_calendar_and_most_of_the_prices_settle_a_day(tmp_path):
    root = tb.make_root(tmp_path)
    spy = dated("2027-01-11", "2027-01-12", "2027-01-14")
    has, lacks = dated("2027-01-12", "2027-01-13", "2027-01-14"), dated("2027-01-12", "2027-01-14")
    settled = ([*own(spy)[:2], LOST, own(spy)[2]], None)
    in_doubt = (own(spy)[:2], LOST)
    assert build_mod.market_sessions(spy, [has, None], root) == settled
    assert build_mod.market_sessions(spy, [has, has, lacks], root) == settled
    assert build_mod.market_sessions(spy, [has, lacks], root) == in_doubt        # half is not most
    assert build_mod.market_sessions(spy, [], root) == in_doubt
    # a series that ends before the day or starts after it says nothing about it
    ended, started = dated("2027-01-11", "2027-01-12"), dated("2027-01-14")
    assert build_mod.market_sessions(spy, [has, ended, ended, started, started], root) == settled
    # a forecast logged for the day was made from its closes
    append_csv_rows(month_file(root, "log", "2027-01"), LOG_COLUMNS, [tb.log_row("2027-01-13")])
    assert len(read_log(root)) == 1
    assert build_mod.market_sessions(spy, [], root) == settled


def test_a_day_keeps_the_place_it_had_in_the_grades(tmp_path):
    """The 13th was a closure nobody typed, settled long ago; the 14th traded, but its night was
    missed, so only grades speak for it. Then SPY loses the 14th, or gets nothing for either."""
    root = tb.make_root(tmp_path)
    true = [d.date() for d in DAYS if d.date() != LOST and MADE <= d.date() <= date(2027, 2, 16)]
    earlier = [d.date() for d in DAYS if d.date() < MADE][-6:]
    days = earlier + true
    append_csv_rows(month_file(root, "grades", "2027-01"), GRADE_COLUMNS, [
        {**dict.fromkeys(GRADE_COLUMNS, 0), "date": d.isoformat(), "ticker": "AAA", "horizon": 5,
         "outcome_date": days[i + 5].isoformat()} for i, d in enumerate(days[:7])])
    spy = pd.Series(1.0, index=pd.DatetimeIndex(days))
    lost = spy.drop(pd.Timestamp("2027-01-14"))
    stray = pd.concat([spy, pd.Series({pd.Timestamp(LOST): 1.0})]).sort_index()
    for closes in (spy, lost):
        for others in ([spy] * 3, [lost] * 3, [stray] * 3, []):
            assert build_mod.market_sessions(closes, others, root) == (days, None)


def test_a_typed_holiday_that_most_series_traded_on_is_in_doubt(tmp_path):
    root = tb.make_root(tmp_path)
    traded = dated("2027-01-15", "2027-01-18", "2027-01-19")
    closed = dated("2027-01-15", "2027-01-19")
    assert build_mod.market_sessions(traded, [traded, traded, closed], root) == ([FIFTH], KING)
    assert build_mod.market_sessions(traded, [traded, closed], root) == ([FIFTH, AFTER], None)
    assert build_mod.market_sessions(closed, [traded, traded], root) == ([FIFTH, AFTER], None)
    # a weekend is never a session, whatever the series say
    saturday = dated("2027-01-15", "2027-01-16", "2027-01-19")
    assert build_mod.market_sessions(saturday, [saturday], root) == ([FIFTH, AFTER], None)


def test_outside_the_typed_years_the_sessions_are_the_benchmarks_own_dates(tmp_path):
    root = tb.make_root(tmp_path)
    first, last = min(HOLIDAYS), max(HOLIDAYS)
    assert first == date(2026, 12, 25)
    other = pd.Series(1.0, index=pd.bdate_range("2026-12-14", "2029-01-31"))
    before = dated("2026-12-21", "2026-12-23", "2026-12-24")       # the 22nd is before the first row
    assert build_mod.market_sessions(before, [other], root) == (own(before), None)
    after = dated(f"{last.year + 1}-01-02", f"{last.year + 1}-01-04")
    assert build_mod.market_sessions(after, [other], root) == (own(after), None)


@pytest.mark.parametrize("text", ["not,a,calendar\n", "date,kind,label,source\n"],
                         ids=["unreadable", "no holidays"])
def test_without_typed_holidays_the_sessions_are_the_benchmarks_own_dates(tmp_path, text):
    root = tb.make_root(tmp_path)
    (root / "config" / "calendar.csv").write_text(text, encoding="utf-8")
    spy = dated("2027-01-12", "2027-01-14")
    other = dated("2027-01-12", "2027-01-13", "2027-01-14")
    assert build_mod.market_sessions(spy, [other], root) == (own(spy), None)
