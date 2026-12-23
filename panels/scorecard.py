"""Scorecard panel: how often this ticker's logged bands held; the universe figures come from
scorecard.json, which the page attaches as index.scorecard."""

import pandas as pd

from core.forecast.har import HORIZONS
from panels import Panel, TickerContext, finish, page_template

ID, TITLE = "scorecard", "Scorecard"


def _mean(rows: pd.DataFrame, col: str) -> float | None:
    if col not in rows or rows.empty:
        return None
    m = pd.to_numeric(rows[col], errors="coerce").mean()
    return None if pd.isna(m) else float(m)


def compute(ctx: TickerContext) -> dict | None:
    g = ctx.grades
    have = g is not None and not g.empty and "horizon" in g
    horizon = pd.to_numeric(g["horizon"], errors="coerce") if have else None
    block = {}
    for h in HORIZONS:
        rows = g[horizon == h] if have else pd.DataFrame()
        block[str(h)] = {"n": int(len(rows)), "hit68": _mean(rows, "hit68"),
                         "hit95": _mean(rows, "hit95")}
    return finish(block)


SCRIPT = r"""
  var body = SD.body(el);
  var sc = index && index.scorecard ? index.scorecard : null;
  var hz = sc && sc.horizons ? sc.horizons : {};
  var names = [["5", "5 sessions"], ["21", "21 sessions"]];
  var dated = names.filter(function (h) { return hz[h[0]] && hz[h[0]].n_dates > 0; });
  function span(c) {
    if (!c) { return "n/a"; }
    return c.lo === null || c.lo === undefined || c.hi === null || c.hi === undefined
      ? SD.pct(c.mean) : SD.pct(c.mean) + " (" + SD.pct(c.lo) + " to " + SD.pct(c.hi) + ")";
  }
  var ungraded = sc && sc.ungraded_matured > 0 ? sc.ungraded_matured : 0;
  if (ungraded) {
    var one = ungraded === 1;
    body.appendChild(SD.el("p", ungraded + (one ? " logged forecast has" : " logged forecasts have")
      + " passed " + (one ? "its" : "their") + " outcome date and " + (one ? "has" : "have") + " no grade yet."));
  }
  // The builder also uses an empty horizons object when score calculation fails.
  if (!names.some(function (h) { return hz[h[0]] && typeof hz[h[0]].n_dates === "number"; })) {
    body.appendChild(SD.el("p", "Scorecard data is unavailable."));
  } else if (!dated.length) {
    if (!ungraded) {
      body.appendChild(SD.el("p", sc.first_forecast_date
        ? "First forecast logged on " + sc.first_forecast_date
          + ". Results are pending. Forecasts are graded after 5 and 21 trading sessions."
        : "No forecasts have been logged yet."));
    }
  } else {
    names.forEach(function (h) {
      if (dated.indexOf(h) < 0) {
        body.appendChild(SD.el("p", "No graded results yet for " + h[1] + "."));
      }
    });
    var rows = dated.map(function (h) {
      var s = hz[h[0]], look = s.look || {}, decided = !!look.date;
      var verdict = s.verdict + (decided ? " (as of look " + look.date + ")"
        : look.next ? " (first look on " + look.next + ")" : "");
      return [h[1], s.n_dates, span(s.coverage68), span(s.coverage95), SD.num(s.is_model_mean, 3),
              SD.num(s.is_base_mean, 3), verdict, SD.num(look.dm), decided ? look.n_dates : null,
              decided ? look.lag : null, look.next];
    });
    SD.table(body, ["Horizon", "Dates scored", "Held in 68% range", "Held in 95% range",
                    "Model score", "Baseline score", "Verdict", "DM", "Dates at look", "Lag",
                    "Next look"], rows);
    body.appendChild(SD.el("p", "Scores are interval scores, lower is better. Coverage shows the mean over dates with its interval."));
    body.appendChild(SD.el("p", "The verdict is decided only on fixed look dates."));
    var labels = [], observed = [], nominal = [], ranges = [];
    dated.forEach(function (h) {
      (hz[h[0]].calibration || []).forEach(function (c) {
        labels.push(h[0] + " sessions, " + SD.pct(c.nominal, 0));
        nominal.push(SD.pts(c.nominal)); observed.push(SD.pts(c.observed));
        ranges.push(SD.pts(c.lo) === null || SD.pts(c.hi) === null ? null : [SD.pts(c.lo), SD.pts(c.hi)]);
      });
    });
    SD.chart(SD.chartBox(body), {
      type: "bar",
      data: { labels: labels, datasets: [
        { type: "bar", order: 1, label: "Interval around observed", data: ranges, backgroundColor: "#a9c1ee" },
        { type: "line", order: 0, label: "Observed", data: observed, showLine: false, pointRadius: 5, borderColor: "#2a6fdb", backgroundColor: "#2a6fdb" },
        { type: "line", order: 0, label: "Nominal", data: nominal, showLine: false, pointRadius: 5, pointStyle: "rectRot", borderColor: "#d9822b", backgroundColor: "#d9822b" }
      ] },
      options: { responsive: true, scales: { y: { min: 0, max: 100, title: { display: true, text: "Share held, percent" } } } }
    });
  }
  if (items.length) {
    var own = items.map(function (it) {
      var b = SD.block(it, "scorecard") || {}, a = b["5"] || {}, c = b["21"] || {};
      return [it.ticker, a.n, SD.pct(a.hit68), SD.pct(a.hit95), c.n, SD.pct(c.hit68), SD.pct(c.hit95)];
    });
    body.appendChild(SD.el("h3", "Each ticker's own graded forecasts"));
    SD.table(body, ["Ticker", "5 sessions: n", "Held 68%", "Held 95%", "21 sessions: n", "Held 68%", "Held 95%"], own);
  }
"""

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=60, needs=("grades",), compute=compute, template=template)
