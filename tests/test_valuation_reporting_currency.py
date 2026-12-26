"""Tests for the fair value of a company that reports in another currency.

Run: python -B -X utf8 -m pytest tests/test_valuation_reporting_currency.py -q -p no:cacheprovider

Synthetic data only -- no network. One invented company is served twice with the same dollar figures:
once reporting in dollars, once in another currency at an invented rate. The price source gives the
statements and the information page's totalRevenue in the reporting currency, so the fake does too.
The value per share is in dollars, so it must not depend on the currency of the reports.
"""

import pandas as pd
import pytest

from core.metrics import fair_value as fv

DATES = pd.to_datetime(["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"])
# dollars, most recent year first
REVENUE = [1000e6, 900e6, 950e6, 980e6]
SWINGING_FCF = [120e6, 10e6, 70e6, 60e6]        # peak to trough 1.7x the median: the normalized method
STEADY_FCF = [60e6, 58e6, 62e6, 61e6]           # the standard method
SHARES = 10e6
RATES = {"USD": 1.0, "CAD": 0.70, "JPY": 0.0065}    # dollars per unit, invented


def factory(currency, fcf, price, revenue=None):
    """A yf.Ticker stand-in for the company, and for the exchange rate when its symbol is asked for.
    `revenue` replaces the information page's totalRevenue."""
    rate = RATES[currency]

    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, period="1d", **kw):
            close = rate if self.symbol == f"{currency}USD=X" else price
            return pd.DataFrame({"Close": [close]}, index=pd.to_datetime(["2026-12-04"]))

        @property
        def info(self):
            return {"financialCurrency": currency, "totalRevenue": revenue or REVENUE[0] / rate,
                    "sharesOutstanding": SHARES, "beta": 1.0,
                    "revenueGrowth": 0.04, "earningsGrowth": 0.04}

        @property
        def cashflow(self):
            return pd.DataFrame([[x / rate for x in fcf]], index=["Free Cash Flow"], columns=DATES)

        @property
        def financials(self):
            return pd.DataFrame([[x / rate for x in REVENUE]], index=["Total Revenue"], columns=DATES)

        @property
        def balance_sheet(self):
            return pd.DataFrame()

    return FakeTicker


def gathered(currency, fcf, price=100.0, revenue=None):
    return fv.gather("ZZFX", use_short_interest=False,
                     ticker_factory=factory(currency, fcf, price, revenue))


def test_hand_check_of_the_normalized_value_in_dollars():
    # margins 12%, 1.11%, 7.37%, 6.12%: median 6.7454%, on revenue of 1,000m = 67.454m a year;
    # 2.5% growth throughout at 9.5%: 67.454m * 1.025 / 0.07 = 987.72m, over 10m shares
    inputs = gathered("USD", SWINGING_FCF)
    assert inputs["meta"]["method"] == "normalized" and inputs["meta"]["confidence"] == "medium"
    assert inputs["base"]["per_share"] == pytest.approx(98.772, abs=1e-3)


@pytest.mark.parametrize("currency", ["CAD", "JPY"])
@pytest.mark.parametrize("fcf,method", [(STEADY_FCF, "standard"), (SWINGING_FCF, "normalized")])
def test_the_value_does_not_depend_on_the_reporting_currency(currency, fcf, method):
    dollars, other = gathered("USD", fcf), gathered(currency, fcf)
    assert other["fin_ccy"] == currency and other["fx"] == RATES[currency]
    assert other["meta"]["method"] == dollars["meta"]["method"] == method
    for case in ("bear", "base", "bull"):
        assert other[case]["per_share"] == pytest.approx(dollars[case]["per_share"]), case
    assert other["meta"]["confidence"] == dollars["meta"]["confidence"]


@pytest.mark.parametrize("currency", ["CAD", "JPY"])
def test_the_verdict_does_not_depend_on_the_reporting_currency(currency):
    price = gathered("USD", SWINGING_FCF)["bull"]["per_share"] * 1.05       # above the whole range
    for ccy in ("USD", currency):
        assert fv.build_card(gathered(ccy, SWINGING_FCF, price))["verdict"] == fv.V_OVER, ccy


@pytest.mark.parametrize("currency", ["USD", "CAD"])
def test_revenue_that_is_no_number_stops_only_the_method_that_reads_it(currency):
    steady = gathered(currency, STEADY_FCF, revenue="N/A")
    assert steady["base"]["per_share"] == pytest.approx(gathered("USD", STEADY_FCF)["base"]["per_share"])
    swinging = gathered(currency, SWINGING_FCF, revenue="N/A")
    assert swinging["base"] is None and "dcf" in swinging["errors"]
