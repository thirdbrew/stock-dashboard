"""Panels: for each panel one module with a pure `compute(ctx)` and an HTML+JavaScript `template`.

compute(ctx) turns a TickerContext into a small JSON-ready block for one ticker (or None where a
panel has nothing to show). The template draws the panel in the browser from those blocks.

Price levels appear only under a "local" key, and that key exists only when ctx.mode == "local".

The page includes COMMON_JS once, before the panel templates. It defines the one global
window.SD that the templates use. The page itself defines registerPanel(id, fn) and calls
fn(el, items, index) after every change of tickers or panels.
"""

import importlib
import importlib.util
import math
import pkgutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from core.data.cache import clean_json
from core.metrics.rates import rate_sensitivity

PANEL_IDS = ["compare", "radar", "fair_value", "trend", "risk", "rates", "crypto", "bands",
             "scorecard", "dates", "positioning"]
PRIVATE_PREFIX = "private_"
NEEDS = {"closes", "spy", "fundamentals", "short_interest", "forecast", "grades", "rates", "crypto"}
BENCHMARK = "SPY"           # the market fund every ticker is compared with
RATES_PROXY = "IEF"         # the Treasury fund (7-10 year) that stands for interest rates
CRYPTO_PROXY = "IBIT"       # the spot bitcoin fund that stands for the price of bitcoin
REASON_THIN = "too little shared history"       # the reason of a sensitivity block with no fit
# the crypto funds the Crypto tab lists, each with the coin it holds
CRYPTO_FUNDS = [("IBIT", "bitcoin"), ("FBTC", "bitcoin"), ("GBTC", "bitcoin"),
                ("ETHA", "ether"), ("ETHE", "ether"), ("BSOL", "solana")]


@dataclass(frozen=True)
class Panel:
    id: str
    title: str
    order: int
    needs: tuple[str, ...]
    compute: Callable[["TickerContext"], dict | None]
    template: str


@dataclass(frozen=True)
class TickerContext:
    ticker: str
    name: str
    kind: str                       # "stock" | "etf"
    mode: str                       # "public" | "local"
    as_of: date
    closes: pd.Series
    spy_closes: pd.Series
    fundamentals: dict | None
    short_interest: dict | None
    forecast: dict[int, dict] | None
    grades: pd.DataFrame            # this ticker's graded rows on the scoring grid
    logged_other: tuple[int, ...] = ()      # horizons whose logged range for as_of is not `forecast`'s
    rates_closes: pd.Series | None = None   # the rates proxy's closes, or None when unavailable
    crypto_closes: pd.Series | None = None  # the bitcoin measure's closes, or None when unavailable


# ---------------------------------------------------------------- helpers for the panel modules

def last_close(ctx: TickerContext) -> float | None:
    """The newest usable close (finite and positive), or None."""
    c = pd.Series(ctx.closes, dtype=float)
    c = c[np.isfinite(c) & (c > 0)]
    return float(c.iloc[-1]) if len(c) else None


def extra_of(ctx: TickerContext) -> dict:
    """The `extra` block of the cached fundamentals record, or {}."""
    extra = ctx.fundamentals.get("extra") if isinstance(ctx.fundamentals, dict) else None
    return extra if isinstance(extra, dict) else {}


def finish(block: dict | None) -> dict | None:
    """Pass a block through clean_json so it holds only plain JSON types and no NaN or inf."""
    return None if block is None else clean_json(block)


def num_or_none(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float, np.integer, np.floating)):
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def sensitivity_block(ctx: TickerContext, proxy: str, proxy_closes, own_reason: str,
                      missing_reason: str) -> dict:
    """How the ticker's daily returns moved together with a proxy fund's, in the past.

    The role is decided first: the proxy itself ("proxy", no fit, own_reason), the benchmark
    ("market", a one-factor fit: it is not regressed on itself), or any other ticker ("ticker", a
    two-factor fit on the proxy and the benchmark). missing_reason when proxy_closes is None; "too
    little shared history" when the fit is None; "" with a fit. Derived numbers only.
    """
    if ctx.ticker == proxy:
        role, fit, reason = "proxy", None, own_reason
    else:
        role = "market" if ctx.ticker == BENCHMARK else "ticker"
        if proxy_closes is None:
            fit, reason = None, missing_reason
        else:
            market = None if role == "market" else ctx.spy_closes
            fit = rate_sensitivity(ctx.closes, proxy_closes, market)
            reason = "" if fit is not None else REASON_THIN
    return finish({"proxy": proxy, "role": role, "fit": fit, "reason": reason})


def page_template(pid: str, title: str, script: str) -> str:
    """The panel's HTML: its section, then one script that registers the drawing function."""
    return (f'<section data-panel="{pid}" class="panel"><h2>{title}</h2>'
            '<div class="panel-body"></div></section>'
            f'<script>registerPanel("{pid}", function (el, items, index, view) {{\n'
            f'{script.strip()}\n}});</script>')


# ---------------------------------------------------------------- discovery

def _check(panel, where: str) -> Panel:
    if not isinstance(panel, Panel):
        raise ValueError(f"{where}: PANEL is not a Panel")
    return panel


def _load_extra(path: Path) -> Panel:
    name = f"stock_dashboard_extra_{path.stem}"
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ValueError(f"{path.name}: could not be imported ({type(exc).__name__}: {exc})") from exc
    if not hasattr(module, "PANEL"):
        raise ValueError(f"{path.name}: the module defines no PANEL")
    panel = _check(module.PANEL, path.name)
    if not panel.id.startswith(PRIVATE_PREFIX):
        raise ValueError(f"{path.name}: panel id {panel.id!r} must start with {PRIVATE_PREFIX!r}")
    return panel


def load_panels(extra_dirs: Sequence[Path] = ()) -> list[Panel]:
    """The built-in panels plus any in extra_dirs, sorted by (order, id).

    Every *.py file in an extra directory whose name does not start with an underscore is
    imported; its panel id must start with "private_". Ids are unique. A module without PANEL, or
    one that fails to import, raises ValueError naming the file. A directory that does not exist
    is skipped.
    """
    panels: list[tuple[Panel, str]] = []
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{__name__}.{info.name}")
        if not hasattr(module, "PANEL"):
            raise ValueError(f"{info.name}.py: the module defines no PANEL")
        panels.append((_check(module.PANEL, f"{info.name}.py"), f"{info.name}.py"))
    for d in extra_dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.py")):
            if not path.name.startswith("_"):
                panels.append((_load_extra(path), path.name))
    seen: dict[str, str] = {}
    for panel, where in panels:
        if panel.id in seen:
            raise ValueError(f"{where}: panel id {panel.id!r} is already used by {seen[panel.id]}")
        seen[panel.id] = where
    return sorted((p for p, _ in panels), key=lambda p: (p.order, p.id))


# ---------------------------------------------------------------- browser side

COMMON_JS = r"""
(function () {
  var SD = { charts: [], colors: ["#2a6fdb", "#d9822b", "#2e9e6b", "#a24bc7"] };

  function ok(x) { return typeof x === "number" && isFinite(x); }
  function inside(node, root) {
    while (node) { if (node === root) { return true; } node = node.parentNode; }
    return false;
  }
  function destroy(entry) {
    try { entry.chart.destroy(); } catch (e) { /* a chart that is already gone */ }
  }

  SD.pct = function (x, digits) {
    return ok(x) ? (x * 100).toFixed(digits === undefined ? 1 : digits) + "%" : "n/a";
  };
  SD.pp = function (x, digits) {
    return ok(x) ? x.toFixed(digits === undefined ? 1 : digits) + "%" : "n/a";
  };
  SD.num = function (x, digits) {
    return ok(x) ? x.toFixed(digits === undefined ? 2 : digits) : "n/a";
  };
  SD.text = function (x) {
    if (x === null || x === undefined || (typeof x === "number" && !isFinite(x))) { return "n/a"; }
    return String(x);
  };
  SD.pts = function (x) { return ok(x) ? x * 100 : null; };

  SD.el = function (tag, text, className) {
    var e = document.createElement(tag);
    if (text !== undefined && text !== null) { e.textContent = String(text); }
    if (className) { e.className = className; }
    return e;
  };
  SD.clear = function (node) {
    SD.charts = SD.charts.filter(function (entry) {
      if (inside(entry.parent, node)) { destroy(entry); return false; }
      return true;
    });
    while (node.firstChild) { node.removeChild(node.firstChild); }
    return node;
  };
  SD.table = function (parent, headers, rows) {
    var table = SD.el("table"), head = SD.el("thead"), body = SD.el("tbody"), hr = SD.el("tr");
    headers.forEach(function (h) { hr.appendChild(SD.el("th", SD.text(h))); });
    head.appendChild(hr);
    rows.forEach(function (row) {
      var tr = SD.el("tr");
      row.forEach(function (cell) { tr.appendChild(SD.el("td", SD.text(cell))); });
      body.appendChild(tr);
    });
    table.appendChild(head);
    table.appendChild(body);
    // the table scrolls sideways in its own box, so the text around it stays in place
    var box = SD.el("div", null, "table-scroll");
    box.appendChild(table);
    parent.appendChild(box);
    return table;
  };
  SD.body = function (section) { return SD.clear(section.querySelector(".panel-body")); };
  // the root element's value of a custom property, trimmed; "" when it cannot be read
  SD.cssVar = function (name) {
    try {
      var v = window.getComputedStyle(document.documentElement).getPropertyValue(name);
      return typeof v === "string" ? v.trim() : "";
    } catch (e) { return ""; }
  };
  // n colour texts for the chosen tickers in their order: the accent, then the seven compare
  // colours of the page, each as rgb(r,g,b), and then the same again. A property the page does
  // not define, leaves empty, or does not give as three numbers (as SD.rgb reads them) gives the
  // colour of that position in SD.colors instead.
  SD.seriesColors = function (n) {
    var names = ["--accent-rgb", "--cmp1", "--cmp2", "--cmp3", "--cmp4", "--cmp5", "--cmp6", "--cmp7"];
    var triplets = names.map(function (name) { return SD.cssVar(name); });
    var out = [];
    for (var k = 0; k < n; k++) {
      var t = triplets[k % triplets.length];
      out.push(SD.rgb(t, 1) ? "rgb(" + t + ")" : SD.colors[k % SD.colors.length]);
    }
    return out;
  };
  // One colour text per item, in the items' order, by the rule of the page's chart: the focused
  // ticker takes the first colour of SD.seriesColors (the accent) and the other items whose file
  // loaded (ok is true) take the following colours in their own order, as the lines of the chart
  // do; an item whose file did not load is not a line of the chart, so it takes the colours after
  // all of those, in its own order, and never one that a line uses. The focused ticker keeps the
  // accent even when its own file failed. With no focus, or one that is not among the items, it is
  // SD.seriesColors(items.length). Items that are not a list give no colours.
  SD.tickerColors = function (items, focus) {
    var list = Array.isArray(items) ? items : [];
    var base = SD.seriesColors(list.length);
    var at = -1;
    for (var i = 0; i < list.length && at < 0; i++) {
      if (typeof focus === "string" && list[i] && list[i].ticker === focus) { at = i; }
    }
    if (at < 0) { return base; }
    var out = [], next = 1, j;
    for (j = 0; j < list.length; j++) {
      if (j === at) { out.push(base[0]); }
      else if (list[j] && list[j].ok === true) { out.push(base[next++]); }
      else { out.push(undefined); }
    }
    for (j = 0; j < list.length; j++) {
      if (out[j] === undefined) { out[j] = base[next++]; }
    }
    return out;
  };
  // "r,g,b" (spaces allowed) and an opacity give an rgba() text; anything else gives undefined
  SD.rgb = function (triplet, alpha) {
    var m = typeof triplet === "string" ? /^\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*$/.exec(triplet) : null;
    if (!m) { return undefined; }
    var r = Number(m[1]), g = Number(m[2]), b = Number(m[3]);
    if (r > 255 || g > 255 || b > 255) { return undefined; }
    return "rgba(" + r + ", " + g + ", " + b + ", " + alpha + ")";
  };
  // before each chart: the theme's muted and grid colours, else the page's text colour as before
  function chartTextColour() {
    try {
      var defaults = window.Chart.defaults;
      var muted = SD.cssVar("--muted"), grid = SD.cssVar("--grid");
      var c = muted || window.getComputedStyle(document.body).color;
      if (c && defaults) { defaults.color = c; }
      if (grid && defaults) { defaults.borderColor = grid; }
    } catch (e) { /* no styles to read: the library keeps its own colour */ }
  }
  SD.chart = function (parent, config) {
    if (!window.Chart) { return null; }
    chartTextColour();
    SD.charts = SD.charts.filter(function (entry) {
      if (entry.parent === parent) { destroy(entry); return false; }
      return true;
    });
    // the box has a fixed height in the stylesheet, and the chart fills it at any width
    if (!config.options || typeof config.options !== "object") { config.options = {}; }
    if (config.options.maintainAspectRatio === undefined) { config.options.maintainAspectRatio = false; }
    var canvas = SD.el("canvas");
    parent.appendChild(canvas);
    var chart = new window.Chart(canvas, config);
    SD.charts.push({ parent: parent, chart: chart });
    return chart;
  };

  SD.block = function (item, id) {
    return item && item.panels && item.panels[id] ? item.panels[id] : null;
  };
  SD.none = function (body, items) {
    if (items.length) { return false; }
    body.appendChild(SD.el("p", "Pick a ticker to see this panel."));
    return true;
  };
  SD.chartBox = function (body) { return body.appendChild(SD.el("div", null, "chart")); };

  // SD.fitTable(parent, items, blockId, heads): the table of a block of the rates shape (a fit with
  // n, beta_rates, t_rates, beta_market, r2; or no fit and a reason), one row per item, drawn into
  // parent and returned. A row with a fit has six cells; a block without a fit gives two cells, the
  // ticker and the reason (or "-"), the second one across the other columns; an item with no block
  // gives "n/a" cells.
  // a number with two decimals; "0.00" never carries a sign, and a positive one carries "+" when asked
  function fixed(x, plus) {
    if (!ok(x)) { return "n/a"; }
    var t = x.toFixed(2);
    if (Number(t) === 0) { return "0.00"; }
    return plus && Number(t) > 0 ? "+" + t : t;
  }
  function fitRow(it, blockId) {
    var name = SD.text(it.ticker), b = SD.block(it, blockId);
    if (!b || typeof b !== "object") { return [name, "n/a", "n/a", "n/a", "n/a", "n/a"]; }
    var f = b.fit;
    if (!f || typeof f !== "object") {
      return [name, typeof b.reason === "string" && b.reason ? b.reason : "-"];
    }
    var market = f.beta_market === null || f.beta_market === undefined ? "-" : fixed(f.beta_market, false);
    return [name, fixed(f.beta_rates, true), fixed(f.t_rates, false), market, fixed(f.r2, false),
            ok(f.n) ? String(f.n) : "n/a"];
  }
  SD.fitTable = function (parent, items, blockId, heads) {
    var rows = items.map(function (it) { return fitRow(it, blockId); });
    var table = SD.table(parent, heads, rows);
    table.className = "wrap-cells";
    var trs = table.children[1].children;
    rows.forEach(function (r, i) { if (r.length === 2) { trs[i].children[1].colSpan = heads.length - 1; } });
    return table;
  };

  // SD.load(url, done): one request per address for the life of the page. Every caller, also one
  // that asks while the request is still under way or after it ended, gets done(data) once, with the
  // parsed object, or done(null) for any failure (no fetch, network, status, not JSON, not an object).
  // It never throws; a callback that throws does not stop the others.
  SD.loads = Object.create(null);
  function answer(done, data) {
    try { done(data); } catch (e) { /* the caller's own error stays the caller's */ }
  }
  function startLoad(entry, url) {
    function finish(data) {
      if (entry.finished) { return; }
      entry.finished = true;
      entry.data = data;
      var waiting = entry.waiting;
      entry.waiting = [];
      waiting.forEach(function (done) { answer(done, data); });
    }
    try {
      if (typeof window.fetch !== "function") { finish(null); return; }
      window.fetch(url).then(function (r) {
        if (!r || !r.ok) { throw new Error("status"); }
        return r.json();
      }).then(function (data) {
        finish(data !== null && typeof data === "object" ? data : null);
      }, function () { finish(null); });
    } catch (e) { finish(null); }
  }
  SD.load = function (url, done) {
    var entry = SD.loads[url], first = !entry;
    if (first) { entry = SD.loads[url] = { finished: false, data: null, waiting: [] }; }
    if (entry.finished) { answer(done, entry.data); } else { entry.waiting.push(done); }
    if (first) { startLoad(entry, url); }
  };

  window.SD = SD;
})();
"""
