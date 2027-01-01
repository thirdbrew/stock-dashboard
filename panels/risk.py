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
  // The return since the last common date: the published one, or several compounded when the ticker has
  // dates of its own in between. `off` is twice what the rounding of those can add up to, squared.
  function since(r, from, to) {
    if (from === null || to - from === 1) { return { r: r[to], off: 0 }; }
    var all = 1, off = 0, i;
    for (i = from + 1; i <= to; i++) { all *= 1 + r[i]; off += 1e-6 / (1 + r[i]); }
    return { r: all - 1, off: off * off * all * all };
  }
  // the returns of one ticker at the common dates: compounded, or as published when the series moves so
  // little that the rounding of the compounded ones would count (false: then neither ticker's are used)
  function column(pairs, key) {
    var out = pairs.map(function (p) { return p[key].r; }), off = 0;
    pairs.forEach(function (p) { off += p[key].off; });
    return Math.max.apply(null, out) - Math.min.apply(null, out) >= 1000 * Math.sqrt(off) ? out : false;
  }
  function corr(a, b) {
    var seen = {}, pairs = [], lastA = null, lastB = null, startA = a.returns_from, startB = b.returns_from, i, k;
    if (!a.returns || !a.return_dates || !b.returns || !b.return_dates) { return null; }
    for (i = 0; i < b.return_dates.length; i++) { seen[b.return_dates[i]] = i; }
    // a common date before the first common return: the day one file starts from, or both. Without one
    // the first common returns are paired as published.
    if (startA && startB) {
      if (startA === startB) { lastA = lastB = -1; }
      else if (startA in seen) { lastA = -1; lastB = seen[startA]; }
      else if (a.return_dates.indexOf(startB) >= 0) { lastA = a.return_dates.indexOf(startB); lastB = -1; }
    }
    for (i = 0; i < a.return_dates.length; i++) {
      k = seen[a.return_dates[i]];
      var x = a.returns[i], y = b.returns[k];
      if (typeof x === "number" && typeof y === "number" && isFinite(x) && isFinite(y)) {
        pairs.push({ x: x, y: y, a: since(a.returns, lastA, i), b: since(b.returns, lastB, k) });
        lastA = i; lastB = k;
      }
    }
    // five years are published, but the correlation covers the last year: at most 252 common dates
    pairs = pairs.slice(-CORR_WINDOW);
    if (pairs.length < 20) { return null; }
    var xs = column(pairs, "a"), ys = column(pairs, "b");
    if (!xs || !ys) {
      xs = pairs.map(function (p) { return p.x; });
      ys = pairs.map(function (p) { return p.y; });
    }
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
