"""Fair value panel: the DCF range card from the cached fundamentals record and the last close.

The cached record holds the same fields fair_value.gather returns, minus price and closes (the
price cache owns those). build_card is given those fields, the last close as the price,
ctx.as_of as the date, and short interest switched off. The card's own position_in_range and
vs_base are percent points (30.0 means 30%); the three *_pct fields and the growth, ROIC and
WACC fields are fractions.
"""

from core.metrics.fair_value import build_card
from panels import Panel, TickerContext, finish, last_close, page_template

ID, TITLE = "fair_value", "Fair value"
STATEMENTS = ("cashflow", "financials")     # the names `statement_kept` can have


def _inputs(ctx: TickerContext, price: float) -> dict:
    f = ctx.fundamentals
    return {"ticker": ctx.ticker, "date": ctx.as_of.isoformat(), "price": price, "closes": [],
            "base": f.get("base"), "bull": f.get("bull"), "bear": f.get("bear"),
            "meta": f.get("meta"), "roic": f.get("roic"), "piotroski": f.get("piotroski"),
            "leverage": f.get("leverage"), "short_interest": {"enabled": False},
            "errors": f.get("errors") or {}, "fund_ticker": f.get("fund_ticker") or ctx.ticker,
            "fx": f.get("fx"), "fin_ccy": f.get("fin_ccy")}


def _vs_price(value, price):
    return None if value is None else value / price - 1.0


def compute(ctx: TickerContext) -> dict | None:
    price = last_close(ctx)
    f = ctx.fundamentals
    if (ctx.kind == "etf" or not isinstance(f, dict) or f.get("kind") == "etf"
            or "base" not in f or price is None):
        return None
    try:
        return _block(ctx, price)
    except (TypeError, KeyError, ValueError, AttributeError, ZeroDivisionError):
        return None     # a malformed cached record (a null per_share, say) gives no block


def _block(ctx: TickerContext, price: float) -> dict:
    card = build_card(_inputs(ctx, price))
    dcf, rev, q = card["dcf"], card["reverse"], card["quality"]
    roic, pio, lev = q["roic"], q["piotroski"], q["leverage"]
    block = {
        "verdict": card["verdict"],
        "position_in_range": card["position_in_range"],
        "vs_base": card["vs_base"],
        "bear_pct": _vs_price(dcf["bear"], price),
        "base_pct": _vs_price(dcf["base"], price),
        "bull_pct": _vs_price(dcf["bull"], price),
        "implied_growth": rev["implied"],
        "model_growth": rev["model_growth"],
        "method": dcf["method"],
        "confidence": dcf["confidence"],
        "roic": roic["roic"] if roic else None,
        "wacc": roic["wacc"] if roic else None,
        "creates_value": roic["creates_value"] if roic else None,
        "piotroski": pio[0] if pio else None,
        "piotroski_max": pio[1] if pio else None,
        "leverage_flags": list(lev["flags"]) if lev else None,
    }
    if ctx.fundamentals.get("statement_kept") in STATEMENTS:
        block["statement_kept"] = ctx.fundamentals["statement_kept"]
    if ctx.mode == "local":
        block["local"] = {"price": price, "bear": dcf["bear"], "base": dcf["base"],
                          "bull": dcf["bull"]}
    return finish(block)


SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var local = items.some(function (it) { var b = SD.block(it, "fair_value"); return b && b.local; });
  var heads = ["Ticker", "Verdict", "Position in range", "Price vs base value", "Bear value vs price",
               "Base value vs price", "Bull value vs price",
               "Implied growth", "Model growth", "Method", "Confidence"];
  if (local) { heads = heads.concat(["Price", "Bear value", "Base value", "Bull value"]); }
  var rows = [], quality = [];
  items.forEach(function (it) {
    var b = SD.block(it, "fair_value");
    if (!b) {
      rows.push([it.ticker, "n/a"]);
      quality.push([it.ticker]);
      return;
    }
    var row = [it.ticker, b.verdict, SD.pp(b.position_in_range, 0), SD.pp(b.vs_base, 1),
               SD.pct(b.bear_pct, 0), SD.pct(b.base_pct, 0), SD.pct(b.bull_pct, 0),
               SD.pct(b.implied_growth), SD.pct(b.model_growth), b.method, b.confidence];
    if (local) {
      var l = b.local || {};
      row = row.concat([SD.num(l.price), SD.num(l.bear), SD.num(l.base), SD.num(l.bull)]);
    }
    rows.push(row);
    var made = b.creates_value === null || b.creates_value === undefined ? "n/a" : (b.creates_value ? "yes" : "no");
    var score = typeof b.piotroski === "number" ? b.piotroski + " of " + SD.text(b.piotroski_max) : "n/a";
    var flags = Array.isArray(b.leverage_flags) ? (b.leverage_flags.length ? b.leverage_flags.join("; ") : "none") : "n/a";
    quality.push([it.ticker, SD.pct(b.roic), SD.pct(b.wacc), made, score, flags]);
  });
  rows = rows.map(function (r) { while (r.length < heads.length) { r.push("n/a"); } return r; });
  quality = quality.map(function (r) { while (r.length < 6) { r.push("n/a"); } return r; });
  body.appendChild(SD.el("p", "Value per share against the last close: bear, base and bull show how far each is above or below the price."));
  SD.table(body, heads, rows);
  var names = { cashflow: "cash flow statement", financials: "income statement" };
  items.forEach(function (it) {
    var b = SD.block(it, "fair_value"), name = b && names[b.statement_kept];
    if (!name) { return; }
    body.appendChild(SD.el("p", it.ticker + ": the source gave no answer for the " + name +
      " when these figures were fetched, so the model used the one of an earlier fetch."));
  });
  SD.table(body, ["Ticker", "ROIC", "WACC", "Creates value", "Piotroski score", "Leverage flags"], quality);
  body.appendChild(SD.el("p", "A description, not advice: nothing here has been shown to predict returns. Funds have no fair value here."));
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=20, needs=("closes", "fundamentals"),
              compute=compute, template=template)
