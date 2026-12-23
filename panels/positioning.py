"""Positioning panel: where a stock's days to cover sits among stocks in the FINRA file."""

import json

from core.metrics.fair_value import _radar_universe_limits, _short_interest_block
from panels import Panel, TickerContext, finish, page_template

ID, TITLE = "positioning", "Positioning"
WARNING = "Warning: top tenth by days to cover."
# One note of the panel, under the table: a finding about groups of stocks, never on a ticker's line.
STUDIES_NOTE = ("Published studies find that heavily shorted stocks have, on average, lagged the "
                "market. That is a finding about groups of stocks, not about any one stock.")
UNAVAILABLE = "short-interest file unavailable"


def compute(ctx: TickerContext) -> dict | None:
    if ctx.short_interest is None:
        return finish({"status": "n/a", "dtc": None, "percentile": None, "settlement": None,
                       "warning": False, "reason": UNAVAILABLE, "text": ""})
    # `error` is exception text from the fetch: it never reaches the published block
    si = {k: v for k, v in ctx.short_interest.items() if k != "error"}
    si["enabled"] = True
    card = _short_interest_block(ctx.ticker, si, _radar_universe_limits())
    block = {k: card[k] for k in ("status", "dtc", "percentile", "settlement", "warning", "reason")}
    if si.get("rows") is None:
        block["reason"] = UNAVAILABLE
    block["text"] = WARNING if block["warning"] else ""
    return finish(block)


_SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var rows = [], warnings = [];
  items.forEach(function (it) {
    var b = SD.block(it, "positioning") || {};
    rows.push([it.ticker, b.status, SD.num(b.dtc), SD.num(b.percentile, 1), b.settlement, b.reason ? b.reason : "-"]);
    if (b.text) { warnings.push(SD.text(it.ticker) + ": " + b.text); }
  });
  SD.table(body, ["Ticker", "Status", "Days to cover", "Percentile", "Settlement date", "Note"], rows);
  warnings.forEach(function (w) { body.appendChild(SD.el("p", w, "warning")); });
  body.appendChild(SD.el("p", "Percentile is the share of screened stocks with fewer days to cover. A warning, not a signal."));
  body.appendChild(SD.el("p", __STUDIES_NOTE__, "caption"));
"""
SCRIPT = _SCRIPT.replace("__STUDIES_NOTE__", json.dumps(STUDIES_NOTE))

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=80, needs=("short_interest",), compute=compute,
              template=template)
