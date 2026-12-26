"""Tests for the "No new share dilution" point of the Piotroski score in valuation_lib.

Run: python -B -X utf8 -m pytest tests/test_valuation_share_count.py -q

Synthetic data only -- no network. The company is invented and passes the other eight tests, so
the total is 9 with the point and 8 without it. Piotroski (2000) gives the point to a company that
issued no common equity in the year.
"""

from types import SimpleNamespace

import pandas as pd
import pytest

from core.metrics.valuation_lib import piotroski_score

M = 1e6
YEARS = pd.to_datetime(["2025-12-31", "2024-12-31"])


def frame(rows):
    """A statement shaped like yfinance's: one row per line item, most recent year first."""
    return pd.DataFrame(list(rows.values()), index=list(rows), columns=YEARS)


def score(shares_now, shares_before):
    company = SimpleNamespace(
        financials=frame({"Net Income": [60 * M, 50 * M], "Total Revenue": [1000 * M, 900 * M],
                          "Gross Profit": [400 * M, 350 * M]}),
        balance_sheet=frame({"Total Assets": [900 * M, 890 * M], "Long Term Debt": [100 * M, 110 * M],
                             "Current Assets": [200 * M, 180 * M], "Current Liabilities": [100 * M, 100 * M],
                             "Ordinary Shares Number": [shares_now, shares_before]}),
        cashflow=frame({"Operating Cash Flow": [90 * M, 80 * M]}))
    points, most, detail = piotroski_score(company)
    return points, most, detail["No new share dilution"]


def test_fewer_shares_earn_the_point():
    assert score(9 * M, 10 * M) == (9, 9, "pass")


def test_more_shares_lose_the_point():
    assert score(11 * M, 10 * M) == (8, 9, "fail")


def test_one_new_share_loses_the_point():
    assert score(10 * M + 1, 10 * M) == (8, 9, "fail")


def test_an_unchanged_share_count_earns_the_point():
    assert score(10 * M, 10 * M) == (9, 9, "pass")


@pytest.mark.parametrize("now, before", [(0.0, 0.0), (-5 * M, -5 * M), (0.0, 10 * M), (10 * M, 0.0)])
def test_a_count_that_is_not_positive_is_no_evidence_either_way(now, before):
    assert score(now, before) == (8, 8, "n/a")
