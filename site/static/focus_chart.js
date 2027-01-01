(function () {
  "use strict";

  // Arithmetic for the focus chart: ranges, growth of 100, the joined date axis, compare lines,
  // events placed on the axis, tooltip text, and the coordinates of the cone and the brackets.
  // Every function up to buildView is pure and accepts wrong-typed input, giving back the empty
  // or null result, because the files come over the network. Only draw touches the page.

  var SESSIONS = { "1M": 21, "3M": 63, "6M": 126, "1Y": 252, "3Y": 756, "5Y": 1260 };
  var RANGE_ORDER = ["1M", "3M", "6M", "1Y", "3Y", "5Y"];
  var RANGE_SLACK = 10;
  var CONE_SESSIONS = 21;
  var KIND_LABELS = {
    EARNINGS: "Earnings", EX_DIVIDEND: "Ex-dividend", SPLIT: "Split",
    FOMC: "Fed decision", CPI: "CPI release", NFP: "Jobs report"
  };
  var MARKET_KINDS = ["FOMC", "CPI", "NFP"];

  function has(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }
  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function isArr(x) { return Array.isArray(x); }
  function isObj(x) { return x !== null && typeof x === "object" && !isArr(x); }
  function isStr(x) { return typeof x === "string"; }

  // ---- ranges ---------------------------------------------------------------------------

  function rangeEnabled(nReturns, range) {
    if (!isStr(range) || !has(SESSIONS, range)) { return false; }
    if (range === "1M") { return true; }
    if (!isNum(nReturns)) { return false; }
    return nReturns >= SESSIONS[range] - RANGE_SLACK;
  }

  function effectiveRange(nReturns, wanted) {
    if (rangeEnabled(nReturns, wanted)) { return wanted; }
    var at = RANGE_ORDER.indexOf(wanted);
    for (var i = at - 1; i >= 0; i--) {
      if (rangeEnabled(nReturns, RANGE_ORDER[i])) { return RANGE_ORDER[i]; }
    }
    return "1M";
  }

  function windowStart(nReturns, range) {
    if (!isNum(nReturns) || !isStr(range) || !has(SESSIONS, range)) { return 0; }
    return Math.max(0, nReturns - SESSIONS[range]);
  }

  // ---- growth of 100 --------------------------------------------------------------------

  function growthIndex(returns) {
    var out = [];
    if (!isArr(returns)) { return out; }
    var c = 1;
    for (var i = 0; i < returns.length; i++) {
      c = c * (1 + (isNum(returns[i]) ? returns[i] : 0));
      out.push(c);
    }
    return out;
  }

  function rebase(index, start) {
    var out = [];
    if (!isArr(index) || !isNum(start) || start < 0 || start >= index.length) { return out; }
    var base = index[start];
    for (var i = start; i < index.length; i++) {
      out.push(isNum(base) && base !== 0 && isNum(index[i]) ? 100 * index[i] / base : null);
    }
    return out;
  }

  function priceLine(price, returns) {
    if (!isNum(price) || price <= 0 || !isArr(returns)) { return null; }
    // one price per return: the last is today's, and each earlier one undoes the later return
    var n = returns.length;
    var out = new Array(n);
    if (n === 0) { return out; }
    out[n - 1] = price;
    var dead = false;   // a return of -1 or less cannot be undone: nothing earlier has a price
    for (var i = n - 1; i >= 1; i--) {
      var r = isNum(returns[i]) ? returns[i] : 0;
      var v = !dead && (1 + r) > 0 ? out[i] / (1 + r) : null;
      if (!isNum(v) || v <= 0) { v = null; dead = true; }
      out[i - 1] = v;
    }
    return out;
  }

  // ---- the date axis --------------------------------------------------------------------

  function joinAxis(pastDates, sessionsAhead, withFuture) {
    var labels = [];
    if (isArr(pastDates)) {
      for (var i = 0; i < pastDates.length; i++) { labels.push(pastDates[i]); }
    }
    var nPast = labels.length;
    if (withFuture && nPast > 0 && isArr(sessionsAhead)) {
      var last = labels[nPast - 1];
      var added = 0;
      for (var j = 0; j < sessionsAhead.length && added < CONE_SESSIONS; j++) {
        var d = sessionsAhead[j];
        if (isStr(d) && d > last) {
          labels.push(d);
          added += 1;
        }
      }
    }
    return { labels: labels, nPast: nPast };
  }

  function compareLine(item, windowDates) {
    var empty = { data: [], from: null };
    if (!isArr(windowDates)) { return empty; }
    var data = [];
    for (var k = 0; k < windowDates.length; k++) { data.push(null); }
    if (!isObj(item) || !isArr(item.returns) || !isArr(item.return_dates)) {
      return { data: data, from: null };
    }
    var c = growthIndex(item.returns);
    var at = Object.create(null);
    for (var i = 0; i < item.return_dates.length && i < c.length; i++) {
      if (isNum(item.returns[i]) && isStr(item.return_dates[i])) { at[item.return_dates[i]] = i; }
    }
    var j0 = -1;
    var from = null;
    for (var m = 0; m < windowDates.length; m++) {
      var j = at[windowDates[m]];
      if (j === undefined) { continue; }
      if (j0 < 0) { j0 = j; from = windowDates[m]; }
      var v = isNum(c[j0]) && c[j0] > 0 ? 100 * c[j] / c[j0] : null;
      data[m] = isNum(v) ? v : null;
    }
    if (j0 < 0 || !(isNum(c[j0]) && c[j0] > 0)) { from = null; }
    return { data: data, from: from };
  }

  // ---- events ---------------------------------------------------------------------------

  function inList(list, kind) { return isArr(list) && list.indexOf(kind) >= 0; }

  function tickerEvents(item, kinds) {
    var out = [];
    if (!isObj(item) || !isObj(item.chart) || !isArr(item.chart.events)) { return out; }
    var events = item.chart.events;
    for (var i = 0; i < events.length; i++) {
      var e = events[i];
      if (!isObj(e) || !inList(kinds, e.kind)) { continue; }
      if (e.kind === "EARNINGS" && item.kind === "etf") { continue; }
      out.push(e);
    }
    return out;
  }

  // true when the ticker's chart block holds at least one event of kind EARNINGS
  function chartHasEarnings(chart) {
    if (!isObj(chart) || !isArr(chart.events)) { return false; }
    for (var i = 0; i < chart.events.length; i++) {
      if (isObj(chart.events[i]) && chart.events[i].kind === "EARNINGS") { return true; }
    }
    return false;
  }

  function marketEvents(calendar, kinds) {
    var out = [];
    if (!isObj(calendar)) { return out; }
    var seen = Object.create(null);
    var lists = [calendar.past, calendar.events];
    for (var a = 0; a < lists.length; a++) {
      if (!isArr(lists[a])) { continue; }
      for (var i = 0; i < lists[a].length; i++) {
        var e = lists[a][i];
        if (!isObj(e) || !isStr(e.date) || !inList(MARKET_KINDS, e.kind) || !inList(kinds, e.kind)) { continue; }
        var key = e.date + " " + e.kind;
        if (seen[key]) { continue; }
        seen[key] = true;
        out.push({ date: e.date, kind: e.kind, label: KIND_LABELS[e.kind] });
      }
    }
    return out;
  }

  function placeEvents(events, labels) {
    if (!isArr(events) || !isArr(labels) || labels.length === 0) { return []; }
    var first = labels[0];
    var last = labels[labels.length - 1];
    var byIndex = Object.create(null);
    var order = [];
    for (var i = 0; i < events.length; i++) {
      var e = events[i];
      if (!isObj(e) || !isStr(e.date) || e.date < first || e.date > last) { continue; }
      var at = 0;
      while (at < labels.length && labels[at] < e.date) { at += 1; }
      if (at >= labels.length) { continue; }
      if (!byIndex[at]) {
        byIndex[at] = { index: at, events: [] };
        order.push(at);
      }
      byIndex[at].events.push(e);
    }
    order.sort(function (x, y) { return x - y; });
    var out = [];
    for (var k = 0; k < order.length; k++) { out.push(byIndex[order[k]]); }
    return out;
  }

  // ---- tooltip text ---------------------------------------------------------------------

  function signedPct(x) {
    if (!isNum(x)) { return "n/a"; }
    var text = (100 * x).toFixed(1) + "%";
    return x > 0 ? "+" + text : text;
  }

  function eventLines(group, typical, asOf) {
    var out = [];
    if (!isObj(group) || !isArr(group.events)) { return out; }
    for (var i = 0; i < group.events.length; i++) {
      var e = group.events[i];
      if (!isObj(e)) { continue; }
      var label = isStr(e.label) ? e.label : (has(KIND_LABELS, e.kind) ? KIND_LABELS[e.kind] : String(e.kind));
      var head = label + ", " + e.date;
      var done = has(e, "day_move") && isStr(asOf) && isStr(e.date) && e.date <= asOf;
      if (done) {
        out.push(head + ": " + signedPct(e.day_move) + " that session, " + signedPct(e.next_move) + " the next");
        continue;
      }
      out.push(head);
      if (e.kind === "EARNINGS" && isObj(typical) && isNum(typical.median) && isNum(typical.count)) {
        out.push("Typical move over two sessions: " + (100 * typical.median).toFixed(1) +
                 "% (median of " + typical.count + " reports)");
      }
    }
    return out;
  }

  // ---- marker styles --------------------------------------------------------------------
  // One colour (a custom property of the page's theme), one short label and one row of labels
  // per kind of marker. Several kinds can fall on one date: the group shows the first in KIND_ORDER.

  var KIND_VARS = {
    EARNINGS: "--mk-earn", EX_DIVIDEND: "--mk-div", SPLIT: "--mk-split",
    FOMC: "--mk-fed", CPI: "--mk-cpi", NFP: "--mk-cpi"
  };
  var KIND_SHORT = { EARNINGS: "Earnings", EX_DIVIDEND: "Div", SPLIT: "Split", FOMC: "Fed", CPI: "CPI", NFP: "Jobs" };
  var KIND_ORDER = ["EARNINGS", "SPLIT", "EX_DIVIDEND", "FOMC", "CPI", "NFP"];
  var KIND_ROW = { EARNINGS: 0, SPLIT: 1, EX_DIVIDEND: 1, FOMC: 2, CPI: 3, NFP: 3 };
  var OTHER_ROW = 3;
  var LABEL_ROW = 17;      // pixels of one row of labels (a label is 15 high)
  var LABEL_GAP = 6;       // pixels between the last row and the plot
  var DENSE_GROUPS = 40;

  // the group's kind: the first of KIND_ORDER present, else the first kind it holds
  function groupKind(events) {
    for (var k = 0; k < KIND_ORDER.length; k++) {
      for (var j = 0; j < events.length; j++) {
        if (isObj(events[j]) && events[j].kind === KIND_ORDER[k]) { return KIND_ORDER[k]; }
      }
    }
    for (var i = 0; i < events.length; i++) {
      if (isObj(events[i]) && isStr(events[i].kind) && events[i].kind !== "") { return events[i].kind; }
    }
    return "OTHER";
  }

  function markerStyles(groups, asOf) {
    var out = [];
    if (!isArr(groups)) { return out; }
    var raw = [];
    for (var g = 0; g < groups.length; g++) {
      var grp = groups[g];
      if (!isObj(grp) || !isArr(grp.events) || grp.events.length === 0) { continue; }
      var kind = groupKind(grp.events);
      var more = grp.events.length - 1;
      var date = isObj(grp.events[0]) ? grp.events[0].date : null;
      out.push({
        index: grp.index, kind: kind, row: has(KIND_ROW, kind) ? KIND_ROW[kind] : OTHER_ROW,
        text: (has(KIND_SHORT, kind) ? KIND_SHORT[kind] : kind) + (more > 0 ? " +" + more : ""),
        coming: isStr(asOf) && isStr(date) && date > asOf
      });
      raw.push(out[out.length - 1].row);
    }
    // the rows in use are renumbered 0, 1, 2, ... so that no gap is left above the plot
    var used = [];
    for (var r = 0; r < raw.length; r++) { if (used.indexOf(raw[r]) < 0) { used.push(raw[r]); } }
    used.sort(function (x, y) { return x - y; });
    for (var s = 0; s < out.length; s++) { out[s].row = used.indexOf(out[s].row); }
    return out;
  }

  function labelRows(styles) {
    if (!isArr(styles)) { return 0; }
    var seen = [];
    for (var i = 0; i < styles.length; i++) {
      if (isObj(styles[i]) && seen.indexOf(styles[i].row) < 0) { seen.push(styles[i].row); }
    }
    return seen.length;
  }

  // items are { x, w, row } (the middle and the width of a label, the row it sits in), in any order.
  // From the left, a label is kept unless it would start less than 3 px after the end of the last
  // kept label of its row; a kept label is pushed inside [left + 2, right - 2].
  function placeLabels(items, left, right) {
    var out = [];
    if (!isArr(items) || !isNum(left) || !isNum(right)) { return out; }
    var order = [];
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (isObj(it) && isNum(it.x) && isNum(it.w) && isNum(it.row)) { order.push(i); }
    }
    order.sort(function (p, q) { return items[p].x - items[q].x || p - q; });
    var ends = {};
    for (var k = 0; k < order.length; k++) {
      var item = items[order[k]];
      var x0 = Math.max(left + 2, Math.min(item.x - item.w / 2, right - item.w - 2));
      if (has(ends, item.row) && x0 < ends[item.row] + 3) { continue; }
      ends[item.row] = x0 + item.w;
      out.push({ x0: x0, w: item.w, row: item.row, i: order[k] });
    }
    return out;
  }

  // dotted lines fade when there are many of them
  function lineAlpha(n) { return n > DENSE_GROUPS ? 0.35 : 0.7; }

  function rangeLabel(label, lo, hi, digits) {
    if (!isNum(lo) || !isNum(hi)) { return label + ": n/a"; }
    return label + ": " + lo.toFixed(digits) + " to " + hi.toFixed(digits);
  }

  // ---- cone and brackets ----------------------------------------------------------------

  var BOUNDS = ["lo68", "hi68", "lo95", "hi95"];

  function allFinite(obj) {
    if (!isObj(obj)) { return false; }
    for (var b = 0; b < BOUNDS.length; b++) {
      if (!isNum(obj[BOUNDS[b]])) { return false; }
    }
    return true;
  }

  // whether the log holds another range for the item's session than the one drawn (the build says so)
  function loggedOther(item) {
    var bands = isObj(item.panels) ? item.panels.bands : null;
    return isObj(bands) && isArr(bands.logged_other) && bands.logged_other.length > 0;
  }

  function conePoints(cone, base, nPast, nTotal) {
    if (!isArr(cone) || cone.length === 0 || !isNum(base)) { return null; }
    if (!isNum(nPast) || !isNum(nTotal) || nPast < 1 || nTotal < 1) { return null; }
    var out = { lo68: [], hi68: [], lo95: [], hi95: [] };
    for (var b = 0; b < BOUNDS.length; b++) {
      for (var i = 0; i < nTotal; i++) { out[BOUNDS[b]].push(null); }
    }
    var anchor = nPast - 1;
    if (anchor < nTotal) {
      for (var a = 0; a < BOUNDS.length; a++) { out[BOUNDS[a]][anchor] = base; }
    }
    for (var p = 0; p < cone.length; p++) {
      var pt = cone[p];
      if (!isObj(pt) || !isNum(pt.k)) { continue; }
      var at = anchor + pt.k;
      if (at !== Math.floor(at) || at <= anchor || at >= nTotal) { continue; }
      if (!allFinite(pt)) { continue; }
      for (var c = 0; c < BOUNDS.length; c++) {
        out[BOUNDS[c]][at] = base * (1 + pt[BOUNDS[c]]);
      }
    }
    return out;
  }

  function bracketBars(brackets, labels, nPast, valueAt) {
    var out = [];
    if (!isArr(brackets) || !isArr(labels) || !isNum(nPast) || typeof valueAt !== "function") { return out; }
    var limit = Math.min(nPast, labels.length);
    for (var i = 0; i < brackets.length; i++) {
      var br = brackets[i];
      if (!allFinite(br)) { continue; }
      var index = labels.indexOf(br.outcome_date);
      if (index < 0 || index >= limit) { continue; }
      var base;
      try { base = valueAt(br.date); } catch (err) { continue; }
      if (!isNum(base)) { continue; }
      out.push({
        index: index,
        lo68: base * (1 + br.lo68), hi68: base * (1 + br.hi68),
        lo95: base * (1 + br.lo95), hi95: base * (1 + br.hi95)
      });
    }
    return out;
  }

  // The lowest and the highest value the bars reach, or null when there is none. The bars are drawn by
  // the plugin and are no dataset, so the value axis does not take them in unless it is told.
  function barReach(bars) {
    var out = null;
    if (!isArr(bars)) { return out; }
    for (var i = 0; i < bars.length; i++) {
      var bar = bars[i];
      if (!isObj(bar) || !isNum(bar.lo95) || !isNum(bar.hi95)) { continue; }
      if (out === null) { out = { lo: bar.lo95, hi: bar.hi95 }; }
      out.lo = Math.min(out.lo, bar.lo95);
      out.hi = Math.max(out.hi, bar.hi95);
    }
    return out;
  }

  // ---- what to draw ---------------------------------------------------------------------
  // buildView turns the page's choices into the lines, markers, bars and captions of one chart.
  // It does not touch the page, and it works when the page's common helpers (window.SD) are not
  // loaded yet: the lines then carry no colour.

  var CAP_GROWTH = "Growth of 100 from the left edge of the range, with dividends reinvested (total return).";
  var CAP_PRICE = "Adjusted close: past closes are adjusted for splits and dividends.";
  var CAP_COMPARE_LOCAL = "Compare shows every line as growth of 100, not as prices.";
  var CAP_CONE = "Shaded: the 68% and 95% ranges for the next 21 sessions, not a direction. Only the 5- and 21-session ranges are logged and graded; the sessions between are drawn for the eye.";
  var CAP_LOGGED_OTHER = "An earlier run logged a different range for this session. The logged range is the one that is graded, not the one drawn here.";
  var CAP_NO_CONE = "No projected range: it needs at least 22 closes, a close from the site's latest session and a forecast range for this ticker.";
  var CAP_NO_SESSIONS = "The projected range is not drawn: the list of coming sessions could not be built.";
  var CAP_BRACKETS = "Brackets: past monthly forecasts at 68% and 95%, drawn at their outcome dates; the line shows where the ticker landed.";
  var CAP_EARNINGS = "Earnings markers go back as far as the source's dates, at most the five years shown. The typical earnings move is the median absolute two-session move around past report dates (the session of the date and the next), shown from four reports on.";
  var CAP_MARKERS = "Dotted lines mark dates; they do not predict anything.";

  var GREY = "rgba(128, 128, 128, 0.85)";

  function colourAt(i) {
    var sd = window.SD;
    if (!sd || !isArr(sd.colors) || sd.colors.length === 0) { return undefined; }
    return sd.colors[i % sd.colors.length];
  }

  // "#rrggbb" and an opacity give an rgba() text; any other colour gives undefined
  function tint(colour, alpha) {
    var m = isStr(colour) ? /^#([0-9a-f]{6})$/i.exec(colour) : null;
    if (!m) { return undefined; }
    var n = parseInt(m[1], 16);
    return "rgba(" + ((n >> 16) & 255) + ", " + ((n >> 8) & 255) + ", " + (n & 255) + ", " + alpha + ")";
  }

  function padTo(data, length) {
    var out = [];
    for (var i = 0; i < length; i++) { out.push(i < data.length && isNum(data[i]) ? data[i] : null); }
    return out;
  }

  function buildView(view) {
    var v = isObj(view) ? view : {};
    var item = v.item;
    var ticker = isObj(item) && isStr(item.ticker) && item.ticker !== "" ? item.ticker : "this ticker";
    if (!isObj(item) || item.ok !== true || !isArr(item.returns) || item.returns.length === 0 ||
        !isArr(item.return_dates) || item.return_dates.length !== item.returns.length) {
      return { empty: "No data for " + ticker + "." };
    }
    var returns = item.returns;
    var n = returns.length;
    var others = isArr(v.others) ? v.others : [];
    var s = windowStart(n, effectiveRange(n, v.range));
    var windowDates = item.return_dates.slice(s);
    var chart = isObj(item.chart) ? item.chart : null;

    // price mode: only the local page, only one ticker, and only when there is a price to walk back from
    var C = growthIndex(returns);
    var P = v.local && others.length === 0 ? priceLine(item.price, returns) : null;
    var priceMode = P !== null;
    var values = padTo(priceMode ? P.slice(s) : rebase(C, s), n - s);
    function valueAt(d) {
      var i = item.return_dates.indexOf(d);
      if (i < 0) { return null; }
      if (priceMode) { return P[i]; }
      return isNum(C[s]) && C[s] !== 0 ? 100 * C[i] / C[s] : null;
    }

    // the axis grows into the future only for a ticker that is as fresh as the site
    var sessions = isObj(v.calendar) && isArr(v.calendar.sessions_ahead) ? v.calendar.sessions_ahead : [];
    var sameDay = isStr(item.as_of) && item.as_of === v.siteAsOf;
    var withFuture = sameDay && sessions.length > 0;
    var axis = joinAxis(windowDates, sessions, withFuture);
    var labels = axis.labels;
    var nPast = axis.nPast;

    var datasets = [{
      label: ticker + (priceMode ? ", adjusted close" : ", growth of 100"),
      data: padTo(values, labels.length), borderColor: colourAt(0), borderWidth: 2, pointRadius: 0
    }];
    var drawn = 0;
    for (var k = 0; k < others.length; k++) {
      var o = others[k];
      if (!isObj(o) || o.ok !== true) { continue; }
      var line = compareLine(o, windowDates);
      var name = isStr(o.ticker) ? o.ticker : "";
      if (line.from !== null && windowDates.length > 0 && line.from > windowDates[0]) {
        name = name + " (from " + line.from + ")";
      }
      drawn += 1;
      datasets.push({
        label: name, data: padTo(line.data, labels.length), borderColor: colourAt(drawn), borderWidth: 1, pointRadius: 0
      });
    }

    var cone = chart && isArr(chart.cone) ? chart.cone : [];
    var points = null;
    if (withFuture && labels.length > nPast) {
      points = conePoints(cone, values[values.length - 1], nPast, labels.length);
    }
    if (points !== null) {
      var base = colourAt(0);
      datasets.push({ label: "95% range, high", data: points.hi95, fill: false, borderWidth: 0, pointRadius: 0 });
      datasets.push({ label: "95% range", data: points.lo95, fill: "-1", borderWidth: 0, pointRadius: 0, backgroundColor: tint(base, 0.12) });
      datasets.push({ label: "68% range, high", data: points.hi68, fill: false, borderWidth: 0, pointRadius: 0 });
      datasets.push({ label: "68% range", data: points.lo68, fill: "-1", borderWidth: 0, pointRadius: 0, backgroundColor: tint(base, 0.25) });
    }

    var markers = v.markers;
    var groups = placeEvents(tickerEvents(item, markers).concat(marketEvents(v.calendar, markers)), labels);
    var bars = v.brackets ? bracketBars(chart ? chart.brackets : null, labels, nPast, valueAt) : [];

    var captions = [priceMode ? CAP_PRICE : CAP_GROWTH];
    if (v.local && drawn > 0) { captions.push(CAP_COMPARE_LOCAL); }
    if (points !== null) {
      captions.push(CAP_CONE);
      if (loggedOther(item)) { captions.push(CAP_LOGGED_OTHER); }
    } else if (sameDay && cone.length > 0 && sessions.length === 0) {
      captions.push(CAP_NO_SESSIONS);
    } else {
      captions.push(CAP_NO_CONE);
    }
    if (bars.length > 0) { captions.push(CAP_BRACKETS); }
    if (item.kind !== "etf" && inList(markers, "EARNINGS") && chartHasEarnings(chart)) { captions.push(CAP_EARNINGS); }
    if (groups.length > 0) { captions.push(CAP_MARKERS); }

    var styles = markerStyles(groups, item.as_of);
    return {
      labels: labels, nPast: nPast, datasets: datasets, groups: groups, bars: bars, captions: captions,
      styles: styles, labelRows: labelRows(styles), priceMode: priceMode,
      yTitle: priceMode ? "Adjusted close" : "Growth of 100 (total return)",
      typical: chart && isObj(chart.typical_earnings_move) ? chart.typical_earnings_move : null,
      asOf: item.as_of
    };
  }

  // ---- drawing --------------------------------------------------------------------------

  var LABEL_FONT = '600 10.5px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
  var LABEL_HEIGHT = 15;

  // A colour of the page's theme, read at the moment of drawing (a change of theme redraws the
  // chart); undefined when the page's helpers are missing or the property cannot be read.
  function themeRgb(property, alpha) {
    var sd = window.SD;
    if (!sd || typeof sd.cssVar !== "function" || typeof sd.rgb !== "function") { return undefined; }
    return sd.rgb(sd.cssVar(property), alpha);
  }

  // The colour of each kind of marker in the styles, read from the page once, at the start of a
  // drawing pass (the pass then asks for it as often as it likes; the next pass reads again, so a
  // change of theme shows). The function it returns gives an rgba() text for a kind and an
  // opacity, or undefined when the colour cannot be read.
  function kindColours(styles) {
    var triplets = Object.create(null);
    var sd = window.SD;
    if (isArr(styles) && sd && typeof sd.cssVar === "function" && typeof sd.rgb === "function") {
      for (var i = 0; i < styles.length; i++) {
        var kind = isObj(styles[i]) ? styles[i].kind : undefined;
        if (isStr(kind) && has(KIND_VARS, kind) && !has(triplets, kind)) {
          triplets[kind] = sd.cssVar(KIND_VARS[kind]);
        }
      }
    }
    return function (kind, alpha) {
      if (!isStr(kind) || !has(triplets, kind) || !sd || typeof sd.rgb !== "function") { return undefined; }
      return sd.rgb(triplets[kind], alpha);
    };
  }

  function grey(alpha) { return "rgba(128, 128, 128, " + alpha + ")"; }

  // the space above the plot for the rows of labels
  function labelPadding(rows) { return rows > 0 ? LABEL_ROW * rows + LABEL_GAP : 0; }

  // One rounded box per kept label in the padding above the plot, in the colour of its kind:
  // dashed for a date still to come. A context that cannot measure text draws none.
  function drawLabels(ctx, area, xScale, styles, kindRgb) {
    var rows = labelRows(styles);
    if (rows === 0 || typeof ctx.measureText !== "function") { return; }
    ctx.save();
    ctx.font = LABEL_FONT;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    var items = [];
    var from = [];
    for (var s = 0; s < styles.length; s++) {
      var st = styles[s];
      if (!isObj(st) || !isStr(st.text)) { continue; }
      var x = xScale.getPixelForValue(st.index);
      var measured = ctx.measureText(st.text);
      if (!isNum(x) || !isObj(measured) || !isNum(measured.width)) { continue; }
      items.push({ x: x, w: measured.width + 12, row: st.row });
      from.push(st);
    }
    var top = area.top - labelPadding(rows);
    var kept = placeLabels(items, area.left, area.right);
    for (var k = 0; k < kept.length; k++) {
      var p = kept[k];
      var style = from[p.i];
      var y0 = top + p.row * LABEL_ROW;
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") { ctx.roundRect(p.x0, y0, p.w, LABEL_HEIGHT, 7); }
      else { ctx.rect(p.x0, y0, p.w, LABEL_HEIGHT); }
      ctx.fillStyle = kindRgb(style.kind, 0.18) || grey(0.18);
      ctx.fill();
      ctx.strokeStyle = kindRgb(style.kind, 0.75) || grey(0.75);
      ctx.lineWidth = 1;
      ctx.setLineDash(style.coming ? [2, 2] : []);
      ctx.stroke();
      ctx.fillStyle = kindRgb(style.kind, 1) || GREY;
      ctx.fillText(style.text, p.x0 + p.w / 2, y0 + LABEL_HEIGHT / 2 + 0.5);
    }
    ctx.restore();
  }

  // Chart.js plugin: a dotted vertical line at each marked date, in the colour of its kind when
  // the styles (from markerStyles) are given, then, for each past forecast, a thin stroke for its
  // 95% range and a wide one for its 68% range at the date it covered, then the labels.
  function markerPlugin(groups, bars, styles) {
    var gs = isArr(groups) ? groups : [];
    var bs = isArr(bars) ? bars : [];
    var ss = isArr(styles) ? styles : [];
    return {
      id: "sdMarkers",
      afterDatasetsDraw: function (chart) {
        var ctx = chart ? chart.ctx : null;
        var area = chart ? chart.chartArea : null;
        var scales = chart ? chart.scales : null;
        if (!ctx || !area || !scales || !scales.x || !scales.y) { return; }
        var styleAt = Object.create(null);
        for (var q = 0; q < ss.length; q++) {
          if (isObj(ss[q]) && isNum(ss[q].index)) { styleAt[ss[q].index] = ss[q]; }
        }
        var alpha = lineAlpha(gs.length);
        var kindRgb = kindColours(ss);
        ctx.save();
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 4]);
        var g, x;
        for (g = 0; g < gs.length; g++) {
          x = isObj(gs[g]) ? scales.x.getPixelForValue(gs[g].index) : null;
          if (!isNum(x)) { continue; }
          var own = styleAt[gs[g].index];
          ctx.strokeStyle = (isObj(own) ? kindRgb(own.kind, alpha) : undefined) || GREY;
          ctx.beginPath();
          ctx.moveTo(x, area.top);
          ctx.lineTo(x, area.bottom);
          ctx.stroke();
        }
        ctx.setLineDash([]);
        var thin = tint(colourAt(0), 0.9) || GREY;
        var wide = tint(colourAt(0), 0.45) || GREY;
        for (var b = 0; b < bs.length; b++) {
          var bar = bs[b];
          if (!isObj(bar)) { continue; }
          x = scales.x.getPixelForValue(bar.index);
          var y95lo = scales.y.getPixelForValue(bar.lo95);
          var y95hi = scales.y.getPixelForValue(bar.hi95);
          var y68lo = scales.y.getPixelForValue(bar.lo68);
          var y68hi = scales.y.getPixelForValue(bar.hi68);
          if (!isNum(x) || !isNum(y95lo) || !isNum(y95hi) || !isNum(y68lo) || !isNum(y68hi)) { continue; }
          ctx.strokeStyle = thin;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(x, y95lo);
          ctx.lineTo(x, y95hi);
          ctx.stroke();
          ctx.strokeStyle = wide;
          ctx.lineWidth = 4;
          ctx.beginPath();
          ctx.moveTo(x, y68lo);
          ctx.lineTo(x, y68hi);
          ctx.stroke();
        }
        ctx.restore();
        drawLabels(ctx, area, scales.x, ss, kindRgb);
      }
    };
  }

  function copyOf(obj) {
    var out = {};
    for (var key in obj) { if (has(obj, key)) { out[key] = obj[key]; } }
    return out;
  }

  // the compare lines take these in the order the compare tickers appear, and then start again
  var COMPARE_VARS = ["--cmp1", "--cmp2", "--cmp3", "--cmp4", "--cmp5", "--cmp6", "--cmp7"];
  // the fourth compare line and the ones after it are dashed, so that no two lines of a chart
  // share both a colour and a dash
  var COMPARE_DASH = [6, 3];
  var SOLID_COMPARE = 3;      // the first three compare lines are solid; the ones after them are dashed

  // The datasets of buildView in the page's colours: the focused line in the accent over a faint
  // fill, the compare lines in the seven compare colours, the ranges as shades of the accent. A
  // colour that cannot be read stays what buildView gave. Read at draw time, so a change of
  // theme takes effect with the redraw. The datasets of buildView themselves are not changed.
  function styleDatasets(datasets) {
    var out = [];
    for (var i = 0; i < datasets.length; i++) {
      var d = copyOf(datasets[i]);
      var label = isStr(d.label) ? d.label : "";
      if (i === 0) {
        d.borderColor = themeRgb("--accent-rgb", 1) || d.borderColor;
        d.borderWidth = 2;
        d.fill = "start";
        d.backgroundColor = themeRgb("--accent-rgb", 0.10) || tint(d.borderColor, 0.10);
      } else if (label === "95% range") {
        d.backgroundColor = themeRgb("--accent-rgb", 0.11) || d.backgroundColor;
      } else if (label === "68% range") {
        d.backgroundColor = themeRgb("--accent-rgb", 0.24) || d.backgroundColor;
      } else if (label.indexOf(", high") < 0) {
        d.borderColor = themeRgb(COMPARE_VARS[(i - 1) % COMPARE_VARS.length], 1) || d.borderColor;
        d.borderWidth = 1.1;
        if (i > SOLID_COMPARE) { d.borderDash = COMPARE_DASH; }
      }
      out.push(d);
    }
    return out;
  }

  // Empties the box and draws the chart and its captions, or one line saying there is no data.
  // Needs the page's common helpers; without the chart library the captions are still shown.
  function draw(box, view) {
    var sd = window.SD;
    if (!sd || !box) { return; }
    var b = buildView(view);
    sd.clear(box);
    if (isStr(b.empty)) {
      box.appendChild(sd.el("p", b.empty));
      return;
    }
    var datasets = styleDatasets(b.datasets);
    var digits = b.priceMode ? 2 : 1;
    var yAxis = { position: "right", ticks: { maxTicksLimit: 7 }, title: { display: true, text: b.yTitle } };
    var reach = barReach(b.bars);
    if (reach !== null) { yAxis.suggestedMin = reach.lo; yAxis.suggestedMax = reach.hi; }
    var config = {
      type: "line",
      data: { labels: b.labels, datasets: datasets },
      plugins: [markerPlugin(b.groups, b.bars, b.styles)],
      options: {
        responsive: true,
        animation: false,
        interaction: { mode: "index", intersect: false },
        // the rows of marker labels sit in this space above the plot; the legend goes below the
        // plot so that it does not take the place between the labels and the plot
        layout: { padding: { top: labelPadding(b.labelRows) } },
        scales: {
          x: { ticks: { maxTicksLimit: 7, minRotation: 0, maxRotation: 0, autoSkip: true, autoSkipPadding: 12 } },
          y: yAxis
        },
        plugins: {
          legend: { position: "bottom", labels: { filter: function (l) { return l.text.indexOf(", high") < 0; } } },
          tooltip: {
            // one line for each range: the "high" datasets only carry the upper bound
            filter: function (item) {
              var label = isObj(item) && isObj(item.dataset) ? item.dataset.label : null;
              return !(isStr(label) && label.slice(-6) === ", high");
            },
            callbacks: {
              label: function (item) {
                if (!isObj(item)) { return ""; }
                var at = isNum(item.datasetIndex) ? item.datasetIndex : datasets.indexOf(item.dataset);
                var ds = at >= 0 && at < datasets.length ? datasets[at] : item.dataset;
                var name = isObj(ds) && isStr(ds.label) ? ds.label : "";
                var value = isObj(ds) && isArr(ds.data) ? ds.data[item.dataIndex] : null;
                if (at >= 1 && at < datasets.length && (name === "95% range" || name === "68% range")) {
                  return rangeLabel(name, value, datasets[at - 1].data[item.dataIndex], digits);
                }
                return name + ": " + (isNum(value) ? value.toFixed(digits) : "n/a");
              },
              afterBody: function (items) {
                if (!isArr(items) || items.length === 0 || !isObj(items[0])) { return []; }
                for (var g = 0; g < b.groups.length; g++) {
                  if (b.groups[g].index === items[0].dataIndex) { return eventLines(b.groups[g], b.typical, b.asOf); }
                }
                return [];
              }
            }
          }
        }
      }
    };
    sd.chart(sd.chartBox(box), config);
    for (var i = 0; i < b.captions.length; i++) { box.appendChild(sd.el("p", b.captions[i], "caption")); }
  }

  window.FocusChart = {
    SESSIONS: SESSIONS, RANGE_SLACK: RANGE_SLACK, CONE_SESSIONS: CONE_SESSIONS,
    KIND_LABELS: KIND_LABELS, MARKET_KINDS: MARKET_KINDS,
    KIND_VARS: KIND_VARS, KIND_SHORT: KIND_SHORT, KIND_ORDER: KIND_ORDER, KIND_ROW: KIND_ROW,
    LABEL_ROW: LABEL_ROW, DENSE_GROUPS: DENSE_GROUPS,
    markerStyles: markerStyles, labelRows: labelRows, placeLabels: placeLabels,
    lineAlpha: lineAlpha, rangeLabel: rangeLabel,
    CAP_GROWTH: CAP_GROWTH, CAP_PRICE: CAP_PRICE, CAP_COMPARE_LOCAL: CAP_COMPARE_LOCAL,
    CAP_CONE: CAP_CONE, CAP_LOGGED_OTHER: CAP_LOGGED_OTHER, CAP_NO_CONE: CAP_NO_CONE, CAP_NO_SESSIONS: CAP_NO_SESSIONS,
    CAP_BRACKETS: CAP_BRACKETS, CAP_EARNINGS: CAP_EARNINGS, CAP_MARKERS: CAP_MARKERS,
    buildView: buildView, markerPlugin: markerPlugin, draw: draw,
    rangeEnabled: rangeEnabled, effectiveRange: effectiveRange, windowStart: windowStart,
    growthIndex: growthIndex, rebase: rebase, priceLine: priceLine,
    joinAxis: joinAxis, compareLine: compareLine,
    tickerEvents: tickerEvents, marketEvents: marketEvents, placeEvents: placeEvents,
    signedPct: signedPct, eventLines: eventLines,
    conePoints: conePoints, bracketBars: bracketBars, barReach: barReach
  };
})();
