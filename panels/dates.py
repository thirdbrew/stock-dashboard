"""Dates panel: each ticker's own dates, then the market's (the page attaches index.calendar)."""

from core.events.calendar import ticker_events
from panels import Panel, TickerContext, finish, page_template

ID, TITLE = "dates", "Dates"


def compute(ctx: TickerContext) -> dict | None:
    return finish({"events": ticker_events(ctx.fundamentals, ctx.as_of)})


SCRIPT = r"""
  var body = SD.body(el);
  var KINDS = { FOMC: "Fed meeting", CPI: "CPI release", NFP: "Jobs report", OPEX: "Option expiry",
                REBALANCE: "Index rebalance", SHORT_INTEREST: "Short interest", EARNINGS: "Earnings",
                EX_DIVIDEND: "Ex-dividend", SPLIT: "Split" };
  function kind(k) { return Object.prototype.hasOwnProperty.call(KINDS, k) ? KINDS[k] : k; }
  var rows = [];
  items.forEach(function (it) {
    var b = SD.block(it, "dates");
    (b && Array.isArray(b.events) ? b.events : []).forEach(function (e) { rows.push([e.date, it.ticker, kind(e.kind), e.label]); });
  });
  rows.sort(function (a, b) { return a[0] < b[0] ? -1 : (a[0] > b[0] ? 1 : 0); });
  if (items.length) {
    body.appendChild(SD.el("h3", "Ticker dates"));
    if (rows.length) { SD.table(body, ["Date", "Ticker", "Kind", "What"], rows); }
    else { body.appendChild(SD.el("p", "No upcoming dates are listed for these tickers.")); }
  }
  var cal = index && index.calendar && Array.isArray(index.calendar.events) ? index.calendar.events : [];
  body.appendChild(SD.el("h3", "Market dates"));
  if (cal.length) {
    SD.table(body, ["Date", "Kind", "What"], cal.map(function (e) { return [e.date, kind(e.kind), e.label]; }));
  } else {
    body.appendChild(SD.el("p", "No market dates are listed."));
  }
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=70, needs=("fundamentals",), compute=compute,
              template=template)
