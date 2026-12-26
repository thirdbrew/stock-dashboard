"""Tests for the value per share of a company that reports in a currency other than the dollar.

Offline: one made-up company, its price and its exchange rate, handed to the real fundamentals
fetch through ticker_factory. One unit of its currency is worth 0.03 dollars, so 154.47 units a
share are 4.63 dollars. A rate that could not be had is a missing field, never a rate of 1.
"""

import pandas as pd
import pytest

import test_fundamentals as tf
import test_local as tl
import weekly
from core.data.cache import write_json
from core.data.fundamentals import fetch_fundamentals, fundamentals_path
from core.metrics import fair_value as fv
from core.metrics.valuation_lib import pv_per_share

T = "ZZADR"
PRICE, RATE = 5.0, 0.03
UNITS = pv_per_share(100.0, 0.0375, 0.095, 10.0)        # in the company's own currency
WORLD = {**tl.WORLD, T: pd.Series(PRICE, index=tl.WORLD["SPY"].index, name="close")}


class Company(tf.FakeTicker):
    """Free cash flow of 100 a year in its own currency, 10 shares."""

    def __init__(self, symbol):
        super().__init__(symbol, info={"sharesOutstanding": 10.0, "beta": 1.0,
                                       "revenueGrowth": 0.05, "financialCurrency": "TWD"})

    @staticmethod
    def _frame(rows):
        cols = pd.date_range(end="2025-12-31", periods=4, freq="YE")[::-1]
        return pd.DataFrame([[v] * 4 for v in rows.values()], index=list(rows), columns=cols)

    @property
    def cashflow(self):
        return self._frame({"Free Cash Flow": 100.0, "Operating Cash Flow": 130.0})

    @property
    def financials(self):
        return self._frame({"Total Revenue": 1000.0, "EBIT": 120.0, "Tax Rate For Calcs": 0.21})

    @property
    def balance_sheet(self):
        return self._frame({"Invested Capital": 600.0, "Total Debt": 100.0,
                            "Stockholders Equity": 500.0})


class Rate:
    """The exchange rate's own ticker: `closes` is what a request gives, or raises."""

    def __init__(self, closes):
        self.closes = closes

    def history(self, period):
        if isinstance(self.closes, Exception):
            raise self.closes
        return pd.DataFrame({"Close": pd.Series(self.closes, dtype=float)})


KNOWN = [RATE] * 5
FAILED = pytest.mark.parametrize("closes", [[], TimeoutError("timed out")], ids=["empty", "raises"])


def source(closes):
    """A ticker_factory: the exchange rate's ticker, or the company."""
    return lambda symbol: Rate(closes) if symbol == "TWDUSD=X" else Company(symbol)


def serve(tmp_path, closes, root=None):
    """A new start of local mode on tmp_path's cache folder, and its fair value block."""
    rec = tl.Rec(world=WORLD)
    rec.fund = lambda t, kind: fetch_fundamentals(t, kind, ticker_factory=source(closes))
    e = tl.Env(tmp_path, rec=rec, root=root)
    return e, tl.ticker(e.client, T).json()["panels"]["fair_value"]


def test_a_known_rate_converts_the_value(tmp_path):
    _, block = serve(tmp_path, KNOWN)
    assert block["local"]["base"] == pytest.approx(UNITS * RATE) == pytest.approx(4.63, abs=0.01)
    assert block["verdict"] == fv.V_INSIDE


@FAILED
def test_a_failed_rate_gives_no_value(closes):
    inputs = fv.gather(T, use_short_interest=False, history=False, ticker_factory=source(closes))
    assert inputs["base"] is None and "dcf" in inputs["errors"]
    assert fv.build_card(dict(inputs, price=PRICE))["verdict"] == fv.V_NO_DATA


@FAILED
def test_a_failed_rate_is_not_pinned_in_local_mode(tmp_path, closes):
    e, block = serve(tmp_path, closes)
    assert block is None
    assert not fundamentals_path(T, e.cache).exists()
    _, block = serve(tmp_path, KNOWN, root=e.root)      # started again, the source is well
    assert block["local"]["base"] == pytest.approx(UNITS * RATE)


@FAILED
def test_a_failed_rate_does_not_replace_a_good_weekly_record(tmp_path, closes):
    good = fetch_fundamentals(T, "stock", ticker_factory=source(KNOWN))
    write_json(fundamentals_path(T, tmp_path), good)
    accept = weekly._valid(T, "stock", tmp_path)
    assert accept(good)
    assert not accept(fetch_fundamentals(T, "stock", ticker_factory=source(closes)))
