"""Compare panel: returns, volatility, beta, drawdown, yield and fund facts, side by side."""

from core.metrics.risk import beta, max_drawdown, period_return, realized_vol
from panels import (Panel, TickerContext, extra_of, finish, last_close, num_or_none,
                    page_template)

ID, TITLE = "compare", "Compare"


def compute(ctx: TickerContext) -> dict | None:
    c = ctx.closes
    extra = extra_of(ctx)
    last = last_close(ctx)
    dividends = num_or_none(extra.get("dividends_12m"))
    block = {
        "ret_1m": period_return(c, 21),
        "ret_3m": period_return(c, 63),
        "ret_12m": period_return(c, 252),
        "vol_1y": realized_vol(c),
        "beta": beta(c, ctx.spy_closes),
        "max_drawdown": max_drawdown(c),
        "yield": dividends / last if dividends is not None and last else None,
        "expense_ratio_pct": num_or_none(extra.get("expense_ratio_pct")),
        "total_assets": num_or_none(extra.get("total_assets")),
    }
    if ctx.mode == "local":
        block["local"] = {"price": last}
    return finish(block)


SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var heads = ["Ticker", "1 month", "3 months", "12 months", "Volatility 1y", "Beta vs SPY",
               "Max drawdown 1y", "Yield", "Expense ratio", "Total assets (billions)"];
  var local = items.some(function (it) { var b = SD.block(it, "compare"); return b && b.local; });
  if (local) { heads.push("Price"); }
  var rows = items.map(function (it) {
    var b = SD.block(it, "compare") || {};
    var fee = SD.num(b.expense_ratio_pct, 2);
    var assets = typeof b.total_assets === "number" ? SD.num(b.total_assets / 1e9, 1) : "n/a";
    var row = [it.ticker, SD.pct(b.ret_1m), SD.pct(b.ret_3m), SD.pct(b.ret_12m), SD.pct(b.vol_1y),
               SD.num(b.beta), SD.pct(b.max_drawdown), SD.pct(b.yield, 2),
               fee === "n/a" ? fee : fee + "%", assets];
    if (local) { row.push(b.local ? SD.num(b.local.price) : "n/a"); }
    return row;
  });
  SD.table(body, heads, rows);
  var barColours = SD.tickerColors(items, view && view.focus);
  SD.chart(SD.chartBox(body), {
    type: "bar",
    data: {
      labels: ["1 month", "3 months", "12 months"],
      datasets: items.map(function (it, i) {
        var b = SD.block(it, "compare") || {};
        return { label: SD.text(it.ticker), backgroundColor: barColours[i],
                 data: [SD.pts(b.ret_1m), SD.pts(b.ret_3m), SD.pts(b.ret_12m)] };
      })
    },
    options: { responsive: true, scales: { y: { title: { display: true, text: "Return, percent" } } } }
  });
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=10, needs=("closes", "spy", "fundamentals"),
              compute=compute, template=template)
