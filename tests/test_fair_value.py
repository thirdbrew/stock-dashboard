"""Tests for pv_per_share / implied_growth (valuation_lib) and the fair-value card (fair_value.py).

Run: python -B -X utf8 -m pytest tests/test_fair_value.py -q -p no:cacheprovider

Synthetic data only -- NO network. yfinance, the FINRA fetch and fx_rate are monkeypatched, and
the counting fakes in the blocked-ticker test prove nothing was fetched for a refused ticker.

The card is a description, not advice. These tests pin
  1. the arithmetic (pv_per_share must equal dcf(); implied_growth inverts it),
  2. the verdict mapping, and that trend / short interest / quality never change it,
  3. the blocked-ticker refusal happening BEFORE any network call,
  4. that a failed fetch becomes "n/a" and the rest of the card still prints.
"""

import math
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from core.metrics import fair_value as fv
from core.metrics.valuation_lib import (STAGE1_YEARS, TERMINAL_G, dcf, dcf_range, dcf_range_auto,
                                        implied_growth, pv_per_share)

TODAY = "2026-12-06"


# ---- a. hand check ---------------------------------------------------------------------

def test_hand_check_zero_growth():
    # annuity of 100 for 5 years at 10% = 379.0787; terminal 100*1.025/(0.10-0.025) = 1366.6667,
    # discounted 5 years = 848.5933; total 1227.6720 over 10 shares
    assert abs(pv_per_share(100, 0.0, 0.10, 10) - 122.7672) < 1e-3


# ---- b. consistency with the model -----------------------------------------------------

def _cf(values):
    cols = pd.date_range(end="2025-12-31", periods=len(values), freq="YE")[::-1]
    return pd.DataFrame([list(values)], index=["Free Cash Flow"], columns=cols)


COMPANIES = [
    # (FCF history newest first, info)
    ([120.0, 100.0, 90.0, 80.0], {"sharesOutstanding": 50.0, "beta": 1.2, "revenueGrowth": 0.05}),
    ([900.0, 1100.0, 1000.0, 700.0],
     {"sharesOutstanding": 400.0, "beta": None, "revenueGrowth": 0.20, "earningsGrowth": 0.30}),
    ([-20.0, 60.0, 55.0, 50.0],
     {"sharesOutstanding": 12.5, "beta": 0.6, "revenueGrowth": -0.10, "earningsGrowth": 0.02}),
]


@pytest.mark.parametrize("fcf,info", COMPANIES)
def test_pv_per_share_equals_dcf_on_every_case(fcf, info):
    cf = _cf(fcf)
    base, bull, bear = dcf_range(cf, info)
    assert isinstance(base, dict) and isinstance(bull, dict) and isinstance(bear, dict)
    for b in (base, bull, bear):
        got = pv_per_share(b["fcf_base"], b["growth"], b["discount"], b["shares"])
        assert abs(got - b["per_share"]) <= 1e-9 * abs(b["per_share"])
    assert abs(pv_per_share(base["fcf_base"], base["growth"], base["discount"], base["shares"])
               - dcf(cf, info)["per_share"]) <= 1e-9 * dcf(cf, info)["per_share"]


# ---- c. / d. round trip, monotone ------------------------------------------------------

@pytest.mark.parametrize("g", [-0.10, 0.0, 0.025, 0.08, 0.30])
def test_round_trip(g):
    price = pv_per_share(100, g, 0.09, 10)
    assert abs(implied_growth(price, 100, 0.09, 10) - g) < 1e-6


def test_higher_price_gives_higher_implied_growth():
    prices = [20.0, 30.0, 45.0, 70.0, 120.0]
    gs = [implied_growth(p, 100, 0.09, 10) for p in prices]
    assert all(g is not None for g in gs)
    assert all(a < b for a, b in zip(gs, gs[1:]))


# ---- e. None cases ---------------------------------------------------------------------

def test_implied_growth_none_cases():
    lo_price = pv_per_share(100, -0.50, 0.09, 10)
    hi_price = pv_per_share(100, 1.00, 0.09, 10)
    assert implied_growth(lo_price * 0.99, 100, 0.09, 10) is None      # below the bracket
    assert implied_growth(hi_price * 1.01, 100, 0.09, 10) is None      # above the bracket
    assert implied_growth(lo_price * 1.01, 100, 0.09, 10) is not None  # just inside
    assert implied_growth(hi_price * 0.99, 100, 0.09, 10) is not None
    assert implied_growth(0.0, 100, 0.09, 10) is None
    assert implied_growth(-5.0, 100, 0.09, 10) is None
    assert implied_growth(50.0, 0.0, 0.09, 10) is None
    assert implied_growth(50.0, -100.0, 0.09, 10) is None
    assert implied_growth(50.0, 100, 0.09, 0) is None
    assert implied_growth(50.0, 100, 0.09, -10) is None
    assert implied_growth(50.0, 100, TERMINAL_G, 10) is None
    assert implied_growth(50.0, 100, TERMINAL_G - 0.01, 10) is None
    assert implied_growth(float("nan"), 100, 0.09, 10) is None
    assert implied_growth(50.0, float("nan"), 0.09, 10) is None
    assert implied_growth(float("inf"), 100, 0.09, 10) is None


def test_pv_per_share_none_cases():
    assert pv_per_share(100, 0.05, 0.09, 0) is None
    assert pv_per_share(100, 0.05, 0.09, -1) is None
    assert pv_per_share(0, 0.05, 0.09, 10) is None
    assert pv_per_share(-50, 0.05, 0.09, 10) is None
    assert pv_per_share(100, 0.05, TERMINAL_G, 10) is None
    assert pv_per_share(100, 0.05, 0.01, 10) is None
    assert pv_per_share(100, 0.05, 0.09, 10) > 0


# ---- helpers: synthetic inputs for build_card --------------------------------------------

def dval(per_share, growth=0.05, discount=0.09, fcf_base=100.0, shares=10.0):
    return dict(per_share=per_share, growth=growth, discount=discount, fcf_base=fcf_base,
                shares=shares, shares_source="info", normalized=False)


META_OK = dict(method="standard", confidence="high", candidate_ok=True,
               reason="FCF swing 0.3x median, within the 1.5x limit")


def closes(rate, n=300, start=100.0):
    return list(start * np.exp(rate * np.arange(n)))


def si_row(sym, dtc, adv=2_000_000, short=2_000_000, market="NYSE"):
    return dict(symbol=sym, name="Some Co", market=market, short=short, adv=adv, dtc=float(dtc),
                change=0.0, settlement="2026-11-13")


def si_block(ticker="AAA", ticker_dtc=96):
    """Universe of 100 stocks with days to cover 1..100; the ticker is one of them. Its percentile
    (share strictly below) is therefore ticker_dtc - 1."""
    rows = [si_row(f"S{i}", i) for i in range(1, 101) if i != ticker_dtc]
    rows.append(si_row(ticker, ticker_dtc))
    return dict(enabled=True, rows=rows, settlement=date(2026, 11, 13), error=None)


def make_inputs(**kw):
    inp = dict(
        ticker="AAA", date=TODAY, price=100.0, closes=closes(0.001),
        base=dval(100.0), bull=dval(150.0), bear=dval(50.0), meta=dict(META_OK),
        roic=dict(roic=0.12, wacc=0.09, creates_value=True), piotroski=(7, 9, {}),
        leverage=dict(de=0.5, coverage=9.0, flags=[]),
        short_interest=dict(enabled=False, rows=None, settlement=None, error=None),
        errors={}, fund_ticker="AAA", fx=1.0, fin_ccy="USD",
    )
    inp.update(kw)
    return inp


def verdict_of(**kw):
    return fv.build_card(make_inputs(**kw))["verdict"]


# ---- f. verdict mapping ----------------------------------------------------------------

def test_verdict_all_seven_strings(monkeypatch):
    monkeypatch.setattr(fv, "NOT_APPLICABLE", {"ZZNA": "test entry"})
    assert verdict_of(price=40.0) == "UNDERVALUED"
    assert verdict_of(price=200.0) == "Overvalued"
    assert verdict_of(price=100.0) == "Inside range -- no confident call"
    assert verdict_of(ticker="ZZNA", base=None, bull=None, bear=None, meta=None,
                      price=10.0) == "No verdict -- DCF does not apply"
    assert verdict_of(base="negative_fcf", bull=None, bear=None,
                      meta=dict(META_OK, candidate_ok=False)) == "No verdict -- free cash flow is negative"
    assert verdict_of(base=None, bull=None, bear=None,
                      meta=dict(META_OK, candidate_ok=False)) == "No verdict -- insufficient data"
    assert verdict_of(price=40.0, meta=dict(META_OK, candidate_ok=False)) \
        == "No verdict -- model not applicable"


def test_candidate_ok_false_wins_over_price_on_both_sides():
    bad = dict(META_OK, candidate_ok=False, method="normalized", confidence="low")
    for price in (1.0, 49.99, 100.0, 150.01, 1e6):
        assert verdict_of(price=price, meta=bad) == "No verdict -- model not applicable"


def test_range_edges_are_inside():
    assert verdict_of(price=50.0) == "Inside range -- no confident call"
    assert verdict_of(price=150.0) == "Inside range -- no confident call"
    assert verdict_of(price=49.99) == "UNDERVALUED"
    assert verdict_of(price=150.01) == "Overvalued"


def test_bear_is_lowest_and_bull_highest_whatever_the_labels_say():
    # a mislabelled range must not flip the verdict: lowest of the three is the bear
    card = fv.build_card(make_inputs(base=dval(100.0), bull=dval(50.0), bear=dval(150.0), price=40.0))
    assert (card["dcf"]["bear"], card["dcf"]["base"], card["dcf"]["bull"]) == (50.0, 100.0, 150.0)
    assert card["verdict"] == "UNDERVALUED"


def test_not_applicable_ticker_wins_even_with_a_full_valuation(monkeypatch):
    monkeypatch.setattr(fv, "NOT_APPLICABLE", {"ZZNA": "test entry"})
    assert verdict_of(ticker="ZZNA", price=100.0) == "No verdict -- DCF does not apply"
    assert verdict_of(ticker="ZZNA", base="negative_fcf", bull=None, bear=None,
                      meta=dict(META_OK, candidate_ok=False)) == "No verdict -- DCF does not apply"


def test_missing_price_gives_insufficient_data_not_a_crash():
    for bad in (None, float("nan")):
        card = fv.build_card(make_inputs(price=bad))
        assert card["verdict"] == "No verdict -- insufficient data"
        assert card["position_in_range"] is None and card["vs_base"] is None
        fv.format_card(card)


def test_real_pipeline_negative_fcf_gives_negative_fcf_string():
    # dcf_range_auto reports candidate_ok False for a non-dict base; the card must still say WHY
    cf = _cf([-5.0, -4.0, -3.0, -2.0])
    base, bull, bear, meta = dcf_range_auto(cf, None, {"sharesOutstanding": 10.0, "beta": 1.0})
    assert base == "negative_fcf" and meta["candidate_ok"] is False
    card = fv.build_card(make_inputs(base=base, bull=bull, bear=bear, meta=meta))
    assert card["verdict"] == "No verdict -- free cash flow is negative"
    text = fv.format_card(card)
    assert "Reverse DCF:" in text and "Verdict: No verdict -- free cash flow is negative" in text


def test_real_pipeline_missing_shares_gives_insufficient_data():
    base, bull, bear, meta = dcf_range_auto(_cf([100.0, 90.0, 95.0]), None, {"beta": 1.0})
    assert base is None
    assert verdict_of(base=base, bull=bull, bear=bear, meta=meta) == "No verdict -- insufficient data"


# ---- g. position in range / price against base -----------------------------------------

def test_position_in_range_and_vs_base():
    def card(price):
        return fv.build_card(make_inputs(price=price, base=dval(100.0), bear=dval(50.0), bull=dval(150.0)))
    assert abs(card(100.0)["position_in_range"] - 50.0) < 1e-9
    assert abs(card(25.0)["position_in_range"] - (-25.0)) < 1e-9
    assert abs(card(200.0)["position_in_range"] - 150.0) < 1e-9
    assert abs(card(80.0)["vs_base"] - (-20.0)) < 1e-9
    assert abs(card(125.0)["vs_base"] - 25.0) < 1e-9
    text = fv.format_card(card(80.0))
    assert "Position in range: 30.0%" in text
    assert "-20.0%" in text


def test_position_in_range_is_none_when_bear_equals_bull():
    card = fv.build_card(make_inputs(base=dval(100.0), bear=dval(100.0), bull=dval(100.0), price=90.0))
    assert card["position_in_range"] is None
    assert "n/a" in fv.format_card(card).split("Position in range:")[1].splitlines()[0]


# ---- reverse DCF ------------------------------------------------------------------------

def test_reverse_dcf_line_and_unsolvable_and_omitted():
    base = dval(0.0, growth=0.04, discount=0.09, fcf_base=100.0, shares=10.0)
    price = pv_per_share(100.0, 0.07, 0.09, 10.0)
    card = fv.build_card(make_inputs(price=price, base=base, bull=None, bear=None))
    assert abs(card["reverse"]["implied"] - 0.07) < 1e-6
    line = next(l for l in fv.format_card(card).splitlines() if l.startswith("Reverse DCF:"))
    assert f"{card['reverse']['implied']:.1%} a year for {STAGE1_YEARS} years (then {TERMINAL_G:.1%})" in line
    assert "the model's base case uses 4.0%" in line

    huge = fv.build_card(make_inputs(price=1e9, base=base, bull=None, bear=None))
    assert huge["reverse"]["implied"] is None
    line = next(l for l in fv.format_card(huge).splitlines() if l.startswith("Reverse DCF:"))
    assert "price is outside what the model can solve for (growth between -50% and +100%)" in line

    gone = fv.build_card(make_inputs(base="negative_fcf", bull=None, bear=None))
    line = next(l for l in fv.format_card(gone).splitlines() if l.startswith("Reverse DCF:"))
    assert "omitted" in line and "implies" not in line


# ---- i. short interest ------------------------------------------------------------------

def si_text(**kw):
    return fv.format_card(fv.build_card(make_inputs(**kw)))


def si_line(text):
    return next(l for l in text.splitlines() if l.startswith("Short interest:"))


def test_short_interest_warning_at_95th_percentile():
    text = si_text(short_interest=si_block(ticker_dtc=96))
    line = si_line(text)
    assert "WARNING" in line
    assert "95.0" in line and "96.00" in line and "2026-11-13" in line
    assert "not a buy signal" in text


def test_short_interest_no_warning_at_40th_percentile():
    text = si_text(short_interest=si_block(ticker_dtc=41))
    assert "WARNING" not in text
    assert "40.0" in si_line(text)


def test_short_interest_warning_threshold_boundary():
    assert "WARNING" in si_text(short_interest=si_block(ticker_dtc=91))      # percentile 90.0
    assert "WARNING" not in si_text(short_interest=si_block(ticker_dtc=90))   # percentile 89.0
    assert "WARNING" not in si_text(short_interest=si_block(ticker_dtc=81))   # percentile 80.0


def test_short_interest_missing_ticker_is_na():
    blk = si_block(ticker="ZZZ", ticker_dtc=96)
    line = si_line(si_text(short_interest=blk))
    assert "n/a" in line and "WARNING" not in line and "AAA" in line


def test_short_interest_fetch_error_is_na_and_card_still_complete():
    blk = dict(enabled=True, rows=None, settlement=None, error="ConnectionError: boom")
    text = si_text(short_interest=blk)
    line = si_line(text)
    assert "n/a" in line and "boom" in line
    for label in ("Price:", "DCF fair value:", "Position in range:", "Verdict:", "Reverse DCF:",
                  "Quality:", "Trend"):
        assert label in text


def test_short_interest_switched_off_is_na_with_reason():
    line = si_line(si_text(short_interest=dict(enabled=False, rows=None, settlement=None, error=None)))
    assert "n/a" in line and "--no-short-interest" in line


def test_short_interest_universe_uses_radar_filters():
    # tiny-volume rows are outside the radar's universe and must not drag the percentile
    blk = si_block(ticker_dtc=96)
    blk["rows"] += [si_row(f"T{i}", 0.5, adv=10, short=10) for i in range(500)]
    assert "95.0" in si_line(si_text(short_interest=blk))


# ---- j. independence --------------------------------------------------------------------

def test_trend_and_short_interest_never_change_the_verdict():
    for price in (40.0, 100.0, 200.0):
        up = fv.build_card(make_inputs(price=price, closes=closes(0.001)))
        down = fv.build_card(make_inputs(price=price, closes=closes(-0.001)))
        assert up["trend"]["state"] == "rising" and down["trend"]["state"] == "falling"
        assert up["verdict"] == down["verdict"]
        trend_up = next(l for l in fv.format_card(up).splitlines() if l.startswith("Trend"))
        trend_dn = next(l for l in fv.format_card(down).splitlines() if l.startswith("Trend"))
        assert trend_up != trend_dn
        warn = fv.build_card(make_inputs(price=price, short_interest=si_block(ticker_dtc=96)))
        calm = fv.build_card(make_inputs(price=price, short_interest=si_block(ticker_dtc=41)))
        none = fv.build_card(make_inputs(price=price))
        assert warn["short_interest"]["warning"] and not calm["short_interest"]["warning"]
        assert warn["verdict"] == calm["verdict"] == none["verdict"] == up["verdict"]


def test_quality_never_changes_the_verdict():
    good = fv.build_card(make_inputs(price=40.0))
    bad = fv.build_card(make_inputs(price=40.0, roic=dict(roic=0.01, wacc=0.09, creates_value=False),
                                    piotroski=(1, 9, {}), leverage=dict(de=5.0, coverage=1.0, flags=["D/E 5.0 elevated (>2.0)"])))
    none = fv.build_card(make_inputs(price=40.0, roic=None, piotroski=None, leverage=None))
    assert good["verdict"] == bad["verdict"] == none["verdict"] == "UNDERVALUED"


# ---- quality / trend lines ---------------------------------------------------------------

def test_quality_lines():
    text = fv.format_card(fv.build_card(make_inputs(
        roic=dict(roic=0.12, wacc=0.09, creates_value=True), piotroski=(7, 8, {}),
        leverage=dict(de=3.0, coverage=2.0, flags=["D/E 3.0 elevated (>2.0)", "interest coverage 2.0x thin (<3x)"]))))
    assert "ROIC vs WACC: ROIC 12.0%, WACC 9.0% -- creates value" in text
    assert "Piotroski F-score: 7 of 8" in text
    assert "D/E 3.0 elevated (>2.0); interest coverage 2.0x thin (<3x)" in text
    clean = fv.format_card(fv.build_card(make_inputs(leverage=dict(de=0.5, coverage=9.0, flags=[]))))
    assert "Leverage flags: none" in clean
    gone = fv.format_card(fv.build_card(make_inputs(roic=None, piotroski=None, leverage=None)))
    assert "ROIC vs WACC: n/a" in gone and "Piotroski F-score: n/a" in gone and "Leverage flags: n/a" in gone
    destroys = fv.format_card(fv.build_card(make_inputs(roic=dict(roic=0.05, wacc=0.09, creates_value=False))))
    assert "does not create value" in destroys


def test_trend_line_numbers_and_na():
    card = fv.build_card(make_inputs(closes=closes(0.001)))
    line = next(l for l in fv.format_card(card).splitlines() if l.startswith("Trend"))
    assert "rising" in line and f"{card['trend']['vs_200d']:+.1%}" in line
    assert f"{card['trend']['mom_12_1']:+.1%}" in line and f"{card['trend']['trend_r2']:.2f}" in line
    short = next(l for l in fv.format_card(fv.build_card(make_inputs(closes=closes(0.001, n=100)))).splitlines()
                 if l.startswith("Trend"))
    assert "n/a" in short


# ---- k. format --------------------------------------------------------------------------

LABELS = ["FAIR VALUE CARD", "Sources:", "Price:", "DCF fair value:", "Position in range:", "Verdict:",
          "Reverse DCF:", "Quality:", "Trend", "Short interest:"]
FOOTER_PARTS = ["This card is a description, not a signal",
                "nothing here has been shown to predict returns."]


def test_format_is_ascii_and_has_every_section_and_footer():
    nasty = dict(META_OK, reason="cyclical — café swing ≈ 2x")
    for inp in (make_inputs(meta=nasty), make_inputs(base=None, bull=None, bear=None, meta=None),
                make_inputs(short_interest=si_block())):
        text = fv.format_card(fv.build_card(inp))
        text.encode("ascii")
        for label in LABELS:
            assert label in text, label
        flat = " ".join(text.split())
        for part in FOOTER_PARTS:
            assert part in flat, part
        assert text.index("FAIR VALUE CARD") < text.index("Price:") < text.index("DCF fair value:") \
            < text.index("Position in range:") < text.index("Verdict:") < text.index("Reverse DCF:") \
            < text.index("Quality:") < text.index("Trend") < text.index("Short interest:") \
            < text.index("This card is a description")
        assert TODAY in text and "AAA" in text


def test_card_never_tells_the_reader_to_buy_or_sell():
    for inp in (make_inputs(price=40.0, short_interest=si_block()), make_inputs(price=200.0)):
        text = fv.format_card(fv.build_card(inp)).lower()
        text = text.replace("not a buy signal", "")
        assert "buy" not in text and "sell" not in text


def test_sources_line_names_finra_settlement_only_when_present():
    with_si = fv.format_card(fv.build_card(make_inputs(short_interest=si_block())))
    without = fv.format_card(fv.build_card(make_inputs()))
    assert "FINRA short interest (settlement 2026-11-13)" in with_si
    assert "FINRA" not in next(l for l in without.splitlines() if l.startswith("Sources:"))


# ---- fake network ------------------------------------------------------------------------

FAKE_FCF = [51000.0, 48000.0, 52000.0, 50000.0]   # median 50500
FAKE_SHARES = 1000.0
FAKE_PRICE = 150.0


class FakeTicker:
    calls = []

    def __init__(self, symbol):
        FakeTicker.calls.append(symbol)
        self.symbol = symbol

    def history(self, period="1d", **kw):
        n = 300
        px = np.linspace(FAKE_PRICE * 0.7, FAKE_PRICE, n)
        return pd.DataFrame({"Close": px}, index=pd.date_range(end="2026-12-04", periods=n, freq="B"))

    @property
    def info(self):
        return {"sharesOutstanding": FAKE_SHARES, "beta": 1.0, "revenueGrowth": 0.04,
                "financialCurrency": "USD"}

    @property
    def cashflow(self):
        cols = pd.date_range(end="2025-12-31", periods=4, freq="YE")[::-1]
        return pd.DataFrame([FAKE_FCF, [55000.0, 52000.0, 56000.0, 54000.0]],
                            index=["Free Cash Flow", "Operating Cash Flow"], columns=cols)

    @property
    def financials(self):
        cols = pd.date_range(end="2025-12-31", periods=4, freq="YE")[::-1]
        rows = {"EBIT": [80000.0, 70000.0, 68000.0, 66000.0], "Tax Rate For Calcs": [0.2] * 4,
                "Total Revenue": [500000.0, 480000.0, 470000.0, 450000.0],
                "Gross Profit": [200000.0, 190000.0, 185000.0, 180000.0],
                "Net Income": [60000.0, 55000.0, 52000.0, 50000.0],
                "Interest Expense": [-4000.0, -4000.0, -4000.0, -4000.0]}
        return pd.DataFrame(list(rows.values()), index=list(rows), columns=cols)

    @property
    def balance_sheet(self):
        cols = pd.date_range(end="2025-12-31", periods=4, freq="YE")[::-1]
        rows = {"Invested Capital": [400000.0, 390000.0, 380000.0, 370000.0],
                "Total Assets": [600000.0, 590000.0, 580000.0, 570000.0],
                "Total Debt": [100000.0, 105000.0, 110000.0, 115000.0],
                "Stockholders Equity": [300000.0, 290000.0, 280000.0, 270000.0],
                "Long Term Debt": [90000.0, 95000.0, 100000.0, 105000.0],
                "Current Assets": [200000.0, 190000.0, 180000.0, 170000.0],
                "Current Liabilities": [100000.0, 100000.0, 100000.0, 100000.0],
                "Ordinary Shares Number": [1000.0, 1000.0, 1000.0, 1000.0]}
        return pd.DataFrame(list(rows.values()), index=list(rows), columns=cols)


class Counter:
    def __init__(self, result=None, exc=None):
        self.n, self.result, self.exc = 0, result, exc

    def __call__(self, *a, **k):
        self.n += 1
        if self.exc:
            raise self.exc
        return self.result


@pytest.fixture
def offline(monkeypatch):
    """Everything network-bound is faked; returns the counters."""
    FakeTicker.calls = []
    monkeypatch.setattr(fv.yf, "Ticker", FakeTicker)
    fx = Counter(1.0)
    monkeypatch.setattr(fv, "fx_rate", fx)
    rows = si_block(ticker="AAA", ticker_dtc=41)["rows"]
    si = Counter((rows, date(2026, 11, 13)))
    monkeypatch.setattr(fv, "fetch_short_interest", si)
    return dict(fx=fx, si=si)


# ---- h. blocked tickers -------------------------------------------------------------------

def test_blocked_ticker_refuses_before_any_network_call(monkeypatch, capsys):
    FakeTicker.calls = []
    monkeypatch.setattr(fv.yf, "Ticker", FakeTicker)
    si = Counter(([], None))
    finra = Counter(exc=AssertionError("FINRA touched"))
    fx = Counter(1.0)
    monkeypatch.setattr(fv, "fetch_short_interest", si)
    monkeypatch.setattr(fv.sr, "find_latest_file", finra)
    monkeypatch.setattr(fv.sr, "real_fetch", finra)
    monkeypatch.setattr(fv, "fx_rate", fx)
    monkeypatch.setattr(fv, "blocked_tickers", lambda: {"ZZBLK"})
    assert fv.main(["ZZBLK"]) == 3
    out = capsys.readouterr().out
    assert "is on the blocked-ticker list" in out and "ZZBLK" in out
    assert "DCF fair value" not in out and "Verdict" not in out
    assert FakeTicker.calls == [] and si.n == 0 and finra.n == 0 and fx.n == 0
    out.encode("ascii")


def test_blocked_ticker_does_not_block_other_tickers_on_the_same_line(monkeypatch, offline, capsys):
    monkeypatch.setattr(fv, "blocked_tickers", lambda: {"ZZBLK"})
    assert fv.main(["ZZBLK", "AAA"]) == 3
    out = capsys.readouterr().out
    assert out.count("DCF fair value:") == 1 and "is on the blocked-ticker list" in out
    assert "ZZBLK" not in FakeTicker.calls and "AAA" in FakeTicker.calls


def test_unreadable_blocked_list_runs_nothing(monkeypatch, capsys):
    def boom():
        raise OSError("unreadable")
    FakeTicker.calls = []
    monkeypatch.setattr(fv.yf, "Ticker", FakeTicker)
    monkeypatch.setattr(fv, "blocked_tickers", boom)
    assert fv.main(["AAA"]) == 2
    assert "cannot read the blocked-ticker list" in capsys.readouterr().out
    assert FakeTicker.calls == []


# ---- l. end to end offline ------------------------------------------------------------------

def test_main_end_to_end_offline(offline, capsys):
    assert fv.main(["AAA"]) == 0
    out = capsys.readouterr().out
    out.encode("ascii")
    for label in LABELS:
        assert label in out, label
    fcf = float(np.median(FAKE_FCF))
    growth, discount = 0.03, 0.045 + 1.0 * 0.05          # clip(0.75 * 0.04) ; RISK_FREE + beta*ERP
    base = pv_per_share(fcf, growth, discount, FAKE_SHARES)
    assert f"base ${base:,.2f}" in out
    g = implied_growth(FAKE_PRICE, fcf, discount, FAKE_SHARES)
    assert g is not None
    assert f"{g:.1%} a year for {STAGE1_YEARS} years" in out
    assert "the model's base case uses 3.0%" in out
    assert f"Price: ${FAKE_PRICE:,.2f}" in out
    assert "ROIC" in out and "Piotroski F-score:" in out
    assert "percentile 40.0" in out and "WARNING" not in out
    assert offline["si"].n == 1
    assert "FINRA short interest (settlement 2026-11-13)" in out


def test_no_short_interest_flag_skips_the_finra_fetch(offline, capsys):
    assert fv.main(["AAA", "--no-short-interest"]) == 0
    out = capsys.readouterr().out
    assert offline["si"].n == 0
    assert "--no-short-interest" in si_line(out) and "n/a" in si_line(out)


def test_short_interest_is_fetched_once_for_several_tickers(offline, capsys):
    assert fv.main(["AAA", "BBB"]) == 0
    assert offline["si"].n == 1
    assert capsys.readouterr().out.count("FAIR VALUE CARD") == 2


# ---- gather resilience ----------------------------------------------------------------------

def test_gather_survives_every_fetch_failing(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(fv.yf, "Ticker", boom)
    monkeypatch.setattr(fv, "fx_rate", boom)
    monkeypatch.setattr(fv, "fetch_short_interest", boom)
    inputs = fv.gather("AAA")
    card = fv.build_card(inputs)
    assert card["verdict"] == "No verdict -- insufficient data"
    text = fv.format_card(card)
    text.encode("ascii")
    for label in LABELS:
        assert label in text, label
    assert "n/a" in si_line(text)


def test_gather_survives_a_failing_short_interest_fetch(offline, monkeypatch, capsys):
    monkeypatch.setattr(fv, "fetch_short_interest", Counter(exc=OSError("FINRA down")))
    assert fv.main(["AAA"]) == 0
    out = capsys.readouterr().out
    assert "FINRA down" in si_line(out) and "n/a" in si_line(out)
    assert "DCF fair value:" in out and "Verdict:" in out


def test_gather_not_applicable_ticker_skips_fundamentals(offline, monkeypatch):
    monkeypatch.setattr(fv, "NOT_APPLICABLE", {"ZZNA": "test entry"})
    inputs = fv.gather("ZZNA", use_short_interest=False)
    assert inputs["base"] is None
    assert fv.build_card(inputs)["verdict"] == "No verdict -- DCF does not apply"


def test_primary_listing_override_is_empty_by_default():
    assert fv.PRIMARY_LISTING_OVERRIDE == {}


def test_gather_primary_listing_override(offline, monkeypatch):
    monkeypatch.setattr(fv, "PRIMARY_LISTING_OVERRIDE", {"ZZADR": "ZZ.PRIM"})
    inputs = fv.gather("ZZADR", use_short_interest=False)
    assert inputs["fund_ticker"] == "ZZ.PRIM"
    assert "ZZ.PRIM" in FakeTicker.calls and "ZZADR" in FakeTicker.calls
    assert "primary listing ZZ.PRIM" in fv.format_card(fv.build_card(inputs))


# ---- the real FINRA reader, with the file fetch faked --------------------------------------

def test_fetch_short_interest_parses_a_radar_format_file(monkeypatch, tmp_path):
    cols = ["accountingYearMonthNumber", "symbolCode", "issueName", "issuerServicesGroupExchangeCode",
            "marketClassCode", "currentShortPositionQuantity", "previousShortPositionQuantity",
            "stockSplitFlag", "averageDailyVolumeQuantity", "daysToCoverQuantity", "revisionFlag",
            "changePercent", "changePreviousNumber", "settlementDate"]
    lines = ["|".join(cols)]
    for sym, dtc in (("AAA", 3.5), ("BBB", 1.2)):
        lines.append("|".join(["202611", sym, "Some Co", "A", "NYSE", "2000000", "0", "", "2000000",
                               str(dtc), "", "0", "0", "2026-11-13"]))
    f = tmp_path / "shrt20261113.csv"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(fv.sr, "find_latest_file", lambda today, cache_dir, *a, **k: (f, [date(2026, 11, 13)]))
    rows, settlement = fv.fetch_short_interest(date(2026, 12, 6))
    assert {r["symbol"] for r in rows} == {"AAA", "BBB"} and settlement == date(2026, 11, 13)
    monkeypatch.setattr(fv.sr, "find_latest_file", lambda today, cache_dir, *a, **k: (None, [date(2026, 11, 30)]))
    with pytest.raises(RuntimeError):
        fv.fetch_short_interest(date(2026, 12, 6))


def test_blocked_ticker_matches_any_spelling(monkeypatch, capsys):
    FakeTicker.calls = []
    monkeypatch.setattr(fv.yf, "Ticker", FakeTicker)
    monkeypatch.setattr(fv, "blocked_tickers", lambda: {"ZZ-B"})
    assert fv.main(["zz.b", " ZZ-B "]) == 3
    assert FakeTicker.calls == []
    assert capsys.readouterr().out.count("is on the blocked-ticker list") == 2


@pytest.mark.parametrize("junk", ["ZZBLK;", "\uff3a\uff3a\uff22\uff2c\uff2b", "../x", "A" * 40, ""])
def test_junk_ticker_is_refused_before_any_fetch(monkeypatch, capsys, junk):
    FakeTicker.calls = []
    monkeypatch.setattr(fv.yf, "Ticker", FakeTicker)
    monkeypatch.setattr(fv, "blocked_tickers", lambda: {"ZZBLK"})
    si = Counter(([], None))
    monkeypatch.setattr(fv, "fetch_short_interest", si)
    assert fv.main([junk]) == 3
    out = capsys.readouterr().out
    assert "is not a valid ticker" in out
    assert FakeTicker.calls == [] and si.n == 0
    out.encode("ascii")


def test_junk_ticker_does_not_stop_the_valid_ones(monkeypatch, offline, capsys):
    assert fv.main(["../x", "AAA"]) == 3
    out = capsys.readouterr().out
    assert out.count("DCF fair value:") == 1
    assert FakeTicker.calls == ["AAA"]


@pytest.mark.parametrize("info, want", [
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 209}, (209.0, "info_all")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 100}, (100.0, "info_all")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 98}, (98.0, "info_all")),       # both borders count
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 1000}, (1000.0, "info_all")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 97.9}, (100.0, "info")),         # fewer than the listed class
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 1000.1}, (100.0, "info")),       # an error, not classes
    ({"impliedSharesOutstanding": 209}, (209.0, "info_all")),
    ({"sharesOutstanding": 0, "impliedSharesOutstanding": 209}, (209.0, "info_all")),
    ({"sharesOutstanding": 100}, (100.0, "info")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": None}, (100.0, "info")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": 0}, (100.0, "info")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": float("nan")}, (100.0, "info")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": True}, (100.0, "info")),
    ({"sharesOutstanding": 100, "impliedSharesOutstanding": "209"}, (100.0, "info")),
    ({"sharesOutstanding": float("inf"), "impliedSharesOutstanding": -5}, (None, None)),
    ({}, (None, None)),
])
def test_the_share_count_is_that_of_all_classes(info, want):
    from core.metrics.valuation_lib import shares_outstanding
    assert shares_outstanding(info) == want


def test_the_value_per_share_divides_by_the_shares_of_all_classes():
    from core.metrics.valuation_lib import dcf, implied_growth
    cf = pd.DataFrame([[100.0, 100.0, 100.0]], index=["Free Cash Flow"],
                      columns=pd.to_datetime(["2025-12-31", "2024-12-31", "2023-12-31"]))
    one = dcf(cf, {"sharesOutstanding": 10.0, "beta": 1.0})
    two = dcf(cf, {"sharesOutstanding": 10.0, "impliedSharesOutstanding": 20.0, "beta": 1.0})
    assert two["per_share"] == pytest.approx(one["per_share"] / 2)
    assert (two["shares"], two["shares_source"]) == (20.0, "info_all") and one["shares_source"] == "info"
    # the growth a price implies is solved with the same count
    assert implied_growth(two["per_share"], two["fcf_base"], two["discount"], two["shares"]) == pytest.approx(two["growth"], abs=1e-5)


def test_main_passes_the_canonical_form_to_gather(monkeypatch, offline, capsys):
    monkeypatch.setattr(fv, "NOT_APPLICABLE", {"ZZ-NA": "test entry"})
    assert fv.main(["zz.na"]) == 0
    out = capsys.readouterr().out
    assert "DCF does not apply" in out
    assert "ZZ-NA" in FakeTicker.calls and "ZZ.NA" not in FakeTicker.calls


def test_footer_and_warning_sentences_are_exact():
    flat = " ".join(fv.format_card(fv.build_card(make_inputs(short_interest=si_block(ticker_dtc=96)))).split())
    assert fv.FOOTER == ("This card is a description, not a signal: nothing here has been shown "
                         "to predict returns.")
    assert fv.FOOTER in flat
    assert ("A warning, not a buy signal: published research found that stocks high on days to cover "
            "did worse on average than similar stocks.") in flat
