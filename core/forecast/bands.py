"""Percent bands around zero drift, and the forecast record a nightly log would store."""

import math

import pandas as pd

from core.forecast.har import HORIZONS, baseline_sigma, har_sigma
from core.metrics.risk import log_returns

Z68 = 0.87      # not the normal 1.0, which held 74% instead of 68% (README, Method)
Z95 = 1.96


def band(sigma: float, z: float) -> tuple[float, float]:
    """Percent-return band (lo, hi) = (exp(-z sigma) - 1, exp(z sigma) - 1).

    lo is negative and hi positive; the band is symmetric in log space.
    """
    return math.expm1(-z * sigma), math.expm1(z * sigma)


def _bands(sigma: float) -> dict[str, float] | None:
    try:
        lo68, hi68 = band(sigma, Z68)
        lo95, hi95 = band(sigma, Z95)
    except OverflowError:
        return None
    out = {"lo68": lo68, "hi68": hi68, "lo95": lo95, "hi95": hi95}
    return out if all(math.isfinite(v) for v in out.values()) else None


def make_forecast(closes: pd.Series) -> dict[int, dict] | None:
    """Forecast per horizon (keys 5 and 21) from adjusted closes, or None when fewer
    than 22 usable closes remain (a NaN, infinite or non-positive close is dropped).

    Each value holds sigma, lo68, hi68, lo95, hi95 (the HAR model), the same five
    with a base_ prefix (flat 21-day volatility), and fallback: 1 when the model could
    not be used and sigma equals base_sigma, else 0. All values are finite.
    """
    r = log_returns(closes).to_numpy()
    out: dict[int, dict] = {}
    for h in HORIZONS:
        base = baseline_sigma(r, h)
        base_bands = _bands(base) if base is not None else None
        if base_bands is None:
            return None
        sigma = har_sigma(r, h)
        bands = _bands(sigma) if sigma is not None else None
        fallback = int(bands is None)
        if bands is None:
            sigma, bands = base, base_bands
        rec = {"sigma": float(sigma), **bands, "base_sigma": float(base)}
        rec.update({f"base_{k}": v for k, v in base_bands.items()})
        rec["fallback"] = fallback
        out[h] = rec
    return out
