"""Tests for the cyclical valuation path in valuation_lib.

Run: python -B -X utf8 -m pytest tests/test_valuation_cyclical.py -q

Synthetic data only -- no network. A test that needs yfinance to be up is a test
that fails for reasons unrelated to the code, and this suite exists to catch
regressions in the normalization arithmetic, not in Yahoo's uptime.

The cases are three invented companies: a cyclical one with a loss year, and two steady ones.
"""

import pandas as pd

from core.metrics.valuation_lib import (dcf, dcf_range, dcf_normalized, dcf_range_auto,
                                        cyclicality, fcf_margin_history, TERMINAL_G)


def frames(fcf, revenue, dates=None):
    """Build (cashflow, financials) frames shaped like yfinance's: most-recent-first columns."""
    n = len(fcf)
    if dates is None:
        dates = pd.to_datetime([f"{2025 - i}-12-31" for i in range(n)])
    cf = pd.DataFrame([fcf], index=["Free Cash Flow"], columns=dates)
    fin = pd.DataFrame([revenue], index=["Total Revenue"], columns=dates)
    return cf, fin


def info(**kw):
    base = dict(sharesOutstanding=1_000_000_000, beta=1.0, revenueGrowth=0.05,
                earningsGrowth=0.05)
    base.update(kw)
    return base


# Invented fixtures (dollars in billions, scaled to units the DCF can divide by shares), most
# recent year first: a cyclical company with a loss year, and two steady ones.
B = 1e9
CYC_FCF = [3.0 * B, 1.0 * B, -2.0 * B, 4.0 * B]
CYC_REV = [50.0 * B, 35.0 * B, 22.0 * B, 42.0 * B]
STEADY_FCF = [3.0 * B, 2.8 * B, 5.0 * B, 5.2 * B]
STEADY_REV = [30.0 * B, 29.0 * B, 28.0 * B, 27.0 * B]
CALM_FCF = [6.0 * B, 6.5 * B, 5.0 * B, 5.5 * B]
CALM_REV = [20.0 * B, 19.5 * B, 18.5 * B, 18.0 * B]


# ---- cyclicality detector ---------------------------------------------------------------

def test_fcf_with_a_loss_year_is_flagged_cyclical():
    cf, _ = frames(CYC_FCF, CYC_REV)
    c = cyclicality(cf)
    assert c and c["is_cyclical"], c


def test_the_flag_cites_the_sign_flip():
    cf, _ = frames(CYC_FCF, CYC_REV)
    c = cyclicality(cf)
    assert c and c["sign_flip"] is True, c


def test_steady_fcf_is_not_cyclical():
    cf, _ = frames(STEADY_FCF, STEADY_REV)
    c = cyclicality(cf)
    assert c and not c["is_cyclical"], c


def test_calm_fcf_is_not_cyclical():
    cf, _ = frames(CALM_FCF, CALM_REV)
    c = cyclicality(cf)
    assert c and not c["is_cyclical"], c


def test_all_positive_but_wide_swinging_fcf_is_cyclical_on_spread():
    # dispersion without a sign flip: all positive, but a 10x swing peak-to-trough
    cf, _ = frames([4.0 * B, 1.0 * B, 0.4 * B, 3.5 * B], [20 * B] * 4)
    c = cyclicality(cf)
    assert c and c["is_cyclical"] and c["sign_flip"] is False, c


def test_a_single_year_of_fcf_cannot_be_judged():
    cf, _ = frames([1.0 * B], [10 * B])
    c = cyclicality(cf)
    assert c is not None and c["n"] == 1 and not c["is_cyclical"], c


# ---- fcf_margin_history -----------------------------------------------------------------

def test_margins_are_computed_per_matching_fiscal_date():
    cf, fin = frames(CYC_FCF, CYC_REV)
    m = fcf_margin_history(cf, fin)
    assert m is not None and len(m) == 4, m


def test_the_median_fcf_margin():
    cf, fin = frames(CYC_FCF, CYC_REV)
    m = fcf_margin_history(cf, fin)
    # margins 6.0%, 2.86%, -9.09%, 9.52%: the median is the mean of the middle two
    assert m is not None and abs(float(m.median()) - 0.044286) < 1e-4, m


def test_non_matching_fiscal_dates_are_dropped_not_mis_paired():
    cf, fin = frames([1.0 * B, 2.0 * B], [10 * B, 20 * B],
                     dates=pd.to_datetime(["2025-12-31", "2024-12-31"]))
    fin.columns = pd.to_datetime(["2025-12-31", "2023-12-31"])  # one date does not line up
    m = fcf_margin_history(cf, fin)
    assert m is not None and len(m) == 1, m


# ---- dcf_normalized: margin x revenue, not median dollars --------------------------------

def test_flat_revenue_normalized_base_equals_the_median_dollar_fcf():
    cf, fin = frames([20.0, -10.0, 5.0, 25.0], [100.0] * 4)
    d = dcf_normalized(cf, fin, info(totalRevenue=100.0))
    assert isinstance(d, dict) and abs(d["fcf_base"] - 12.5) < 1e-9, d


def growing_revenue():
    cf, fin = frames([40.0, -15.0, 5.0, 12.5], [200.0, 150.0, 100.0, 50.0])
    return cf, fin, dcf_normalized(cf, fin, info(totalRevenue=200.0))


def test_growing_revenue_median_fcf_margin_is_12_5_percent():
    _, _, d = growing_revenue()
    assert isinstance(d, dict) and abs(d["margin"] - 0.125) < 1e-9, d


def test_growing_revenue_normalized_base_tracks_revenue():
    # 0.125 x 200 = 25.0 (the median dollar FCF would be 8.75)
    _, _, d = growing_revenue()
    assert isinstance(d, dict) and abs(d["fcf_base"] - 25.0) < 1e-9, d


def test_normalized_path_does_not_use_the_clipped_analyst_growth():
    _, _, d = growing_revenue()
    assert isinstance(d, dict) and abs(d["growth"] - TERMINAL_G) < 1e-9, d


def test_median_revenue_base_values_lower_than_current_revenue_base_here():
    cf, fin, d = growing_revenue()
    d_med = dcf_normalized(cf, fin, info(totalRevenue=200.0), revenue_base="median")
    assert isinstance(d_med, dict) and abs(d_med["fcf_base"] - 15.625) < 1e-9, d_med  # 0.125 x 125
    assert isinstance(d, dict) and d["per_share"] > d_med["per_share"]


def test_all_negative_fcf_margins_give_the_negative_fcf_sentinel():
    # a real finding, not missing data
    cf, fin = frames([-5.0, -8.0, -3.0, -6.0], [100.0] * 4)
    assert dcf_normalized(cf, fin, info(totalRevenue=100.0)) == "negative_fcf"


# ---- confidence gate ---------------------------------------------------------------------

def cyclical_meta():
    cf, fin = frames(CYC_FCF, CYC_REV)
    return dcf_range_auto(cf, fin, info(totalRevenue=100.0 * B, beta=1.8))[3]


def test_a_cyclical_routes_to_the_normalized_method():
    assert cyclical_meta()["method"] == "normalized"


def test_its_normalization_is_low_confidence():
    assert cyclical_meta()["confidence"] == "low"


def test_low_confidence_blocks_the_candidate_flag():
    assert cyclical_meta()["candidate_ok"] is False


def test_meta_says_why_in_words():
    meta = cyclical_meta()
    assert isinstance(meta.get("reason"), str) and len(meta["reason"]) > 10, meta


def test_a_steady_company_routes_to_the_standard_method_and_stays_eligible():
    cf, fin = frames(CALM_FCF, CALM_REV)
    base, bull, bear, meta = dcf_range_auto(cf, fin, info(totalRevenue=20.5 * B, beta=0.5))
    assert meta["method"] == "standard", meta
    assert meta["candidate_ok"] is True, meta


def test_the_standard_route_still_returns_a_usable_bear_base_bull():
    cf, fin = frames(CALM_FCF, CALM_REV)
    out = dcf_range_auto(cf, fin, info(totalRevenue=20.5 * B, beta=0.5))[:3]
    assert all(isinstance(x, dict) for x in out)


def test_a_cyclical_whose_cycle_position_is_locatable_is_not_auto_blocked():
    cf, fin = frames([4.0, 1.0, 0.4, 3.5], [20.0, 19.0, 18.5, 19.5])
    base, bull, bear, meta = dcf_range_auto(cf, fin, info(totalRevenue=20.0))
    assert meta["method"] == "normalized" and meta["candidate_ok"] is True, meta


# ---- dcf(): share count fallback (info omits the count) -----------------------------------

class FakeTicker:
    def __init__(self, shares):
        self.balance_sheet = pd.DataFrame(
            [[shares, shares]], index=["Ordinary Shares Number"],
            columns=pd.to_datetime(["2025-12-31", "2024-12-31"]))


def no_share_count():
    i = info()
    del i["sharesOutstanding"]
    return i


def test_missing_shares_outstanding_with_no_fallback_still_returns_none():
    cf, _ = frames([10.0] * 4, [100.0] * 4)
    assert dcf(cf, no_share_count()) is None


def test_balance_sheet_share_count_is_used_when_info_omits_it():
    cf, _ = frames([10.0] * 4, [100.0] * 4)
    d = dcf(cf, no_share_count(), ticker=FakeTicker(500_000_000))
    assert isinstance(d, dict) and d["shares"] == 500_000_000, d


def test_the_fallback_marks_where_the_share_count_came_from():
    cf, _ = frames([10.0] * 4, [100.0] * 4)
    d = dcf(cf, no_share_count(), ticker=FakeTicker(500_000_000))
    assert isinstance(d, dict) and d.get("shares_source") == "balance_sheet", d


def test_info_share_count_still_wins_when_present():
    cf, _ = frames([10.0] * 4, [100.0] * 4)
    d = dcf(cf, info(), ticker=FakeTicker(500_000_000))
    assert isinstance(d, dict) and d["shares"] == 1_000_000_000 and d.get("shares_source") == "info", d


# ---- backwards compatibility -------------------------------------------------------------

def test_dcf_range_still_works_with_the_original_two_arg_signature():
    cf, _ = frames(STEADY_FCF, STEADY_REV)
    assert all(isinstance(x, dict) for x in dcf_range(cf, info()))
