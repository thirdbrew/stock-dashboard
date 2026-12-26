"""Tests for the dividend and split lists when the price-history request behind them fails.

A stand-in ticker hands on what yfinance 1.9.0 does. It raises nothing for a failed request: the
lists are empty, as they are for a fund that never paid or split, and only the missing date index
tells the two apart. The library itself does not run here. Its version is not pinned and the
nightly job runs the tests before it logs the forecasts, so a test that leaned on the inside of
the library could cost a night's rows. The fund and all its figures are made up.
"""

import datetime as dt

import pandas as pd
import pytest

import weekly
from core.data.fundamentals import fetch_fundamentals, load_fundamentals

T = "ZZFND"
NY = "America/New_York"
TODAY = dt.date.today()


def _day(back):
    return (TODAY - dt.timedelta(days=back)).isoformat()


PAID, SPLIT = [_day(310), _day(220), _day(130), _day(40)], _day(90)      # four payments of 0.50


class Fund:
    """The library's ticker for a fund that paid and split, with every request answered."""
    info = {"totalAssets": 5e9, "netExpenseRatio": 0.1}
    calendar = {}
    dividends = pd.Series(0.5, index=pd.DatetimeIndex(PAID, tz=NY))
    splits = pd.Series(2.0, index=pd.DatetimeIndex([SPLIT], tz=NY))

    def __init__(self, symbol):
        assert symbol == T


class FailedFund(Fund):
    """The same fund when the price-history request timed out or gave an error page."""
    dividends = splits = pd.Series()


class NeverPaidFund(Fund):
    dividends = splits = pd.Series(dtype=object, index=pd.DatetimeIndex([], tz=NY))


def _week(tmp_path, ticker):
    u = tmp_path / "universe.csv"
    u.write_text(f"ticker,name,kind\n{T},Made-up Fund,etf\n", encoding="utf-8")
    weekly.main(["--cache", str(tmp_path / "cache"), "--universe", str(u)],
                fetch=lambda t, kind: fetch_fundamentals(t, kind, ticker_factory=ticker),
                refresh=lambda path, blocked=(): True, env={}, sleep=lambda s: None)
    return load_fundamentals(T, tmp_path / "cache")


@pytest.mark.parametrize("second", [Fund, FailedFund])
def test_the_weekly_job_keeps_the_dates_when_the_request_fails(tmp_path, second):
    first = _week(tmp_path, Fund)
    assert first["errors"] == {} and first["extra"]["dividends_12m"] == 2.0
    extra = _week(tmp_path, second)["extra"]
    assert extra["ex_dividends"] == PAID
    assert extra["splits"] == [{"date": SPLIT, "ratio": 2.0}]
    # n/a on the page, not 0.00%
    assert extra["dividends_12m"] == (None if second is FailedFund else 2.0)


def test_a_failed_request_is_none_with_an_error():
    rec = fetch_fundamentals(T, "etf", ticker_factory=FailedFund)
    ex = rec["extra"]
    assert ex["dividends_12m"] is None and ex["ex_dividends"] is None and ex["splits"] is None
    assert set(rec["errors"]) == {"dividends", "splits"}


def test_a_fund_that_never_paid_or_split_has_a_real_zero():
    rec = fetch_fundamentals(T, "etf", ticker_factory=NeverPaidFund)
    ex = rec["extra"]
    assert ex["dividends_12m"] == 0.0 and ex["ex_dividends"] == [] and ex["splits"] == []
    assert rec["errors"] == {}
