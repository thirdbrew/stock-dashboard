"""Tests for the days on which a cached company record and the price history are on different share
counts, because a stock split lies between the two fetches. Offline; made-up names and prices only
(the built site comes from tests/test_build.py).
"""

import copy
from datetime import date, datetime

import pandas as pd
import pytest

import test_build as tb
from core.data.basis import mixed, price_marks, restated
from core.data.cache import write_json

THU, FRI, SAT, MON = date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7)
RECORD = ("cache", "fundamentals", "AAA.json")
INSIDE = "Inside range -- no confident call"


def history(end, ratio=1.0, split=None, rows=slice(None), listed=True):
    """AAA's closes up to `end`; those in `rows` (a slice of dates) are on `ratio` new shares for one
    old. `split` is the day of that split, listed with the closes unless `listed` is False."""
    s = tb.world(end)["AAA"]
    s.loc[rows] /= ratio
    if split is not None and listed:
        s.attrs["splits"] = {split.isoformat(): ratio}
    return s


def marks(closes, fetched):
    """The price_marks of a record fetched on the day `fetched`, when the source gives `closes`."""
    frame = pd.DataFrame({"Close": closes, "Stock Splits": 0.0})
    got = price_marks(frame, fetched)
    return got | {"splits": dict(closes.attrs.get("splits", {}))}


def record(fetched, ratio=1.0, split=None, closes=None):
    """AAA's record as the weekly run reads it on the day `fetched`; `ratio` as in history()."""
    rec = tb.stock_record() | {"fetched": fetched.isoformat()}
    for case in ("base", "bull", "bear"):
        rec[case].update(per_share=rec[case]["per_share"] / ratio, shares=10.0 * ratio)
    listed = [] if split is None else [{"date": split.isoformat(), "ratio": ratio}]
    rec["extra"].update(dividends_12m=2.0 / ratio, shares=10.0 * ratio, shares_all=10.0 * ratio,
                        ex_dividends=[], splits=listed, earnings_dates=[])
    rec["price_marks"] = marks(history(FRI, ratio, split) if closes is None else closes, fetched)
    return rec


BEFORE = date(2026, 11, 28)             # the weekly run before the split


def shown(base, rec, closes, mode="public"):
    """AAA's panels and its row of data/market.json, built from this record and this history."""
    end = closes.index[-1].date()
    write_json(base.joinpath(*RECORD), rec)
    data = tb.world(end) | {"AAA": closes}
    code, out, *_ = tb.go(base, mode=mode, fake=tb.Fake(data), tickers=["AAA"], cache=base / "cache",
                          clock=tb.SeqClock(datetime(end.year, end.month, end.day, 22, 15, tzinfo=tb.NY)))
    assert code == 0
    assert tb.load(base.joinpath(*RECORD)) == rec               # the file is only ever read
    market = tb.load(out / "data" / "market.json")
    return tb.load(out / "data" / "tickers" / "AAA.json")["panels"], market


def same_as_without_a_split(base, rec, closes):
    end = closes.index[-1].date()
    plain, _ = shown(base / "plain", record(BEFORE), history(end))
    got, market = shown(base / "split", rec, closes)
    assert plain["fair_value"]["verdict"] == INSIDE and got["fair_value"]["verdict"] == INSIDE
    for key in ("vs_base", "position_in_range", "bear_pct", "bull_pct", "implied_growth"):
        assert got["fair_value"][key] == pytest.approx(plain["fair_value"][key], abs=1e-4), key
    assert got["compare"]["yield"] == pytest.approx(plain["compare"]["yield"])
    row = dict(zip(market["fields"], market["rows"][0]))
    assert row["fv_range"] == "inside" and row["yield"] == got["compare"]["yield"]


# ---- the closes are past the split, the record is not --------------------------------------

@pytest.mark.parametrize("ratio", [10.0, 1.5, 2.5, 4 / 3, 50.0, 0.1, 1 / 15])
@pytest.mark.parametrize("end", [FRI, MON], ids=["night-of-the-split", "night-after"])
def test_a_split_does_not_change_the_fair_value_or_the_yield(tmp_path, ratio, end):
    same_as_without_a_split(tmp_path, record(BEFORE), history(end, ratio, FRI))


def test_a_split_does_not_change_the_company_value(tmp_path):
    for i, closes in enumerate((history(FRI), history(FRI, 10.0, FRI))):
        _, market = shown(tmp_path / str(i), record(BEFORE), closes, mode="local")
        assert market["local"]["value"] == [pytest.approx(10.0 * tb.last_close("AAA"))]


def test_closes_restated_the_evening_before_the_split(tmp_path):
    """The source lists Friday's split, and restates every close, before Friday has a close."""
    same_as_without_a_split(tmp_path, record(BEFORE), history(THU, 10.0, FRI))


def test_old_closes_that_are_restated_later_than_the_newest(tmp_path):
    """The source has only the closes since the split on the new shares."""
    same_as_without_a_split(tmp_path, record(BEFORE), history(MON, 10.0, FRI, rows=slice("2026-12-04", None)))


@pytest.mark.parametrize("first_new", ["2026-12-03", "2026-12-07"], ids=["a-day-early", "a-day-late"])
def test_old_closes_that_jump_beside_the_day_of_the_split(tmp_path, first_new):
    same_as_without_a_split(tmp_path, record(BEFORE), history(MON, 2.5, FRI, rows=slice(first_new, None)))


def test_two_splits_since_the_record(tmp_path):
    closes = history(MON, 6.0)
    closes.attrs["splits"] = {"2026-12-01": 2.0, "2026-12-04": 3.0}
    same_as_without_a_split(tmp_path, record(BEFORE), closes)


# ---- the record is past the split ----------------------------------------------------------

def test_a_record_that_already_knows_the_split_is_left_as_it_is(tmp_path):
    rec = record(SAT, 10.0, FRI)
    closes = history(MON, 10.0, FRI)
    assert restated(rec, closes) is rec
    same_as_without_a_split(tmp_path, rec, closes)


@pytest.mark.parametrize("closes", [history(FRI, 10.0, THU), history(FRI, 10.0, THU, listed=False),
                                    history(FRI, listed=False), history(FRI, 10.0, THU, slice("2026-12-03", None)),
                                    history(date(2026, 12, 2))],
                         ids=["restated", "listed-in-the-record-only", "back-on-the-old-shares", "half-back",
                              "cached-from-before-the-split"])
def test_a_history_that_goes_back_takes_the_figures_with_it(tmp_path, closes):
    """A 10-for-1 split on Thursday and a weekly run on Saturday."""
    same_as_without_a_split(tmp_path, record(SAT, 10.0, THU), closes)


def test_a_history_that_goes_back_up_to_the_day_of_the_split_only(tmp_path):
    """Thursday's split; the source has all closes to Friday on the old shares again, not Monday's."""
    same_as_without_a_split(tmp_path, record(SAT, 10.0, THU),
                            history(MON, 10.0, THU, rows=slice("2026-12-07", None)))


def test_a_record_read_while_the_old_closes_were_late_against_a_cached_history(tmp_path):
    """The record saw Friday's split in the newest close only; the cached closes end on Thursday."""
    rec = record(SAT, 10.0, closes=history(FRI, 10.0, FRI, rows=slice("2026-12-04", None)))
    same_as_without_a_split(tmp_path, rec, history(THU))
    assert restated(rec, history(MON, 10.0, FRI)) is rec                # and the restated ones later


# ---- no split of shares --------------------------------------------------------------------

@pytest.mark.parametrize("ratio", [1.005, 1.2, 1.5, 2.0, 10.0])
def test_closes_restated_without_a_listed_split_leave_the_record_as_it_is(ratio):
    """A cash distribution restates the closes; the company's figures per share stay."""
    rec = record(BEFORE)
    assert restated(rec, history(FRI, ratio)) is rec


def test_a_cash_distribution_beside_a_small_listed_split_is_not_taken_for_it():
    rec, closes = record(BEFORE), history(FRI, 1.5)
    closes.attrs["splits"] = {FRI.isoformat(): 1.061}
    assert restated(rec, closes) is rec


def test_a_cash_distribution_soon_after_a_split_of_the_same_size_is_not_taken_for_it():
    """A 2-for-1 split on Thursday that the record knows, then half the price paid out in cash."""
    rec = record(SAT, 2.0, THU)
    closes = history(MON, 4.0)
    closes.attrs["splits"] = {THU.isoformat(): 2.0}
    assert restated(rec, closes) is rec


@pytest.mark.parametrize("ratio", [1.281, 1.532, 2.084, 25 / 12])
def test_a_spin_off_changes_the_dividends_and_not_the_share_count(ratio):
    """The source lists a spin-off as a split at the price ratio and restates the closes and the
    dividends; the number of shares, and with it the value per share, stays."""
    got = restated(record(BEFORE), history(FRI, ratio, FRI))
    assert got["base"]["per_share"] == 100.0
    assert got["extra"]["dividends_12m"] == pytest.approx(2.0 / ratio)
    assert got["base"]["shares"] == got["extra"]["shares"] == got["extra"]["shares_all"] == 10.0


@pytest.mark.parametrize("last_wrong", ["2026-10-30", "2026-12-03"])
def test_a_faulty_night_without_a_split_changes_nothing(tmp_path, last_wrong):
    same_as_without_a_split(tmp_path, record(BEFORE), history(FRI, 1 / 15, rows=slice(None, last_wrong)))


def test_a_listed_split_that_the_closes_do_not_show_changes_nothing():
    """Listed, but the source has restated nothing yet and the newest close is from before it."""
    rec, closes = record(BEFORE), history(THU)
    closes.attrs["splits"] = {FRI.isoformat(): 10.0}
    assert restated(rec, closes) is rec


# ---- nothing to go by ----------------------------------------------------------------------

@pytest.mark.parametrize("kept", [None, {}, [], "x", {"closes": None}, {"closes": {"2026-11-27": None}},
                                  {"closes": {"1999-01-04": 5.0}, "splits": 1}, {"closes": {"soon": 5.0}}])
def test_a_record_without_usable_marks_is_read_as_it_is(kept):
    rec = record(BEFORE) | {"price_marks": kept}
    assert restated(rec, history(FRI, 10.0, FRI)) is rec
    assert not mixed(record(SAT, 10.0, FRI), rec)


def test_a_missing_record_or_history():
    assert restated(None, history(FRI)) is None
    rec = record(BEFORE)
    assert restated(rec, None) is rec and restated(rec, history(FRI).iloc[:0]) is rec


def test_odd_blocks_do_not_raise():
    rec = record(BEFORE) | {"base": None, "bull": "x", "extra": None}
    assert restated("x", history(FRI)) == "x"
    got = restated(rec, history(FRI, 10.0, FRI))
    assert got["base"] is None and got["bear"]["per_share"] == pytest.approx(5.0)
    assert not mixed(rec, rec)


def test_the_record_given_is_never_changed():
    rec = record(BEFORE)
    before = copy.deepcopy(rec)
    assert restated(rec, history(FRI, 10.0, FRI)) != rec
    assert rec == before


# ---- the marks -----------------------------------------------------------------------------

def test_price_marks_are_a_year_of_weeks_and_the_last_five_days():
    frame = pd.DataFrame({"Close": history(FRI), "Stock Splits": 0.0})
    frame.loc["2026-12-04", "Stock Splits"] = 10.0
    frame.index = frame.index.tz_localize("America/New_York")
    got = price_marks(frame, FRI)
    kept = got["closes"]
    assert got["splits"] == {"2026-12-04": 10.0} and got["newest"] == {"2026-12-04": tb.last_close("AAA")}
    assert price_marks(frame, SAT)["newest"] == {}
    assert max(kept) == "2026-12-03"                        # Friday's session may still be open
    assert list(kept) == sorted(kept) and 52 <= len(kept) <= 57
    assert {"2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"} <= set(kept)
    assert all(v == frame["Close"][pd.Timestamp(d, tz="America/New_York")] for d, v in kept.items())
    assert price_marks(frame.iloc[:0], FRI) is None


def test_a_failed_price_request_gives_no_marks():
    assert price_marks(pd.DataFrame({"Close": pd.Series(dtype=float)}), FRI) is None


# ---- a source half way through a split -----------------------------------------------------

def halfway(closes, count_ratio):
    """Saturday's record when the source has the share count on `count_ratio` new shares for one old."""
    return record(SAT, count_ratio, closes=closes)


NEWEST_ONLY = slice("2026-12-03", None)


@pytest.mark.parametrize("closes, count_ratio", [
    (history(FRI, 10.0, FRI), 1.0), (history(FRI, 0.1, FRI), 1.0), (history(FRI, 1.25, FRI), 1.0),
    (history(FRI, 10.0, THU, rows=NEWEST_ONLY), 1.0), (history(FRI, 10.0, listed=False), 1.0),
    (history(FRI), 10.0)],
    ids=["count-late", "count-late-reverse-split", "count-late-5-for-4", "count-late-old-closes-late",
         "count-late-no-split-listed", "closes-late"])
def test_a_record_from_half_way_through_a_split_is_known(closes, count_ratio):
    assert mixed(halfway(closes, count_ratio), record(BEFORE))


def test_a_record_from_half_way_through_a_split_is_known_after_a_month_without_a_fetch():
    old = record(date(2026, 11, 7), closes=history(date(2026, 11, 6)))
    assert mixed(halfway(history(FRI, 10.0, FRI), 1.0), old)


@pytest.mark.parametrize("new", [
    record(SAT), record(SAT, 10.0, FRI), record(SAT, 1.25, FRI),
    halfway(history(FRI, 10.0, THU, rows=NEWEST_ONLY), 10.0),
    halfway(history(FRI, 1.281, FRI), 1.0), halfway(history(FRI, 2.084, FRI), 1.0)],
    ids=["no-split", "split", "5-for-4", "split-old-closes-late", "spin-off", "large-spin-off"])
def test_a_record_that_agrees_with_itself_is_not_mixed(new):
    assert not mixed(new, record(BEFORE))


def on_the_day(closes, count_ratio, split=FRI):
    """A record fetched on Friday, the day of the split, while its session is open."""
    return record(split, count_ratio, closes=closes)


def test_a_share_count_that_was_late_on_the_day_of_the_split_is_taken_later():
    first = on_the_day(history(FRI, 10.0, FRI), 1.0)
    for day in (date(2026, 12, 11), date(2026, 12, 18)):
        assert not mixed(record(day, 10.0, closes=history(MON, 10.0, FRI)), first)


@pytest.mark.parametrize("ratio", [10.0, 1.25])
def test_figures_on_the_new_shares_before_the_older_closes_are(tmp_path, ratio):
    """Read on the day of the split: new share count, older closes not restated yet."""
    rec = on_the_day(history(FRI, ratio, FRI, rows=slice("2026-12-04", None)), ratio)
    assert rec["price_marks"]["closes"]["2026-12-03"] == tb.last_close("AAA", THU)
    assert restated(rec, history(MON, ratio, FRI)) is rec
    same_as_without_a_split(tmp_path, rec, history(MON, ratio, FRI, rows=slice("2026-12-04", None)))


def test_an_earlier_split_does_not_excuse_a_late_share_count():
    old = record(BEFORE)
    old["price_marks"]["splits"] = {"2026-10-01": 0.1}
    closes = history(FRI, 0.1, THU)
    closes.attrs["splits"]["2026-10-01"] = 0.1
    assert mixed(halfway(closes, 1.0), old)


def test_a_five_for_four_split_in_the_share_count_only_is_known():
    closes = history(FRI)
    closes.attrs["splits"] = {MON.isoformat(): 1.25}                    # listed ahead of the day
    assert mixed(halfway(closes, 1.25), record(BEFORE))


def test_closes_that_went_back_and_lost_the_listing_are_not_taken():
    back = record(date(2026, 12, 18), closes=history(date(2026, 12, 17)))
    assert mixed(back, record(SAT, 10.0, THU))


def test_a_fall_in_price_on_the_day_of_a_known_split_is_no_second_split():
    """A 5-for-4 split on Friday that the record knows, and a loss of a fifth on the Monday."""
    closes = history(MON, 1.25, FRI)
    closes.iloc[-1] *= 0.8
    rec = on_the_day(history(FRI, 1.25, FRI), 1.25)
    assert restated(rec, closes) is rec


def test_a_share_count_that_catches_up_is_taken():
    """The first record of a company, from half way through a split, does not keep the right one out."""
    closes = history(FRI, 10.0, THU)
    first, right = halfway(closes, 1.0), record(date(2026, 12, 12), 10.0, closes=closes)
    assert not mixed(right, first)
    back = halfway(history(FRI, listed=False), 10.0)       # now the closes go back and the count does not
    back["price_marks"]["splits"] = {THU.isoformat(): 10.0}
    assert mixed(back | {"fetched": "2026-12-19"}, right)


def test_a_jump_in_the_share_count_is_believed_in_the_end():
    """A company can issue that many shares; without a listed split it is believed after ten days."""
    old, new = record(BEFORE), record(SAT)
    for block, key in (("base", "shares"), ("extra", "shares"), ("extra", "shares_all")):
        new[block][key] = 25.0
    assert mixed(new, old)
    assert not mixed(new | {"fetched": "2026-12-12"}, old)
    new["price_marks"]["splits"] = {"2026-12-04": 2.5}
    listed = new | {"fetched": "2026-12-12"}
    assert mixed(listed, old) and not mixed(listed | {"fetched": "2027-01-09"}, old)


@pytest.mark.parametrize("fetched", [None, "soon", "2099-01-01"])
def test_an_old_record_with_an_unusable_date_stops_nothing_but_a_listed_split(fetched):
    old = record(BEFORE) | {"fetched": fetched}
    assert mixed(halfway(history(FRI, 10.0, FRI), 1.0), old)
    assert not mixed(halfway(history(FRI, 10.0, listed=False), 1.0), old)


def test_an_old_record_from_before_the_marks_is_compared_by_the_dates():
    old = record(BEFORE)
    del old["price_marks"]
    assert mixed(halfway(history(FRI, 10.0, FRI), 1.0), old)            # the share count is late
    assert mixed(halfway(history(FRI), 10.0), old)                      # the closes are late
    assert not mixed(record(SAT, 10.0, FRI), old) and not mixed(record(SAT), old)
    assert not mixed(halfway(history(FRI, 10.0, FRI), 1.0), old | {"fetched": "soon"})


def test_closes_that_catch_up_with_the_split_are_taken():
    """A company's first record had the new share count and the closes, up to the split and after it,
    still on the old shares."""
    first = halfway(history(FRI, listed=False), 10.0)
    first["price_marks"]["splits"] = {THU.isoformat(): 10.0}
    right = record(date(2026, 12, 12), 10.0, closes=history(date(2026, 12, 11), 10.0, THU))
    assert not mixed(right, first)
    assert restated(first, history(MON, 10.0, THU)) is first            # its share count was right


@pytest.mark.parametrize("ratio, count_ratio", [(10.0, 10.0), (10.0, 1.0), (1.281, 1.0)])
def test_closes_that_went_back_are_not_taken(ratio, count_ratio):
    old = record(SAT, count_ratio, closes=history(FRI, ratio, THU))
    back = record(date(2026, 12, 12), count_ratio, closes=history(date(2026, 12, 11)))
    back["price_marks"]["splits"] = {THU.isoformat(): ratio}
    assert mixed(back, old)
