"""The weekly job when one statement request gets no answer: the library then says nothing and gives
an empty table. The valuation then uses the cached statement, if the other one shows that it is still
the same; every other figure is the new one, and the value is what an answered request would have given.
Offline; a made-up source, the weekly job itself and the built page.
"""

import json
import types
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

import test_build as tb
import weekly
from core.data import fundamentals as fnd
from core.metrics import fair_value

FIRST, SECOND = date(2026, 11, 28), date(2026, 12, 5)           # two Saturdays
YEARS = pd.to_datetime(["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"])
NO_ANSWER = pd.DataFrame()
NOT_REPORTED = pd.DataFrame(columns=pd.DatetimeIndex([]))


def frame(rows, years=YEARS):
    return pd.DataFrame(rows, index=years).T


class Source:
    """What the source answers on one day. AAA's closes come from the made-up world of test_build."""

    def __init__(self, day, closes=None, count=10.0, splits=None, dividend=0.5, debt=50.0, equity=100.0,
                 fcf=(60.0, 58.0, 55.0, 52.0), years=YEARS, revenue=1000.0,
                 growth=0.05, ccy="USD"):
        self.day, self.count, self.dividend, self.ccy = day, count, dividend, ccy
        self.closes = tb.world(day)["AAA"] if closes is None else closes
        self.split_list = splits or {}
        self.cashflow = frame({"Free Cash Flow": fcf}, years)
        self.financials = frame({"Total Revenue": [revenue, 950.0, 900.0, 850.0], "EBIT": [90.0] * 4,
                                 "Interest Expense": [5.0] * 4, "Tax Rate For Calcs": [0.2] * 4}, years)
        self.balance_sheet = frame({"Total Debt": [debt] * 4, "Stockholders Equity": [equity] * 4,
                                    "Invested Capital": [debt + equity] * 4}, years)
        self.info = {"financialCurrency": ccy, "sharesOutstanding": count, "quoteType": "EQUITY",
                     "impliedSharesOutstanding": count, "beta": 1.0, "revenueGrowth": growth}
        self.calendar = {}

    def without(self, *names, answer=NO_ANSWER):
        for name in names:
            setattr(self, name, answer)
        return self

    def __call__(self, symbol):
        return self

    def history(self, period, auto_adjust=True):
        s = self.closes
        listed = pd.Series(0.0, index=s.index)
        for d, r in self.split_list.items():
            listed[pd.Timestamp(d)] = r
        return pd.DataFrame({"Close": s, "Stock Splits": listed})

    @property
    def dividends(self):
        return pd.Series([self.dividend] * 4, index=pd.to_datetime(
            ["2026-02-13", "2026-05-15", "2026-08-14", "2026-11-13"]))

    @property
    def splits(self):
        return pd.Series(self.split_list, index=pd.to_datetime(list(self.split_list)), dtype=float)

    def get_earnings_dates(self, limit):
        return pd.DataFrame({"x": [1.0]}, index=pd.to_datetime(["2026-10-29"]))


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """run(source): one weekly job on the source's day; gives AAA's record afterwards."""
    universe = tmp_path / "universe.csv"
    universe.write_text("ticker,name,kind\nAAA,Alpha Co,stock\n", encoding="utf-8")

    def go(source):
        class Day(date):
            @classmethod
            def today(cls):
                return cls(source.day.year, source.day.month, source.day.day)

        monkeypatch.setattr(fnd, "dt", types.SimpleNamespace(date=Day, datetime=datetime, timedelta=timedelta))
        code = weekly.main(["--cache", str(tmp_path / "cache"), "--universe", str(universe)],
                           fetch=lambda t, kind, **known: fnd.fetch_fundamentals(
                               t, kind, ticker_factory=source, **known),
                           refresh=lambda *a, **k: True, sleep=lambda s: None, env={})
        go.said = capsys.readouterr().out.splitlines()
        assert code == 0 and go.said[0] == "weekly: 1 tickers, 1 refreshed, 0 kept or missing"
        return json.loads((tmp_path / "cache" / "fundamentals" / "AAA.json").read_text(encoding="utf-8"))

    return go


def page(base, closes, mode="public"):
    """AAA's panels of a build on the evening of the last close, from the record in base/cache."""
    end = closes.index[-1].date()
    code, out, *_ = tb.go(base / "site", mode=mode, fake=tb.Fake(tb.world(end) | {"AAA": closes}),
                          tickers=["AAA"], cache=base / "cache", root=tb.make_root(base / "site"),
                          clock=tb.SeqClock(datetime(end.year, end.month, end.day, 22, 15, tzinfo=tb.NY)))
    assert code == 0
    return tb.load(out / "data" / "tickers" / "AAA.json")["panels"]


SWINGS = (60.0, -20.0, 90.0, 30.0)          # a cyclical company: its value needs both statements
WEEK = tb.world(SECOND)["AAA"]


# ---- the fair value is there

def test_a_cash_flow_request_without_an_answer_leaves_the_fair_value(tmp_path, run):
    run(Source(FIRST))
    new = run(Source(SECOND).without("cashflow"))
    assert isinstance(new["base"], dict) and new["roic"] and new["statement_kept"] == "cashflow"
    assert run.said[-1] == ("weekly: a statement request got no answer for 1 stocks, "
                            "the cached statement was used")
    block = page(tmp_path, WEEK)["fair_value"]
    assert block["verdict"] in (fair_value.V_UNDER, fair_value.V_INSIDE, fair_value.V_OVER)
    assert block["statement_kept"] == "cashflow"                # the page says so


def test_a_page_from_answered_requests_says_nothing_of_a_kept_statement(tmp_path, run):
    run(Source(FIRST))
    run(Source(SECOND))
    assert "statement_kept" not in page(tmp_path, WEEK)["fair_value"]


@pytest.mark.parametrize("change", [
    {}, dict(growth=0.10), dict(count=12.0), dict(debt=50.0, equity=5.0),
    dict(closes=WEEK / 10.0, count=100.0, splits={"2026-12-02": 10.0}, dividend=0.05),
    dict(closes=WEEK / 10.0, count=100.0, dividend=0.05),                       # the split is not listed
], ids=["same", "growth", "count", "debt", "split", "split-not-listed"])
@pytest.mark.parametrize("fcf, lost", [((60.0, 58.0, 55.0, 52.0), "cashflow"), (SWINGS, "cashflow"),
                                       (SWINGS, "financials"), ((-9.0, -8.0, -7.0, -6.0), "cashflow")])
def test_the_value_is_the_one_an_answer_would_have_given(run, change, fcf, lost):
    """Never last week's: the growth, the share count and the prices are the new ones."""
    run(Source(FIRST, fcf=fcf))
    got = run(Source(SECOND, fcf=fcf, **change).without(lost))
    want = json.loads(json.dumps(fnd.fetch_fundamentals(
        "AAA", "stock", ticker_factory=Source(SECOND, fcf=fcf, **change))))
    assert got["base"] is not None
    for key in ("base", "bull", "bear", "meta", "statements", "extra", "price_marks", "fx", "fin_ccy"):
        assert got[key] == want[key], key
    if lost == "cashflow":
        assert got["roic"] == want["roic"] and got["leverage"] == want["leverage"]


def test_it_lasts_for_several_weeks(run):
    run(Source(FIRST))
    for week in range(1, 5):
        rec = run(Source(FIRST + timedelta(weeks=week)).without("cashflow"))
        assert isinstance(rec["base"], dict), week
    assert "statement_kept" not in run(Source(FIRST + timedelta(weeks=5)))


# ---- the rest of the new record is published as before

def test_a_new_debt_warning_is_published(tmp_path, run):
    run(Source(FIRST))
    new = run(Source(SECOND, debt=50.0, equity=5.0).without("cashflow"))
    assert new["leverage"]["flags"] == ["D/E 10.0 elevated (>2.0)"]
    assert page(tmp_path, WEEK)["fair_value"]["leverage_flags"] == new["leverage"]["flags"]


def test_a_first_record_without_a_cash_flow_has_its_debt_warning(run):
    new = run(Source(SECOND, debt=50.0, equity=5.0).without("cashflow"))
    assert new["leverage"]["flags"] and new["base"] is None


def test_share_counts_and_dividends_after_a_split_are_the_new_ones(tmp_path, run):
    """10 for 1 in the week, not listed; on Saturday the source has the new counts and no cash flow."""
    run(Source(FIRST, dividend=0.5))
    new = run(Source(SECOND, closes=WEEK / 10.0, count=100.0, dividend=0.05).without("cashflow"))
    assert new["extra"]["shares_all"] == 100.0 and new["extra"]["dividends_12m"] == pytest.approx(0.2)
    got = page(tmp_path, WEEK / 10.0, mode="local")
    assert got["compare"]["yield"] == pytest.approx(0.2 / (WEEK.iloc[-1] / 10.0))


# ---- "no data" where the cached statement may be another one

@pytest.mark.parametrize("change", [dict(years=YEARS + pd.DateOffset(years=1)), dict(revenue=1001.0)],
                         ids=["new-year", "restated"])
def test_a_statement_that_may_have_changed_is_not_used(run, change):
    run(Source(FIRST))
    new = run(Source(SECOND, **change).without("cashflow"))
    assert new["base"] is None and "statement_kept" not in new
    assert not any("no answer" in line for line in run.said)


NEW_YEAR = YEARS + pd.DateOffset(years=1)


@pytest.mark.parametrize("behind, lost", [("cashflow", "cashflow"), ("financials", "financials")])
def test_a_kept_statement_that_ends_a_year_earlier_is_not_used(run, behind, lost):
    """The source had the new year of one statement only; the other one's comes in the week its
    request fails. The kept row would give last year's value beside this year's revenue."""
    def source(day, both):
        s = Source(day, years=NEW_YEAR, fcf=(20.0, 30.0, 90.0, -80.0))
        if not both:
            old = Source(day, fcf=(30.0, 90.0, -80.0, 70.0))
            setattr(s, behind, getattr(old, behind))
        return s
    first = run(source(FIRST, both=False))
    assert isinstance(first["base"], dict)
    assert max(first["statements"]["cashflow"]) != max(first["statements"]["financials"])
    new = run(source(SECOND, both=True).without(lost))
    assert new["base"] is None and "statement_kept" not in new
    answered = run(source(SECOND, both=True))
    assert answered["base"]["fcf_base"] != first["base"]["fcf_base"]        # so it would have been wrong


LAST_DAY, YEAR_OVER = date(2026, 12, 30), date(2026, 12, 31)       # the kept rows end on 2025-12-31


@pytest.mark.parametrize("fcf, lost", [((60.0, 58.0, 55.0, 52.0), "cashflow"), (SWINGS, "financials")])
def test_a_kept_statement_is_used_until_its_next_fiscal_year_is_over(run, fcf, lost):
    """From then on the lost statement may be a new year's, and the other one can still be the old one."""
    closes = tb.world(SECOND)["AAA"]
    run(Source(FIRST, fcf=fcf))
    assert run(Source(LAST_DAY, closes, fcf=fcf).without(lost))["statement_kept"] == lost
    new = run(Source(YEAR_OVER, closes, fcf=fcf).without(lost))
    assert new["base"] is None and "statement_kept" not in new


def test_a_new_year_without_a_revenue_yet_does_not_hide_that_the_kept_row_is_old(run):
    run(Source(FIRST))
    s = Source(date(2027, 2, 6), tb.world(SECOND)["AAA"]).without("cashflow")
    s.financials.insert(0, pd.Timestamp("2026-12-31"), float("nan"))
    assert run(s)["base"] is None


def test_revenue_that_the_value_does_not_need_is_not_called_kept(tmp_path, run):
    """Steady cash flow: the model never reads the revenue, so the value rests on no kept row."""
    run(Source(FIRST))
    new = run(Source(SECOND).without("financials"))
    assert new["meta"]["method"] == "standard" and isinstance(new["base"], dict)
    assert "statement_kept" not in new and not any("no answer" in line for line in run.said)
    assert "statement_kept" not in page(tmp_path, WEEK)["fair_value"]


def test_without_a_value_no_statement_is_called_kept(run):
    run(Source(FIRST))
    new = run(Source(SECOND, count=None).without("cashflow"))
    assert new["base"] is None and "statement_kept" not in new


def test_a_negative_cash_flow_from_a_kept_statement_is_named(run):
    run(Source(FIRST, fcf=(-9.0, -8.0, -7.0, -6.0)))
    new = run(Source(SECOND, fcf=(-9.0, -8.0, -7.0, -6.0)).without("cashflow"))
    assert new["base"] == "negative_fcf" and new["statement_kept"] == "cashflow"


@pytest.mark.parametrize("before, after", [("USD", "EUR"), ("EUR", "USD")])
def test_a_kept_statement_in_another_currency_is_not_used(run, before, after):
    """The same figures to the last digit, but the source now names another reporting currency."""
    assert isinstance(run(Source(FIRST, ccy=before))["base"], dict)
    new = run(Source(SECOND, ccy=after).without("cashflow"))
    assert new["base"] is None and "statement_kept" not in new


def test_a_kept_statement_in_the_same_foreign_currency_is_used(run):
    assert run(Source(FIRST, ccy="EUR"))["statements"]["currency"] == "EUR"
    new = run(Source(SECOND, ccy="EUR").without("cashflow"))
    want = fnd.fetch_fundamentals("AAA", "stock", ticker_factory=Source(SECOND, ccy="EUR"))
    assert new["base"] == want["base"] and new["statement_kept"] == "cashflow"      # at the new rate


@pytest.mark.parametrize("names, answer", [(("cashflow",), NOT_REPORTED),       # an answer: none reported
                                           (("cashflow", "financials"), NO_ANSWER)])
def test_it_is_not_used_when_the_source_says_so_or_nothing_can_be_compared(run, names, answer):
    run(Source(FIRST))
    assert run(Source(SECOND).without(*names, answer=answer))["base"] is None


def test_an_answer_always_wins_over_the_cached_statement(run):
    run(Source(FIRST))
    new = run(Source(SECOND, fcf=(-9.0, -8.0, -7.0, -6.0)))
    assert new["base"] == "negative_fcf" and new["statements"]["cashflow"]["2025-12-31"] == -9.0


REVENUE = {"2025-12-31": 1000.0, "2024-12-31": 950.0, "2023-12-31": 900.0, "2022-12-31": 850.0}
FREE_CASH = {"2025-12-31": 60.0, "2024-12-31": 58.0, "2023-12-31": 55.0, "2022-12-31": 52.0}


@pytest.mark.parametrize("known", [None, {}, [], "x", {"cashflow": None, "financials": None},
                                   {"cashflow": {"2025-12-31": 60.0}, "currency": "USD"},
                                   {"financials": {"2025-12-31": 1000.0}, "currency": "USD"},
                                   {"cashflow": {}, "financials": REVENUE, "currency": "USD"},
                                   {"cashflow": None, "financials": REVENUE, "currency": "USD"},
                                   {"cashflow": [60.0], "financials": REVENUE, "currency": "USD"},
                                   {"cashflow": FREE_CASH, "financials": REVENUE},      # no currency kept
                                   {"cashflow": FREE_CASH, "financials": REVENUE, "currency": None}])
def test_an_odd_cached_record_is_as_good_as_none(known):
    source = Source(SECOND).without("cashflow")
    got = fair_value.gather("AAA", False, history=False, ticker_factory=source, today=SECOND, known=known)
    assert got["base"] is None and got["statement_kept"] is None and got["errors"] == {}


def test_the_same_record_with_its_currency_is_used():
    source = Source(SECOND).without("cashflow")
    got = fair_value.gather("AAA", False, history=False, ticker_factory=source, today=SECOND,
                            known={"cashflow": FREE_CASH, "financials": REVENUE, "currency": "USD"})
    assert isinstance(got["base"], dict) and got["statement_kept"] == "cashflow"


def test_two_income_statements_without_a_revenue_row_are_not_called_the_same():
    source = Source(SECOND).without("cashflow")
    source.financials = source.financials.drop("Total Revenue")
    got = fair_value.gather("AAA", False, history=False, ticker_factory=source, today=SECOND,
                            known={"cashflow": dict.fromkeys(REVENUE, 60.0), "financials": {},
                                   "currency": "USD"})
    assert got["base"] is None and got["statement_kept"] is None


def test_a_revenue_row_that_cannot_be_read_does_not_stop_a_value_that_does_not_need_it():
    source = Source(SECOND)
    want = fair_value.gather("AAA", False, history=False, ticker_factory=source)["base"]
    twice = pd.concat([source.financials, source.financials.loc[["Total Revenue"]]])
    for odd in (twice, source.financials.astype(object).replace(1000.0, "x"),
                source.financials.set_axis(list("abcd"), axis=1)):
        source.financials = odd
        got = fair_value.gather("AAA", False, history=False, ticker_factory=source)
        assert got["base"] == want and got["errors"] == {}
