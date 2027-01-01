"""
Fair value card -- ONE readable page per ticker that joins the valuation pieces
==========================================================================================
Run: python -m core.metrics.fair_value TICKER [TICKER ...] [--no-short-interest]

Joins, for each ticker: the DCF range (valuation_lib.dcf_range_auto: bear | base | bull), where
the price sits in it, a reverse DCF (what free-cash-flow growth the price implies), quality
(ROIC vs WACC, Piotroski F-score, leverage), a description of the price trend, and the FINRA
short-interest reading from the squeeze radar.

It is a DESCRIPTION, not advice: nothing here has been shown to predict returns. Trend, short
interest and quality never change the verdict line; only the DCF range, the model's own
applicability flag, and the price do.

Three layers, so the logic is testable offline:
  gather(ticker)      all network work (yfinance, FINRA); every fetch in try/except -> missing field
  build_card(inputs)  pure: every number and the verdict
  format_card(card)   pure: ASCII text (the console is cp1252)

Blocked tickers: a ticker on the blocked-ticker list (core.blocked) is refused BEFORE any network
call; the exit code is then 3 (other tickers on the same command line still get their cards).

Exit codes: 0 ok, 3 at least one ticker refused (blocked, or not a valid ticker), 2 blocked-ticker
file unreadable (the list cannot be checked, so nothing is run).
"""

import argparse
import sys
import tempfile
import textwrap
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from core.blocked import blocked_tickers
from core.events.calendar import holidays, load_calendar
from core.metrics import squeeze_radar as sr
from core.symbols import canonical
from core.metrics.valuation_lib import (PRIMARY_LISTING_OVERRIDE, STAGE1_YEARS, TERMINAL_G,
                                        dcf_range_auto, fx_rate, get_fcf_history,
                                        get_revenue_history, implied_growth, leverage_check,
                                        piotroski_score, roic_check, trend_metrics,
                                        share_count, shares_outstanding)

# tickers the DCF does not apply to (ticker -> reason); empty by default
NOT_APPLICABLE: dict[str, str] = {}

CALENDAR_FILE = Path(__file__).resolve().parents[2] / "config" / "calendar.csv"
SI_WARN_PERCENTILE = 90.0   # "top tenth by days to cover": a percentile of 90 or more

V_NA = "No verdict -- DCF does not apply"
V_NEGATIVE = "No verdict -- free cash flow is negative"
V_NO_DATA = "No verdict -- insufficient data"
V_NOT_APPLICABLE = "No verdict -- model not applicable"
V_UNDER = "UNDERVALUED"
V_OVER = "Overvalued"
V_INSIDE = "Inside range -- no confident call"

FOOTER = ("This card is a description, not a signal: nothing here has been shown to predict "
          "returns.")
RULE = "-" * 78


def _radar_universe_limits():
    """The radar's own default universe filters (min average daily volume, min short position),
    read from its argument parser so they cannot drift from the radar."""
    args = sr.build_parser().parse_args([])
    return args.min_adv, args.min_short, args.include_funds


def _err(exc):
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:140]


def fetch_short_interest(today=None):
    """(all_rows, settlement_date) from the newest FINRA biweekly file, via the radar's own
    find_latest_file (newest candidate first) and parse_short_interest. Downloads go to the
    radar's default cache folder, <tempdir>/squeeze_radar_cache, so a file is fetched once.
    The settlement days skip the holidays typed in config/calendar.csv; when that file cannot be
    read, only weekends are skipped.
    Raises if no file can be had; gather turns that into a missing field."""
    today = today or date.today()
    cache_dir = Path(tempfile.gettempdir()) / "squeeze_radar_cache"
    try:
        hol = holidays(load_calendar(CALENDAR_FILE))
    except Exception:
        hol = set()
    path, tried = sr.find_latest_file(today, cache_dir, hol=hol)
    if path is None:
        raise RuntimeError("no FINRA file could be downloaded; dates tried: "
                           + ", ".join(d.strftime("%Y%m%d") for d in tried))
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    rows, _skipped, _total = sr.parse_short_interest(text)
    settlement = tried[-1] if tried else None
    if rows and rows[0].get("settlement"):
        settlement = sr.parse_any_date(rows[0]["settlement"]) or settlement
    return rows, settlement


# ---------------------------------------------------------------- layer 1: gather (network)

# the one row of each yearly statement that the valuation reads
STATEMENT_ROWS = {"cashflow": ("Free Cash Flow", get_fcf_history),
                  "financials": ("Total Revenue", get_revenue_history)}


def _row(name, frame):
    """{fiscal year end: figure} of the statement's row, in the reporting currency; None when the
    request got no answer. The library does not say so: it then gives a table without any year."""
    if frame is None or len(frame.columns) == 0 and not isinstance(frame.columns, pd.DatetimeIndex):
        return None
    try:
        return {d.date().isoformat(): float(v) for d, v in STATEMENT_ROWS[name][1](frame).items()}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}                       # no such row, or nothing that could be compared


def _with_known(frames, known, currency, today):
    """(the two statements, their rows, the name of the one that was filled in or None).

    When one request got no answer, its row comes from `known`, the rows of an earlier fetch, if all
    of this holds: the other statement is still the one of that fetch to the last figure, the kept row
    ends in the same fiscal year as it, that year's end is less than a year ago, and the reporting
    currency is the one of that fetch. The source can have the new year of one statement weeks before
    the other's, so once another year is over the lost statement may be a newer one. What this does not
    see: within that year, a change at the source in the lost statement alone."""
    rows = {name: _row(name, frame) for name, frame in frames.items()}
    lost = [name for name, row in rows.items() if row is None]
    known = known if isinstance(known, dict) else {}
    if len(lost) != 1:
        return frames, rows, None
    name = lost[0]
    kept, other = known.get(name), next(n for n in rows if n != name)
    if (not kept or not isinstance(kept, dict) or not rows[other] or rows[other] != known.get(other)
            or max(kept) != max(rows[other]) or known.get("currency") != currency
            or (today - date.fromisoformat(max(kept))).days >= 365):
        return frames, rows, None
    row = pd.Series(kept, dtype=float)
    row.index = pd.DatetimeIndex(row.index)
    frame = row.sort_index(ascending=False).to_frame(STATEMENT_ROWS[name][0]).T
    return {**frames, name: frame}, {**rows, name: kept}, name


def gather(ticker, use_short_interest=True, _si_cache=None, *, history=True, ticker_factory=None,
           known=None, today=None):
    """Everything the card needs, from the network. Never raises: a failed fetch leaves its field
    empty and a note in inputs["errors"]. `_si_cache` (a dict) lets main fetch FINRA once for
    several tickers.

    history=False skips the two-year price history (price and closes stay empty), for a caller
    that keeps only the fundamentals. `ticker_factory` builds the yfinance Ticker objects; the
    default is yf.Ticker, looked up at call time. `known` is the `statements` of an earlier result:
    the valuation uses it for a statement whose request got no answer (_with_known), as of `today`
    (default: the day of the call). `statement_kept` names that statement if the result rests on it."""
    make_ticker = ticker_factory or yf.Ticker
    t = str(ticker).strip().upper()
    fund_tk = PRIMARY_LISTING_OVERRIDE.get(t, t)
    errors = {}
    inputs = dict(ticker=t, date=date.today().isoformat(), price=None, closes=[],
                  base=None, bull=None, bear=None, meta=None,
                  roic=None, piotroski=None, leverage=None,
                  short_interest=dict(enabled=bool(use_short_interest), rows=None,
                                      settlement=None, error=None),
                  errors=errors, fund_ticker=fund_tk, fx=1.0, fin_ccy=None,
                  shares=None, shares_all=None, info_read=False, quote_type=None,
                  statements=None, statement_kept=None)

    # price + 2y history (trend)
    price_tk = None
    if history:
        try:
            price_tk = make_ticker(t)
            hist = price_tk.history(period="2y")["Close"].dropna()
            closes = [float(x) for x in hist.to_numpy(dtype=float)]
            inputs["closes"] = closes
            if closes and np.isfinite(closes[-1]) and closes[-1] > 0:
                inputs["price"] = closes[-1]
        except Exception as e:
            errors["price"] = _err(e)

    # fundamentals -- primary listing, USD conversion
    if t not in NOT_APPLICABLE:
        tf = None
        try:
            tf = price_tk if (fund_tk == t and price_tk is not None) else make_ticker(fund_tk)
            info = tf.info
            inputs["quote_type"] = info.get("quoteType")
            if fund_tk == t:            # another listing's counts are not this ticker's
                inputs["shares"] = share_count(info.get("sharesOutstanding"))
                inputs["shares_all"], inputs["info_read"] = shares_outstanding(info, tf)[0], True
            fin_ccy = info.get("financialCurrency") or "USD"
            fx = (fx_rate(fin_ccy, "USD") if ticker_factory is None
                  else fx_rate(fin_ccy, "USD", ticker_factory=ticker_factory))
            inputs["fin_ccy"], inputs["fx"] = fin_ccy, fx
            frames, rows, kept = _with_known({"cashflow": tf.cashflow, "financials": tf.financials},
                                             known, fin_ccy, today or date.today())
            inputs["statements"] = {**rows, "currency": fin_ccy}
            cf, fin = frames["cashflow"], frames["financials"]
            cf_usd = cf * fx if fx != 1.0 else cf
            fin_usd = fin * fx if fx != 1.0 else fin
            if fx != 1.0 and info.get("totalRevenue"):      # in the reporting currency as well
                try:
                    info = dict(info, totalRevenue=float(info["totalRevenue"]) * fx)
                except (TypeError, ValueError):
                    pass            # no number: only the method for cyclicals reads it, and raises
            base, bull, bear, meta = dcf_range_auto(cf_usd, fin_usd, info, ticker=tf)
            inputs.update(base=base, bull=bull, bear=bear, meta=meta)
            # only the method for cyclicals reads the revenue
            if base is not None and (kept == "cashflow" or meta["method"] == "normalized"):
                inputs["statement_kept"] = kept
        except Exception as e:
            errors["dcf"] = _err(e)
        if tf is not None:
            if isinstance(inputs["base"], dict):
                try:
                    inputs["roic"] = roic_check(tf, inputs["base"]["discount"], inputs["fx"])
                except Exception as e:
                    errors["roic"] = _err(e)
            try:
                inputs["piotroski"] = piotroski_score(tf)
            except Exception as e:
                errors["piotroski"] = _err(e)
            try:
                inputs["leverage"] = leverage_check(tf)
            except Exception as e:
                errors["leverage"] = _err(e)

    # FINRA short interest, once per run
    if use_short_interest:
        cache = _si_cache if _si_cache is not None else {}
        if "result" not in cache:
            try:
                rows, settlement = fetch_short_interest(date.today())
                cache["result"] = (rows, settlement, None)
            except Exception as e:
                cache["result"] = (None, None, _err(e))
        rows, settlement, err = cache["result"]
        inputs["short_interest"].update(rows=rows, settlement=settlement, error=err)
    return inputs


# ---------------------------------------------------------------- layer 2: build_card (pure)

def _positive(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if np.isfinite(v) and v > 0 else None


def _verdict(ticker, base, meta, price, lo, hi):
    """Where price sits against the model's range, in the card's own words. Only the DCF
    range, the model's own applicability flag and the price enter. Order: a ticker the DCF does
    not apply to; the base's own sentinel (negative FCF, no data) -- dcf_range_auto reports
    candidate_ok False for those too, so they must be read first or their strings could never
    appear; then candidate_ok False, which wins over any price."""
    if ticker in NOT_APPLICABLE:
        return V_NA
    if isinstance(base, str) and base == "negative_fcf":
        return V_NEGATIVE
    if not isinstance(base, dict):
        return V_NO_DATA
    if isinstance(meta, dict) and meta.get("candidate_ok") is False:
        return V_NOT_APPLICABLE
    if price is None:
        return V_NO_DATA
    if price < lo:
        return V_UNDER
    if price > hi:
        return V_OVER
    return V_INSIDE


def _short_interest_block(ticker, si, universe_limits):
    out = dict(status="n/a", reason="", dtc=None, percentile=None, settlement=None,
               warning=False, universe_n=None, in_universe=None, file_read=False)
    si = si or {}
    if not si.get("enabled", False):
        out["reason"] = "switched off with --no-short-interest"
        return out
    rows = si.get("rows")
    if rows is None:
        out["reason"] = f"FINRA file unavailable: {si.get('error') or 'not fetched'}"
        return out
    out["file_read"] = True
    settle = si.get("settlement")
    settle_txt = settle.isoformat() if hasattr(settle, "isoformat") else (str(settle) if settle else None)
    out["settlement"] = settle_txt

    by_symbol = {}
    for r in rows:
        by_symbol.setdefault(r["symbol"], r)         # first row per symbol, as the radar does
    row = None
    for sym in (ticker, ticker.replace("-", "."), ticker.replace(".", "-")):
        row = by_symbol.get(sym)
        if row is not None:
            break
    if row is None:
        out["reason"] = (f"{ticker} is not in the FINRA file"
                         + (f" for settlement {settle_txt}" if settle_txt else ""))
        return out
    min_adv, min_short, include_funds = universe_limits
    universe = sr.filter_universe(rows, min_adv, min_short, include_funds)
    if not universe:
        out["reason"] = "the radar's universe is empty in this file"
        return out
    pct = sr.percentile(row["dtc"], [r["dtc"] for r in universe])
    if out["settlement"] is None and row.get("settlement"):
        out["settlement"] = row["settlement"]
    out.update(status="ok", dtc=float(row["dtc"]), percentile=float(pct),
               warning=bool(pct >= SI_WARN_PERCENTILE), universe_n=len(universe),
               in_universe=bool(sr.in_universe(row, min_adv, min_short, include_funds)))
    return out


def build_card(inputs):
    """Pure. Turns what gather returned into a plain dict of numbers and strings."""
    t = str(inputs.get("ticker", "")).strip().upper()
    price = _positive(inputs.get("price"))
    base, bull, bear = inputs.get("base"), inputs.get("bull"), inputs.get("bear")
    meta = inputs.get("meta")
    fund_ticker = inputs.get("fund_ticker") or t

    card = dict(ticker=t, date=inputs.get("date") or date.today().isoformat(), price=price,
                errors=dict(inputs.get("errors") or {}))

    # DCF range
    dcf = dict(available=False, bear=None, base=None, bull=None, method=None, confidence=None,
               reason=None, fund_ticker=fund_ticker, fin_ccy=inputs.get("fin_ccy"), fx=inputs.get("fx"))
    lo = hi = None
    if isinstance(base, dict):
        vals = sorted(v["per_share"] for v in (base, bull, bear) if isinstance(v, dict))
        lo, hi = vals[0], vals[-1]
        dcf.update(available=True, bear=lo, base=base["per_share"], bull=hi)
    if isinstance(meta, dict):
        dcf.update(method=meta.get("method"), confidence=meta.get("confidence"),
                   reason=meta.get("reason"))
    card["dcf"] = dcf

    # position in range, price against base
    pos = vs_base = None
    if dcf["available"] and price is not None:
        if hi > lo:
            pos = (price - lo) / (hi - lo) * 100.0
        if dcf["base"] > 0:
            vs_base = (price / dcf["base"] - 1.0) * 100.0
    card["position_in_range"], card["vs_base"] = pos, vs_base

    card["verdict"] = _verdict(t, base, meta, price, lo, hi)

    # reverse DCF
    if isinstance(base, dict) and t not in NOT_APPLICABLE:
        if price is None:
            rev = dict(status="omitted", implied=None, model_growth=base.get("growth"),
                       reason="no usable price")
        else:
            g = implied_growth(price, base["fcf_base"], base["discount"], base["shares"])
            rev = dict(status="solved" if g is not None else "unsolvable", implied=g,
                       model_growth=base.get("growth"), reason=None)
    else:
        rev = dict(status="omitted", implied=None, model_growth=None,
                   reason="no base case to solve against; the verdict line says why")
    card["reverse"] = rev

    # quality
    roic = inputs.get("roic")
    pio = inputs.get("piotroski")
    lev = inputs.get("leverage")
    card["quality"] = dict(
        roic=dict(roic=roic["roic"], wacc=roic["wacc"], creates_value=bool(roic["creates_value"]))
        if isinstance(roic, dict) else None,
        piotroski=(pio[0], pio[1]) if pio else None,
        leverage=dict(flags=list(lev.get("flags") or []), de=lev.get("de"), coverage=lev.get("coverage"))
        if isinstance(lev, dict) else None)

    # trend (description only)
    card["trend"] = trend_metrics(inputs.get("closes") if inputs.get("closes") is not None else [])

    # short interest (description only)
    card["short_interest"] = _short_interest_block(t, inputs.get("short_interest"),
                                                   _radar_universe_limits())
    return card


# ---------------------------------------------------------------- layer 3: format_card (pure)

def _pct(x, signed=False):
    if x is None or x != x:
        return "n/a"
    return f"{x:+.1f}%" if signed else f"{x:.1f}%"


def format_refusal(ticker, today=None):
    today = today or date.today().isoformat()
    return "\n".join([
        "=" * 78,
        f"FAIR VALUE CARD  {ticker}  {today}",
        f"{ticker} is on the blocked-ticker list. No valuation is shown.",
        "=" * 78,
    ])


def format_card(card):
    L = []
    L.append("=" * 78)
    L.append(f"FAIR VALUE CARD  {card['ticker']}  {card['date']}")
    si = card["short_interest"]
    src = "Yahoo Finance fundamentals and prices"
    if si["file_read"]:
        src += (f"; FINRA short interest (settlement {si['settlement']})" if si["settlement"]
                else "; FINRA short interest (settlement date unknown)")
    L.append(f"Sources: {src}")
    if card["errors"]:
        L.append("Fetch problems: " + "; ".join(f"{k}: {v}" for k, v in card["errors"].items()))
    L.append(RULE)

    # 2. price
    L.append(f"Price: ${card['price']:,.2f}" if card["price"] is not None else "Price: n/a")

    # 3. DCF range
    d = card["dcf"]
    if d["available"]:
        L.append(f"DCF fair value: bear ${d['bear']:,.2f} | base ${d['base']:,.2f} | bull ${d['bull']:,.2f}"
                 " per share")
        L.append(f"  method: {d['method'] or 'n/a'}; confidence: {d['confidence'] or 'n/a'}")
        notes = []
        if d["reason"]:
            notes.append(d["reason"])
        if d["fund_ticker"] != card["ticker"]:
            notes.append(f"fundamentals from primary listing {d['fund_ticker']}")
        if d["fin_ccy"] and d["fin_ccy"] != "USD":
            notes.append(f"financials converted from {d['fin_ccy']} at {d['fx']:.4f}")
        if notes:
            L.append(textwrap.fill("; ".join(notes), width=78, initial_indent="  note: ",
                                   subsequent_indent="        "))
    else:
        L.append("DCF fair value: n/a")
        if d["method"] or d["reason"]:
            L.append(textwrap.fill(f"method: {d['method'] or 'n/a'}; {d['reason'] or ''}", width=78,
                                   initial_indent="  ", subsequent_indent="  "))

    # 4. position
    L.append(f"Position in range: {_pct(card['position_in_range'])} (0% = bear value, 100% = bull "
             f"value); price vs base: {_pct(card['vs_base'], signed=True)}")

    # 5. verdict
    L.append(f"Verdict: {card['verdict']}")

    # 6. reverse DCF
    r = card["reverse"]
    if r["status"] == "solved":
        L.append(f"Reverse DCF: price implies free cash flow growth of {r['implied']:.1%} a year for "
                 f"{STAGE1_YEARS} years (then {TERMINAL_G:.1%}); the model's base case uses "
                 f"{r['model_growth']:.1%}")
    elif r["status"] == "unsolvable":
        L.append("Reverse DCF: price is outside what the model can solve for (growth between -50% "
                 "and +100%)")
    else:
        L.append(f"Reverse DCF: omitted -- {r['reason']}")

    # 7. quality
    q = card["quality"]
    L.append("Quality:")
    if q["roic"]:
        ro = q["roic"]
        L.append(f"  ROIC vs WACC: ROIC {ro['roic']:.1%}, WACC {ro['wacc']:.1%} -- "
                 + ("creates value" if ro["creates_value"] else "does not create value (value-trap risk)"))
    else:
        L.append("  ROIC vs WACC: n/a")
    L.append(f"  Piotroski F-score: {q['piotroski'][0]} of {q['piotroski'][1]}" if q["piotroski"]
             else "  Piotroski F-score: n/a")
    if q["leverage"] is None:
        L.append("  Leverage flags: n/a")
    else:
        L.append("  Leverage flags: " + ("; ".join(q["leverage"]["flags"]) if q["leverage"]["flags"] else "none"))

    # 8. trend
    tr = card["trend"]
    if tr["state"] == "n/a":
        L.append("Trend (description only, not a signal): n/a (needs 253 daily closes)")
    else:
        r2 = f"{tr['trend_r2']:.2f}" if tr["trend_r2"] == tr["trend_r2"] else "n/a"
        L.append(f"Trend (description only, not a signal): {tr['state']}; price vs 200-day average "
                 f"{tr['vs_200d']:+.1%}; 12-1 month momentum {tr['mom_12_1']:+.1%}; trend R2 {r2}")

    # 9. short interest
    if si["status"] != "ok":
        L.append(f"Short interest: n/a ({si['reason']})")
    else:
        line = (f"Short interest: days to cover {si['dtc']:.2f}; percentile {si['percentile']:.1f} in the "
                f"radar's universe ({si['universe_n']} stocks); settlement {si['settlement'] or 'unknown'}")
        if si["warning"]:
            line += "; WARNING: top tenth by days to cover"
        L.append(line)
        if si["in_universe"] is False:
            L.append("  (this ticker itself is outside the radar's universe filters)")
        if si["warning"]:
            L.append("  A warning, not a buy signal: published research found that stocks high on "
                     "days to cover did worse on average than similar stocks.")

    # 10. footer
    L.append(RULE)
    L.append(textwrap.fill(FOOTER, width=78))
    L.append("=" * 78)
    return "\n".join(L).encode("ascii", "replace").decode("ascii")


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Fair value card: DCF range, reverse DCF, quality, trend, "
                                             "short interest. A description; gates nothing.")
    ap.add_argument("tickers", nargs="+", help="one or more tickers")
    ap.add_argument("--no-short-interest", action="store_true", help="skip the FINRA short-interest lookup")
    args = ap.parse_args(argv)

    try:
        blocked = blocked_tickers()
    except Exception as e:
        print(f"cannot read the blocked-ticker list ({_err(e)}); it cannot be checked, so "
              "nothing was run")
        return 2

    rc = 0
    si_cache = {}
    for raw in args.tickers:
        try:
            t = canonical(raw)            # 'brk.b' and 'BRK-B' are the same name
        except ValueError:
            # junk is refused before any fetch or file path, never passed on as typed
            print(f"{ascii(str(raw)[:20])} is not a valid ticker; nothing was fetched for it.")
            print()
            rc = 3
            continue
        if t in blocked:          # BEFORE any network call
            print(format_refusal(t))
            print()
            rc = 3
            continue
        inputs = gather(t, use_short_interest=not args.no_short_interest, _si_cache=si_cache)
        print(format_card(build_card(inputs)))
        print()
    return rc


if __name__ == "__main__":
    sys.exit(main())
