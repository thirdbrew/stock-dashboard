"""Tests for leverage_check() and the "Leverage flags" it puts on the fair-value card and the page.

Run: python -B -X utf8 -m pytest tests/test_valuation_leverage.py -q

Synthetic data only -- no network. The tests pin that
  1. debt against zero or negative equity is flagged, although debt / equity is then not above 2,
  2. figures that are all missing give "n/a", not "none": nothing was checked, so nothing passed.
"""

from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.metrics.fair_value import build_card, format_card
from core.metrics.valuation_lib import leverage_check
from panels import TickerContext
from panels.fair_value import compute

B = 1e9
NAN = np.nan


def company(debt, equity, ebit=20.0 * B, interest=2.0 * B):
    """Statements shaped like yfinance's: most-recent-first columns. EBIT covers the interest ten
    times unless told otherwise, so only debt / equity can raise a flag."""
    dates = pd.to_datetime(["2025-12-31", "2024-12-31"])
    return SimpleNamespace(
        financials=pd.DataFrame([[ebit] * 2, [interest] * 2], index=["EBIT", "Interest Expense"],
                                columns=dates),
        balance_sheet=pd.DataFrame([[debt] * 2, [equity] * 2],
                                   index=["Total Debt", "Stockholders Equity"], columns=dates))


NO_STATEMENTS = SimpleNamespace(financials=pd.DataFrame(), balance_sheet=pd.DataFrame())
ALL_NAN = company(NAN, NAN, ebit=NAN, interest=NAN)


def flags(tk):
    lev = leverage_check(tk)
    return lev["flags"] if lev else None


# ---- debt / equity ----------------------------------------------------------------------

def test_little_debt_has_no_flag():
    assert flags(company(debt=10.0 * B, equity=50.0 * B)) == []


def test_debt_far_above_a_positive_equity_is_flagged():
    assert flags(company(debt=50.0 * B, equity=5.0 * B)) == ["D/E 10.0 elevated (>2.0)"]


@pytest.mark.parametrize("equity", [0.0, -1.0 * B, -5.0 * B, -900.0 * B])
def test_debt_against_zero_or_negative_equity_is_flagged(equity):
    # the same debt with even less behind it cannot be the safer company
    assert flags(company(debt=50.0 * B, equity=equity))


def test_no_debt_has_no_flag_whatever_the_equity():
    assert flags(company(debt=0.0, equity=5.0 * B)) == []
    assert flags(company(debt=0.0, equity=-5.0 * B)) == []


def test_thin_interest_coverage_is_flagged_next_to_the_equity():
    got = flags(company(debt=50.0 * B, equity=-5.0 * B, ebit=4.0 * B))
    assert len(got) == 2 and got[1] == "interest coverage 2.0x thin (<3x)"


# ---- missing figures --------------------------------------------------------------------

@pytest.mark.parametrize("tk", [NO_STATEMENTS, ALL_NAN], ids=["no statements", "all NaN"])
def test_missing_figures_are_not_a_clean_result(tk):
    assert leverage_check(tk) is None


def test_one_check_is_enough_for_a_result():
    assert flags(company(debt=NAN, equity=NAN)) == []                       # coverage only
    assert flags(company(debt=10.0 * B, equity=50.0 * B, ebit=NAN)) == []   # debt / equity only


# ---- the card and the page's block ------------------------------------------------------

def card_line_and_block(tk):
    """The card's "Leverage flags" line and the flags the page gets (it writes "none" for an empty
    list and "n/a" for null)."""
    case = dict(per_share=100.0, growth=0.03, discount=0.095, fcf_base=60e6, shares=10e6)
    record = dict(kind="stock", base=case, bull=case, bear=case, meta={"candidate_ok": True},
                  leverage=leverage_check(tk))
    text = format_card(build_card(dict(record, ticker="ZZQQ", date="2026-12-04", price=80.0)))
    closes = pd.Series([80.0] * 3, index=pd.bdate_range(end="2026-12-04", periods=3))
    block = compute(TickerContext(ticker="ZZQQ", name="Made Up Co", kind="stock", mode="public",
                                  as_of=date(2026, 12, 4), closes=closes, spy_closes=closes,
                                  fundamentals=record, short_interest=None, forecast=None,
                                  grades=pd.DataFrame()))
    line = next(l.strip() for l in text.splitlines() if "Leverage flags" in l)
    return line, block["leverage_flags"]


def test_the_card_and_the_page_say_none_only_after_a_check():
    line, page = card_line_and_block(company(debt=10.0 * B, equity=50.0 * B))
    assert line == "Leverage flags: none" and page == []


def test_the_card_and_the_page_name_the_negative_equity():
    line, page = card_line_and_block(company(debt=50.0 * B, equity=-5.0 * B))
    assert "negative equity" in line
    assert len(page) == 1 and "negative equity" in page[0]


@pytest.mark.parametrize("tk", [NO_STATEMENTS, ALL_NAN], ids=["no statements", "all NaN"])
def test_the_card_and_the_page_say_na_for_missing_figures(tk):
    line, page = card_line_and_block(tk)
    assert line == "Leverage flags: n/a" and page is None
