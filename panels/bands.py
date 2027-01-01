"""Forecast bands panel: percent ranges for the next 5 and 21 sessions, 68% inside 95%."""

from core.forecast.har import HORIZONS
from panels import Panel, TickerContext, finish, last_close, page_template

ID, TITLE = "bands", "Forecast bands"
FIELDS = ("sigma", "lo68", "hi68", "lo95", "hi95", "fallback")
BOUNDS = ("lo68", "hi68", "lo95", "hi95")
NOTE = ("Ranges assume zero drift and a normal distribution of log returns; they are not a "
        "forecast of direction.")


def compute(ctx: TickerContext) -> dict | None:
    fc = ctx.forecast
    if fc is None:
        return None
    last = last_close(ctx)
    block: dict = {}
    local: dict = {}
    for h in HORIZONS:
        rec = fc.get(h) or fc.get(str(h))
        block[str(h)] = {k: rec.get(k) for k in FIELDS} if rec else None
        local[str(h)] = {k: (last * (1.0 + rec[k]) if last is not None and rec.get(k) is not None
                             else None) for k in BOUNDS} if rec else None
    block["note"] = NOTE
    if ctx.logged_other:                # only then, so the file of an ordinary run has no such key
        block["logged_other"] = [str(h) for h in ctx.logged_other]
    if ctx.mode == "local":
        block["local"] = local
    return finish(block)


SCRIPT = r"""
  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  var local = items.some(function (it) { var b = SD.block(it, "bands"); return b && b.local; });
  var note = "";
  items.forEach(function (it) { var b = SD.block(it, "bands"); if (b && b.note && !note) { note = b.note; } });
  [["5", "Next 5 sessions"], ["21", "Next 21 sessions"]].forEach(function (h) {
    body.appendChild(SD.el("h3", h[1]));
    var labels = [], wide = [], narrow = [], rows = [], levels = [], other = [];
    items.forEach(function (it) {
      var b = SD.block(it, "bands"), r = b ? b[h[0]] : null;
      labels.push(SD.text(it.ticker));
      if (!r) {
        wide.push(null); narrow.push(null);
        rows.push([it.ticker, "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"]);
        levels.push([it.ticker, "n/a", "n/a", "n/a", "n/a"]);
        return;
      }
      if (Array.isArray(b.logged_other) && b.logged_other.indexOf(h[0]) >= 0) { other.push(SD.text(it.ticker)); }
      var lo95 = SD.pts(r.lo95), hi95 = SD.pts(r.hi95), lo68 = SD.pts(r.lo68), hi68 = SD.pts(r.hi68);
      wide.push(lo95 === null || hi95 === null ? null : [lo95, hi95]);
      narrow.push(lo68 === null || hi68 === null ? null : [lo68, hi68]);
      rows.push([it.ticker, SD.pct(r.sigma, 2), SD.pct(r.lo68), SD.pct(r.hi68), SD.pct(r.lo95),
                 SD.pct(r.hi95), r.fallback === 1 ? "baseline used (model not available)" : "model"]);
      var l = b.local && b.local[h[0]] ? b.local[h[0]] : {};
      levels.push([it.ticker, SD.num(l.lo68), SD.num(l.hi68), SD.num(l.lo95), SD.num(l.hi95)]);
    });
    SD.chart(SD.chartBox(body), {
      type: "bar",
      data: { labels: labels, datasets: [
        { label: "68% range", data: narrow, backgroundColor: "#2a6fdb", barPercentage: 0.4, grouped: false, order: 1 },
        { label: "95% range", data: wide, backgroundColor: "#a9c1ee", barPercentage: 0.8, grouped: false, order: 2 }
      ] },
      options: { responsive: true, scales: { y: { title: { display: true, text: "Change over the horizon, percent" } } } }
    });
    SD.table(body, ["Ticker", "Sigma", "68% low", "68% high", "95% low", "95% high", "Basis"], rows);
    if (local) { SD.table(body, ["Ticker", "68% low (price)", "68% high (price)", "95% low (price)", "95% high (price)"], levels); }
    if (other.length) {
      body.appendChild(SD.el("p", other.join(", ") + ": an earlier run logged a different range for this session. "
        + "The logged range is the one that is graded, not the one shown here."));
    }
  });
  body.appendChild(SD.el("p", note || "Ranges assume zero drift; they are not a forecast of direction."));
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=50, needs=("closes", "forecast"), compute=compute,
              template=template)
