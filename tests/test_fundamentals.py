import datetime as dt
import io
import json

import pandas as pd
import pytest

from core.data import fundamentals as fnd

TODAY = dt.date.today()
RECORD_KEYS = {"ticker", "kind", "fetched", "fund_ticker", "fx", "fin_ccy", "base", "bull", "bear",
               "meta", "roic", "piotroski", "leverage", "errors", "extra"}
EXTRA_KEYS = {"dividends_12m", "expense_ratio_pct", "total_assets", "shares", "shares_all",
              "next_earnings", "ex_dividend",
              "last_split", "ex_dividends", "splits", "earnings_dates"}


def _ts(d):
    return (pd.Timestamp(d) + pd.Timedelta(hours=16)).tz_localize("America/New_York")


class FakeTicker:
    def __init__(self, symbol, calendar_raises=False, info=None):
        self.symbol = symbol
        self.calendar_raises = calendar_raises
        self._info = info if info is not None else {}

    @property
    def info(self):
        return self._info

    @property
    def calendar(self):
        if self.calendar_raises:
            raise RuntimeError("calendar down")
        nxt = TODAY + dt.timedelta(days=30)
        return {"Earnings Date": [TODAY - dt.timedelta(days=60), nxt],
                "Ex-Dividend Date": TODAY + dt.timedelta(days=10)}

    @property
    def dividends(self):
        idx = pd.DatetimeIndex([TODAY - dt.timedelta(days=400), TODAY - dt.timedelta(days=300),
                                TODAY - dt.timedelta(days=100)]).tz_localize("America/New_York")
        return pd.Series([9.0, 0.5, 0.25], index=idx)

    @property
    def splits(self):
        idx = pd.DatetimeIndex(["2019-03-04", "2023-05-15"])
        return pd.Series([3.0, 2.0], index=idx)

    def get_earnings_dates(self, limit=12):
        idx = pd.DatetimeIndex([_ts(TODAY - dt.timedelta(days=200)),
                                _ts(TODAY + dt.timedelta(days=30))])
        return pd.DataFrame({"EPS Estimate": [1.0, 1.1]}, index=idx)


GATHERED = {"ticker": "AAA", "date": TODAY.isoformat(), "price": 10.0, "closes": [1.0, 2.0],
            "base": {"fv": 12.0}, "bull": {"fv": 15.0}, "bear": {"fv": 8.0}, "meta": {"m": 1},
            "roic": {"r": 0.1}, "piotroski": (7, ["a"]), "leverage": {"l": 1.0},
            "short_interest": {"enabled": False}, "errors": {"roic": "boom"},
            "fund_ticker": "AAA", "fx": 1.0, "fin_ccy": "USD"}


class Calls(list):
    """The (ticker, use_short_interest) pairs gather was called with; .kwargs holds the rest."""

    def __init__(self):
        super().__init__()
        self.kwargs = []


@pytest.fixture
def fake_yf(monkeypatch):
    calls = Calls()
    seen = calls.kwargs

    def gather(t, use_short_interest=True, _si_cache=None, **kw):
        calls.append((t, use_short_interest))
        seen.append(kw)
        return dict(GATHERED, ticker=t)

    monkeypatch.setattr(fnd.fair_value, "gather", gather)
    return calls


def test_stock_record_keys(fake_yf):
    rec = fnd.fetch_fundamentals("aaa", "stock", ticker_factory=FakeTicker)
    assert set(rec) == RECORD_KEYS
    assert set(rec["extra"]) == EXTRA_KEYS
    assert fake_yf == [("AAA", False)]
    back = json.loads(json.dumps(rec, allow_nan=False))
    assert back["piotroski"] == [7, ["a"]] and isinstance(back["piotroski"], list)
    assert "price" not in back and "closes" not in back
    assert back["errors"] == {"roic": "boom"}
    ex = back["extra"]
    assert ex["dividends_12m"] == pytest.approx(0.75)
    assert ex["next_earnings"] == (TODAY + dt.timedelta(days=30)).isoformat()
    assert ex["ex_dividend"] == (TODAY + dt.timedelta(days=10)).isoformat()
    assert ex["last_split"] == {"date": "2023-05-15", "ratio": 2.0}
    assert back["fetched"] == TODAY.isoformat()


def test_etf_skips_dcf(fake_yf):
    f = lambda s: FakeTicker(s, info={"netExpenseRatio": 0.09, "totalAssets": 5e9})  # noqa: E731
    rec = fnd.fetch_fundamentals("SPY", "etf", ticker_factory=f)
    assert set(rec) == {"ticker", "kind", "fetched", "errors", "extra"}
    assert "base" not in rec and fake_yf == []
    assert rec["extra"]["expense_ratio_pct"] == 0.09
    assert rec["extra"]["total_assets"] == 5e9


def test_extra_fields_fail_alone(fake_yf):
    rec = fnd.fetch_fundamentals("AAA", "stock",
                                 ticker_factory=lambda s: FakeTicker(s, calendar_raises=True))
    assert rec["extra"]["next_earnings"] is None and rec["extra"]["ex_dividend"] is None
    assert "calendar" in rec["errors"]
    assert rec["extra"]["dividends_12m"] == pytest.approx(0.75)
    assert rec["extra"]["last_split"]["ratio"] == 2.0


def test_ticker_factory_failure_still_returns_record(fake_yf):
    def boom(s):
        raise RuntimeError("down")

    rec = fnd.fetch_fundamentals("AAA", "etf", ticker_factory=boom)
    assert "ticker" in rec["errors"] and set(rec["extra"]) == EXTRA_KEYS


def test_junk_ticker_refused_before_any_fetch(fake_yf):
    with pytest.raises(ValueError):
        fnd.fetch_fundamentals("../x", "stock", ticker_factory=FakeTicker)
    assert fake_yf == []


def test_load_fundamentals(tmp_path):
    assert fnd.load_fundamentals("AAA", tmp_path) is None
    p = tmp_path / "fundamentals" / "AAA.json"
    p.parent.mkdir()
    p.write_text("not json", encoding="utf-8")
    assert fnd.load_fundamentals("aaa", tmp_path) is None
    p.write_text(json.dumps({"ticker": "AAA", "kind": "stock"}), encoding="utf-8")
    assert fnd.load_fundamentals("aaa", tmp_path)["kind"] == "stock"


def test_the_weekly_path_asks_gather_to_skip_the_price_history(fake_yf):
    fnd.fetch_fundamentals("AAA", "stock", ticker_factory=FakeTicker)
    (kw,) = fake_yf.kwargs
    assert kw["history"] is False and kw["ticker_factory"] is FakeTicker


class RecordingTicker:
    """A Ticker that records every request; nothing here touches a network."""
    requests = []

    def __init__(self, symbol):
        self.symbol = symbol
        RecordingTicker.requests.append(("ticker", symbol))

    def history(self, *a, **k):
        RecordingTicker.requests.append(("history", self.symbol))
        return pd.DataFrame({"Close": [1.0, 2.0]})

    @property
    def info(self):
        return {"financialCurrency": "USD"}

    cashflow = financials = balance_sheet = pd.DataFrame()
    dividends = pd.Series(dtype=float, index=pd.DatetimeIndex([]))    # as the library answers "none"
    splits = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    calendar = {}


def test_the_weekly_path_asks_for_the_price_history_once_for_the_marks(monkeypatch):
    import yfinance
    from core.metrics import fair_value
    monkeypatch.setattr(yfinance, "Ticker", lambda s: pytest.fail("the real source was used"))
    RecordingTicker.requests = []
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=RecordingTicker)
    assert rec["ticker"] == "AAA" and "price" not in rec and "closes" not in rec
    assert [r for r in RecordingTicker.requests if r[0] == "history"] == [("history", "AAA")]
    assert "price_marks" not in rec                 # this history has no dates, and that is no error
    assert not any("history" in str(e) for e in rec["errors"].values())
    assert ("ticker", "AAA") in RecordingTicker.requests          # the factory was used
    # the command line keeps its behaviour: price and two years of history are fetched by default
    RecordingTicker.requests = []
    inputs = fair_value.gather("AAA", use_short_interest=False, ticker_factory=RecordingTicker)
    assert ("history", "AAA") in RecordingTicker.requests
    assert inputs["closes"] == [1.0, 2.0] and inputs["price"] == 2.0


def _d(days):
    return TODAY + dt.timedelta(days=days)


def iso(days):
    return _d(days).isoformat()


class HistTicker(FakeTicker):
    limits = []

    @property
    def dividends(self):
        idx = pd.DatetimeIndex([_d(-2000), _d(-400), _d(-300), _d(-100)]).tz_localize(
            "America/New_York")
        return pd.Series([1.0, 9.0, 0.5, 0.25], index=idx)

    @property
    def splits(self):
        return pd.Series([4.0, 10.0], index=pd.DatetimeIndex([_d(-2500), _d(-900)]))

    def get_earnings_dates(self, limit=12):
        HistTicker.limits.append(limit)
        idx = pd.DatetimeIndex([_ts(_d(-91)), _ts(_d(-91)), _ts(_d(-182)), _ts(_d(40))])
        return pd.DataFrame({"EPS Estimate": [1.0, 1.0, 1.0, 1.0]}, index=idx)


@pytest.fixture(autouse=False)
def hist_reset():
    HistTicker.limits = []
    yield HistTicker


def test_history_fields(fake_yf, hist_reset):
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=HistTicker)
    ex = rec["extra"]
    assert ex["ex_dividends"] == [iso(-400), iso(-300), iso(-100)]   # -2000 is older than 1827 days
    assert ex["dividends_12m"] == pytest.approx(0.75)
    assert ex["splits"] == [{"date": iso(-900), "ratio": 10.0}]       # -2500 is cut
    assert ex["last_split"] == {"date": iso(-900), "ratio": 10.0}
    assert ex["earnings_dates"] == [iso(-182), iso(-91), iso(40)]
    assert HistTicker.limits == [25]
    assert rec["errors"] == {"roic": "boom"}
    assert fnd.HISTORY_KEYS == ("ex_dividends", "splits", "earnings_dates")
    assert fnd.HISTORY_DAYS == 1827 and fnd.EARNINGS_LIMIT == 25
    assert fnd.EXTRA_KEYS[-3:] == fnd.HISTORY_KEYS and len(fnd.EXTRA_KEYS) == 11


def test_etf_makes_no_earnings_request(fake_yf, hist_reset):
    rec = fnd.fetch_fundamentals("ETF1", "etf", ticker_factory=HistTicker)
    assert rec["extra"]["earnings_dates"] == []
    assert HistTicker.limits == []
    assert "earnings_dates" not in rec["errors"]


def test_dividends_failure_nulls_both_dividend_fields(fake_yf, hist_reset):
    class T(HistTicker):
        @property
        def dividends(self):
            raise RuntimeError("div down")

    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=T)
    ex = rec["extra"]
    assert ex["dividends_12m"] is None and ex["ex_dividends"] is None
    assert "dividends" in rec["errors"]
    assert ex["splits"] == [{"date": iso(-900), "ratio": 10.0}]


def test_splits_failure(fake_yf, hist_reset):
    class T(HistTicker):
        @property
        def splits(self):
            raise RuntimeError("splits down")

    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=T)
    assert rec["extra"]["splits"] is None and rec["extra"]["last_split"] is None
    assert "splits" in rec["errors"]
    assert rec["extra"]["ex_dividends"] == [iso(-400), iso(-300), iso(-100)]


@pytest.mark.parametrize("how", ["raise", "none", "empty"])
def test_earnings_failure_is_none_with_error(fake_yf, hist_reset, how):
    class T(HistTicker):
        def get_earnings_dates(self, limit=12):
            if how == "raise":
                raise RuntimeError("earnings down")
            return None if how == "none" else pd.DataFrame()

    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=T)
    ex = rec["extra"]
    assert ex["earnings_dates"] is None
    assert "earnings_dates" in rec["errors"]
    assert ex["ex_dividends"] == [iso(-400), iso(-300), iso(-100)]
    assert ex["dividends_12m"] == pytest.approx(0.75)
    assert ex["splits"] == [{"date": iso(-900), "ratio": 10.0}]
    assert ex["last_split"] == {"date": iso(-900), "ratio": 10.0}


def _earn(index):
    class T(HistTicker):
        def get_earnings_dates(self, limit=12):
            return pd.DataFrame({"EPS Estimate": [1.0] * len(index)}, index=index)
    return T


def test_earnings_index_tz_naive_keeps_dates_as_given(fake_yf):
    idx = pd.DatetimeIndex([pd.Timestamp(_d(-50)) + pd.Timedelta(hours=20, minutes=30),
                            pd.Timestamp(_d(20))])
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=_earn(idx))
    assert rec["extra"]["earnings_dates"] == [iso(-50), iso(20)]


def test_earnings_evening_new_york_stamp_keeps_new_york_day(fake_yf):
    ny = (pd.Timestamp(_d(-50)) + pd.Timedelta(hours=20, minutes=30)).tz_localize(
        "America/New_York")
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=_earn(pd.DatetimeIndex([ny])))
    assert rec["extra"]["earnings_dates"] == [iso(-50)]


def test_earnings_utc_index_is_read_in_new_york_time(fake_yf):
    ny = (pd.Timestamp(_d(-50)) + pd.Timedelta(hours=21)).tz_localize("America/New_York")
    utc = pd.DatetimeIndex([ny]).tz_convert("UTC")
    assert utc[0].date() == _d(-49)                       # the UTC day is the next one
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=_earn(utc))
    assert rec["extra"]["earnings_dates"] == [iso(-50)]


def test_earnings_missing_value_is_dropped(fake_yf):
    idx = pd.DatetimeIndex([_ts(_d(-91)), pd.NaT, _ts(_d(40))])
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=_earn(idx))
    assert rec["extra"]["earnings_dates"] == [iso(-91), iso(40)]
    assert "NaT" not in str(rec["extra"])


def test_earnings_index_of_missing_dates_only_is_a_failed_fetch(fake_yf):
    idx = pd.DatetimeIndex([pd.NaT, pd.NaT])
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=_earn(idx))
    assert rec["extra"]["earnings_dates"] is None
    assert "earnings_dates" in rec["errors"]
    assert "no earnings dates" in rec["errors"]["earnings_dates"]


def test_the_earnings_page_can_be_parsed_as_html():
    """The earnings page is read with pandas.read_html, which needs an HTML parser (lxml); the
    runners' test step must fail if the parser is missing."""
    frame = pd.read_html(io.StringIO(
        "<table><tr><th>a</th></tr><tr><td>1</td></tr></table>"))[0]
    assert len(frame) == 1 and frame.iloc[0, 0] == 1


def test_history_boundary_is_inclusive_for_dividends_and_splits(fake_yf, hist_reset):
    class T(HistTicker):
        @property
        def dividends(self):
            idx = pd.DatetimeIndex([_d(-1828), _d(-1827)]).tz_localize("America/New_York")
            return pd.Series([1.0, 2.0], index=idx)

        @property
        def splits(self):
            return pd.Series([3.0, 5.0], index=pd.DatetimeIndex([_d(-1828), _d(-1827)]))

    ex = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=T)["extra"]
    assert ex["ex_dividends"] == [iso(-1827)]
    assert ex["splits"] == [{"date": iso(-1827), "ratio": 5.0}]


def test_ticker_factory_failure_gives_none_history(fake_yf):
    def boom(s):
        raise RuntimeError("down")

    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=boom)
    assert set(rec["extra"]) == EXTRA_KEYS
    assert all(rec["extra"][k] is None for k in fnd.HISTORY_KEYS)


def test_has_history():
    assert fnd.has_history({"extra": {"ex_dividends": None, "splits": [], "earnings_dates": []}})
    assert not fnd.has_history({"extra": {"ex_dividends": [], "splits": []}})
    assert not fnd.has_history({"extra": None}) and not fnd.has_history(None)


def test_carry_history_takes_cached_lists_for_failed_fields():
    old = {"extra": {"ex_dividends": ["2026-06-01"], "splits": [], "earnings_dates": ["2026-10-29"]}}
    new = {"errors": {"earnings_dates": "x"},
           "extra": {"ex_dividends": ["2026-09-01"], "splits": None, "earnings_dates": None}}
    got = fnd.carry_history(new, old)
    assert got["extra"] == {"ex_dividends": ["2026-09-01"], "splits": [], "earnings_dates": ["2026-10-29"]}
    assert got["errors"] == {"earnings_dates": "x"}
    assert new["extra"]["splits"] is None                          # input not mutated


def test_carry_history_edges():
    old = {"extra": {"ex_dividends": ["2026-06-01"], "splits": None}}
    new = {"extra": {"ex_dividends": [], "splits": None, "earnings_dates": None}}
    got = fnd.carry_history(new, old)
    assert got["extra"] == {"ex_dividends": [], "splits": None, "earnings_dates": None}
    assert fnd.carry_history(new, {"other": 1}) == new
    assert fnd.carry_history(new, None) == new
    assert fnd.carry_history("x", old) == "x"
    assert fnd.carry_history({"extra": None}, old) == {"extra": None}
    assert fnd.carry_history([1], old) == [1]


# ---- the share count -------------------------------------------------------------------

class InfoTicker(RecordingTicker):
    """RecordingTicker whose information page is counted per ticker object, as the source serves
    it: one request, then the object's own copy."""
    page = {"financialCurrency": "USD", "sharesOutstanding": 1000, "impliedSharesOutstanding": 2090}
    reads = []

    @property
    def info(self):
        InfoTicker.reads.append(id(self))
        if isinstance(InfoTicker.page, Exception):
            raise InfoTicker.page
        return InfoTicker.page


@pytest.fixture
def info_ticker(monkeypatch):
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", lambda s: pytest.fail("the real source was used"))
    InfoTicker.reads = []
    monkeypatch.setattr(InfoTicker, "page", InfoTicker.page)
    return InfoTicker


def test_a_stocks_shares_come_from_the_page_gather_read_without_another_request(info_ticker):
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=info_ticker)
    assert rec["base"] is None or isinstance(rec["base"], (str, dict))
    assert not isinstance(rec["base"], dict)                    # no fair value could be made ...
    assert rec["extra"]["shares"] == 1000.0                     # ... and the counts are there
    assert rec["extra"]["shares_all"] == 2090.0
    assert len(set(info_ticker.reads)) == 1                     # one object's page, one request
    assert "shares" not in rec["errors"]


@pytest.mark.parametrize("count", [None, 0, -5, True, float("nan"), "many"])
def test_a_share_count_that_is_not_a_positive_number_is_none(info_ticker, monkeypatch, count):
    monkeypatch.setattr(info_ticker, "page", {"sharesOutstanding": count})
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=info_ticker)
    assert rec["extra"]["shares"] is None and rec["extra"]["shares_all"] is None
    assert "shares" not in rec["errors"] and len(set(info_ticker.reads)) == 1


def test_a_page_that_cannot_be_read_is_asked_for_once_more_and_fails_alone(info_ticker, monkeypatch):
    monkeypatch.setattr(info_ticker, "page", RuntimeError("down"))
    rec = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=info_ticker)
    assert rec["extra"]["shares"] is None and rec["extra"]["shares_all"] is None
    assert "shares" in rec["errors"]
    assert len(info_ticker.reads) == 2
    assert rec["extra"]["dividends_12m"] == 0.0


def test_a_count_from_another_listing_is_not_used(info_ticker, monkeypatch):
    from core.metrics import fair_value
    monkeypatch.setattr(fair_value, "PRIMARY_LISTING_OVERRIDE", {"AAA": "AAA.XX"})
    pages = {"AAA.XX": {"sharesOutstanding": 7, "impliedSharesOutstanding": 8},
             "AAA": {"sharesOutstanding": 1000, "impliedSharesOutstanding": 1500}}

    class T(InfoTicker):
        @property
        def info(self):
            return pages[self.symbol]

    extra = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=T)["extra"]
    assert (extra["shares"], extra["shares_all"]) == (1000.0, 1500.0)


def test_a_fund_has_no_share_count(info_ticker):
    rec = fnd.fetch_fundamentals("ETF1", "etf", ticker_factory=info_ticker)
    assert rec["extra"]["shares"] is None and rec["extra"]["shares_all"] is None
    assert len(info_ticker.reads) == 1


def test_production_code_has_no_mock_import():
    import inspect
    assert "unittest" not in inspect.getsource(fnd) and "mock" not in inspect.getsource(fnd)


class PricedTicker(HistTicker):
    def history(self, period, auto_adjust):
        assert (period, auto_adjust) == ("1y", True)
        return pd.DataFrame({"Close": [10.0, 11.0, 12.0], "Stock Splits": [0.0, 1.5, 0.0]},
                            index=pd.DatetimeIndex([_d(-20), _d(-1), _d(0)]).tz_localize("America/New_York"))


@pytest.mark.parametrize("kind", ["stock", "etf"])
def test_a_record_carries_closes_of_the_days_before_it(fake_yf, hist_reset, kind):
    rec = fnd.fetch_fundamentals("AAA", kind, ticker_factory=PricedTicker)
    assert rec["price_marks"] == {"closes": {iso(-20): 10.0, iso(-1): 11.0}, "newest": {iso(0): 12.0},
                                  "splits": {iso(-1): 1.5}}
    assert not any("history" in str(e) for e in rec["errors"].values())
