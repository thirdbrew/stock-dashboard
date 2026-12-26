"""Tests for the pairing of fiscal years in the quality checks of valuation_lib.

Run: python -B -X utf8 -m pytest tests/test_valuation_fiscal_years.py -q

Each statement comes from its own request with its own list of years, so the newest year can be in
one and missing from another. A figure built from two statements must then use a year both have.

Synthetic data only -- no network. The company is invented: its assets double every year, and its
margins and returns fall a little every year.
"""

from types import SimpleNamespace

import pandas as pd
import pytest

from core.metrics.valuation_lib import piotroski_score, roic_check

D25, D24, D23, D22 = YEARS = list(pd.to_datetime([f"{y}-12-31" for y in (2025, 2024, 2023, 2022)]))
CASH_QUALITY = "Cash flow quality (OCF > net income)"


def statement(rows):
    """A statement shaped like yfinance's: one row per line item, most recent year first."""
    return pd.DataFrame(list(rows.values()), index=list(rows), columns=YEARS, dtype=float)


INCOME = statement({"Net Income": [760, 390, 200, 102], "Total Revenue": [8000, 4050, 2050, 1030],
                    "Gross Profit": [3100, 1600, 820, 415], "EBIT": [1000, 520, 270, 140],
                    "Tax Rate For Calcs": [0.2, 0, 0, 0]})
BALANCE = statement({"Total Assets": [8000, 4000, 2000, 1000], "Long Term Debt": [800, 390, 190, 90],
                     "Current Assets": [2000, 1010, 510, 260],
                     "Current Liabilities": [1000, 500, 250, 125],
                     "Ordinary Shares Number": [13, 12, 11, 10],
                     "Invested Capital": [8000, 4000, 2000, 1000]})
CASH = statement({"Operating Cash Flow": [900, 450, 230, 115]})


def company(income=INCOME, balance=BALANCE, cash=CASH):
    return SimpleNamespace(financials=income, balance_sheet=balance, cashflow=cash)


def points(**statements):
    return piotroski_score(company(**statements))[2]


def test_statements_with_the_same_years():
    assert roic_check(company(), 0.095)["roic"] == pytest.approx(0.10)       # 1000 x 0.8 / 8000
    assert piotroski_score(company())[:2] == (3, 9)
    before = company(*(s.drop(columns=D25) for s in (INCOME, BALANCE, CASH)))
    assert roic_check(before, 0.095)["roic"] == pytest.approx(0.13)          # 520 / 4000
    assert piotroski_score(before)[:2] == (3, 9)


@pytest.mark.parametrize("late", [dict(balance=BALANCE.drop(columns=D25)),
                                  dict(income=INCOME.drop(columns=D25))], ids=["balance", "income"])
def test_roic_divides_by_the_capital_of_the_same_year(late):
    r = roic_check(company(**late), 0.095)
    assert r["roic"] == pytest.approx(0.13) and r["creates_value"]           # 2024: 520 / 4000


def test_return_on_assets_and_turnover_use_the_assets_of_the_same_year():
    # a jump in 2025, whose balance sheet is not out: both ratios fell from 2023 to 2024
    income = INCOME.copy()
    income.loc[["Net Income", "Total Revenue"], D25] = [900.0, 9000.0]
    d = points(income=income, balance=BALANCE.drop(columns=D25))
    assert (d["ROA improving"], d["Asset turnover improving"]) == ("fail", "fail")


def test_cash_flow_quality_compares_figures_of_the_same_year():
    # cash flow was above net income in every single year
    assert points(cash=CASH.drop(columns=D25))[CASH_QUALITY] == "pass"


def test_cash_flow_quality_with_an_empty_newest_cell():
    cash = CASH.copy()
    cash.loc["Operating Cash Flow", D25] = float("nan")
    assert points(cash=cash)[CASH_QUALITY] == "pass"


def test_statements_without_a_common_year_are_not_paired():
    apart = dict(income=INCOME[[D25, D24]], balance=BALANCE[[D23, D22]], cash=CASH[[D23, D22]])
    assert roic_check(company(**apart), 0.095) is None
    d = points(**apart)
    assert {d[k] for k in ("ROA positive", "ROA improving", "Asset turnover improving",
                           CASH_QUALITY)} == {"n/a"}
    assert d["Gross margin improving"] == "fail"       # one statement alone still counts
