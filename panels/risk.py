"""Risk panel: volatility, beta, drawdown and one-day value at risk, plus a correlation matrix.

The matrix is computed in the page from each item's `returns`, so no block holds it.
"""

from core.metrics.risk import beta, max_drawdown, realized_vol, var95_1d
from panels import Panel, TickerContext, finish, page_template

ID, TITLE = "risk", "Risk"


def compute(ctx: TickerContext) -> dict | None:
    c = ctx.closes
    return finish({"vol_1y": realized_vol(c), "beta": beta(c, ctx.spy_closes),
                   "max_drawdown": max_drawdown(c), "var95_1d": var95_1d(c)})


SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var CORR_WINDOW = 252;
  function corr(a, b) {
    var seen = {}, xs = [], ys = [], i;
    if (!a.returns || !a.return_dates || !b.returns || !b.return_dates) { return null; }
    for (i = 0; i < b.return_dates.length; i++) { seen[b.return_dates[i]] = b.returns[i]; }
    for (i = 0; i < a.return_dates.length; i++) {
      var x = a.returns[i], y = seen[a.return_dates[i]];
      if (typeof x === "number" && typeof y === "number" && isFinite(x) && isFinite(y)) { xs.push(x); ys.push(y); }
    }
    // five years are published, but the correlation covers the last year: at most 252 common dates
    if (xs.length > CORR_WINDOW) { xs = xs.slice(xs.length - CORR_WINDOW); ys = ys.slice(ys.length - CORR_WINDOW); }
    if (xs.length < 20) { return null; }
    var n = xs.length, sx = 0, sy = 0, mx, my, sxy = 0, sxx = 0, syy = 0;
    for (i = 0; i < n; i++) { sx += xs[i]; sy += ys[i]; }
    mx = sx / n; my = sy / n;
    // a series that never moves has no correlation with anything
    if (Math.max.apply(null, xs) === Math.min.apply(null, xs)) { return null; }
    if (Math.max.apply(null, ys) === Math.min.apply(null, ys)) { return null; }
    for (i = 0; i < n; i++) {
      sxy += (xs[i] - mx) * (ys[i] - my); sxx += (xs[i] - mx) * (xs[i] - mx); syy += (ys[i] - my) * (ys[i] - my);
    }
    return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : null;
  }
  var rows = items.map(function (it) {
    var b = SD.block(it, "risk") || {};
    return [it.ticker, SD.pct(b.vol_1y), SD.num(b.beta), SD.pct(b.max_drawdown), SD.pct(b.var95_1d)];
  });
  SD.table(body, ["Ticker", "Volatility 1y", "Beta vs SPY", "Max drawdown 1y", "One-day loss at 95%"], rows);
  if (items.length < 2) {
    body.appendChild(SD.el("p", "Pick two or more tickers to see how their daily returns move together."));
    return;
  }
  body.appendChild(SD.el("h3", "Correlation of daily returns"));
  var matrix = items.map(function (a, i) {
    return [a.ticker].concat(items.map(function (b, j) {
      return i === j ? (corr(a, a) === null ? "n/a" : "1.00") : SD.num(corr(a, b), 2);
    }));
  });
  SD.table(body, [""].concat(items.map(function (it) { return it.ticker; })), matrix).className = "corr";
  body.appendChild(SD.el("p", "Shown as n/a with fewer than 20 dates in common. " +
    "Correlation uses the last 252 dates the tickers have in common (about one year)."));
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=40, needs=("closes", "spy"), compute=compute,
              template=template)
