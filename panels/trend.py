"""Trend and steadiness panel: where the price sits against its 200-day average, and the drift."""

from core.metrics.valuation_lib import trend_metrics
from panels import Panel, TickerContext, finish, page_template

ID, TITLE = "trend", "Trend and steadiness"


def compute(ctx: TickerContext) -> dict | None:
    return finish(dict(trend_metrics(ctx.closes)))


SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var rows = items.map(function (it) {
    var b = SD.block(it, "trend") || {};
    return [it.ticker, b.state, SD.pct(b.vs_200d), SD.pct(b.mom_12_1), SD.num(b.trend_r2)];
  });
  SD.table(body, ["Ticker", "State", "Price vs 200-day average", "12-1 month momentum", "Trend R-squared"], rows);
  body.appendChild(SD.el("p", "Description only, not a signal. Needs about a year of daily closes; R-squared near 1 is a steady climb or fall."));
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=30, needs=("closes",), compute=compute, template=template)
