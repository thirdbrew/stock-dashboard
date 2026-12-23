"""Crypto panel: how a ticker's daily returns moved together with a bitcoin fund's, in the past.

The block holds the fit of core.metrics.rates.rate_sensitivity against the bitcoin measure
(derived numbers only, no price level) and the role the ticker plays: the measure itself, the
benchmark (one factor: it is not regressed on itself), or any other ticker (two factors: the
bitcoin fund and the benchmark). The logic is the one of the rates block: panels.sensitivity_block.
"""

import json

from panels import CRYPTO_PROXY, Panel, TickerContext, finish, page_template, sensitivity_block

ID, TITLE = "crypto", "Crypto"

REASON_PROXY = "this fund is the bitcoin measure itself"
REASON_UNAVAILABLE = "bitcoin measure unavailable"


def compute(ctx: TickerContext) -> dict | None:
    return finish(sensitivity_block(ctx, CRYPTO_PROXY, ctx.crypto_closes, REASON_PROXY,
                                    REASON_UNAVAILABLE))


# The sentences the panel shows that are fixed. Tests and documents quote them; the script below
# carries each of them verbatim (placed where the markers __NOTE__ and so on stand).
NOTE = ("Funds that each hold one coin, priced on the stock exchange's own sessions. A fund does "
        "not trade when the exchange is closed, and its price can differ from the coin's. A "
        "description of the past: nothing here says what a coin does next.")
LOADING = "Loading the crypto funds."
FUNDS_FAILED = "The crypto funds could not be loaded."
NO_FUNDS = "No crypto fund is in this build."
STALE_FUNDS = ("The crypto funds file is from a different session than this page and is not "
               "shown; reload the page to see it.")
BETA_TEXT = ("Bitcoin beta: the ticker's average move, in percent, on a day the bitcoin fund "
             "(IBIT) rose 1%, with the market's move held fixed (the benchmark's own row has no "
             "market term: the fund alone). Ordinary least squares on daily log returns over the "
             "last 252 sessions the series share; the t-statistic uses standard errors robust to "
             "changing volatility. A positive bitcoin beta means that, for the same move of the "
             "market, the ticker tended to do better on days the fund rose; it is not the "
             "ticker's plain direction on those days. With about 250 sessions a t-statistic "
             "smaller than about 2 in size is not distinguishable from no relation, and among "
             "eight unrelated rows one such size turns up by chance about one time in three.")

FUND_HEADS = ["Fund", "Holds", "Last session", "1 month", "3 months", "12 months",
              "Volatility 1y", "Worst fall 1y", "68% range, 5 sessions"]
FIT_HEADS = ["Ticker", "Bitcoin beta", "t-statistic", "Market beta", "R squared", "Sessions"]

# The funds file (data/crypto.json) is read with SD.load. Its table is drawn into a holder made by
# this draw; an answer that comes when the holder is no longer in this panel's body, or no longer in
# the document, or when the panel has been drawn again since, draws nothing.
_SCRIPT = r"""
  var NOTE = __NOTE__;
  var LOADING = __LOADING__;
  var FUNDS_FAILED = __FUNDS_FAILED__;
  var NO_FUNDS = __NO_FUNDS__;
  var STALE_FUNDS = __STALE_FUNDS__;
  var BETA_TEXT = __BETA_TEXT__;
  var FUND_HEADS = __FUND_HEADS__;
  var FIT_HEADS = __FIT_HEADS__;

  function isNum(x) { return typeof x === "number" && isFinite(x); }
  // a fraction as a signed percentage with one decimal; a result of zero carries no sign
  function signed(x) {
    var t = (x * 100).toFixed(1);
    if (Number(t) === 0) { return "0.0%"; }
    return (Number(t) > 0 ? "+" : "") + t + "%";
  }
  function range(f) {
    return isNum(f.lo68) && isNum(f.hi68) ? signed(f.lo68) + " to " + signed(f.hi68) : "n/a";
  }
  function fundRow(f) {
    if (!f || typeof f !== "object") { return FUND_HEADS.map(function () { return "n/a"; }); }
    return [SD.text(f.ticker), SD.text(f.holds), SD.pct(f.move), SD.pct(f.ret_1m), SD.pct(f.ret_3m),
            SD.pct(f.ret_12m), SD.pct(f.vol_1y), SD.pct(f.max_drawdown), range(f)];
  }
  // what the funds file says, drawn into the holder: a table, or one line
  function fill(holder, data) {
    SD.clear(holder);
    if (!data || typeof data !== "object") { holder.appendChild(SD.el("p", FUNDS_FAILED)); return; }
    if (!Array.isArray(data.funds) || !data.funds.length) {
      holder.appendChild(SD.el("p", NO_FUNDS));
      return;
    }
    if (data.as_of !== (index && index.as_of)) { holder.appendChild(SD.el("p", STALE_FUNDS)); return; }
    SD.table(holder, FUND_HEADS, data.funds.map(fundRow)).className = "wrap-cells";
  }

  var body = SD.body(el);
  body.appendChild(SD.el("p", NOTE, "caption"));
  body.appendChild(SD.el("h3", "Crypto funds"));
  var holder = body.appendChild(SD.el("div"));
  holder.appendChild(SD.el("p", LOADING));
  // this draw's own mark: a later draw replaces it, so an old answer finds that it is not current
  var mine = {};
  el.cryptoDraw = mine;
  function stillHere() {
    if (el.cryptoDraw !== mine || holder.parentNode !== body || body.parentNode !== el) { return false; }
    return typeof holder.isConnected === "boolean" ? holder.isConnected : true;
  }
  SD.load("data/crypto.json", function (data) {
    if (stillHere()) { fill(holder, data); }
  });

  body.appendChild(SD.el("h3", "Your tickers against bitcoin"));
  if (SD.none(body, items)) { return; }
  SD.fitTable(body, items, "crypto", FIT_HEADS);
  body.appendChild(SD.el("p", BETA_TEXT, "caption"));
"""

SCRIPT = (_SCRIPT.replace("__NOTE__", json.dumps(NOTE))
          .replace("__LOADING__", json.dumps(LOADING))
          .replace("__FUNDS_FAILED__", json.dumps(FUNDS_FAILED))
          .replace("__NO_FUNDS__", json.dumps(NO_FUNDS))
          .replace("__STALE_FUNDS__", json.dumps(STALE_FUNDS))
          .replace("__BETA_TEXT__", json.dumps(BETA_TEXT))
          .replace("__FUND_HEADS__", json.dumps(FUND_HEADS))
          .replace("__FIT_HEADS__", json.dumps(FIT_HEADS)))

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=47, needs=("closes", "spy", "crypto"), compute=compute,
              template=template)
