"""Tests for site/static/focus_chart.js: the focus chart's arithmetic, with no drawing.

Offline; made-up data only. A static test reads the file as text; the node tests (syntax, then a
harness of hand-checked values) run when `node` is on PATH.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from build import _WORDS as ADVICE_WORDS
from js_harness import FAKE_CHART_JS, FAKE_DOM_JS, write_common

REPO = Path(__file__).resolve().parent.parent
FOCUS = REPO / "site" / "static" / "focus_chart.js"
NODE = shutil.which("node")

needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

# character pairs and calls the published JavaScript must not contain (pairs built piecewise so
# that this file never holds them as one piece of text)
BANNED = ["=" + ">", "-" + ">", "<" + "-", "http", "innerHTML", "outerHTML", "insertAdjacentHTML",
          "document.write", "eval(", "localStorage"]


def test_static_text_rules():
    raw = FOCUS.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("ascii")  # raises when a byte is not ASCII
    for token in BANNED:
        assert token not in text, token
    assert not re.search(r"""["'`]/""", text), "a string starts with a slash"
    assert not ADVICE_WORDS.search(text)
    assert "window.FocusChart" in text


# the ten caption texts, verbatim (the harness compares against the file's own constants, so a
# typo in the file would otherwise pass)
CAPTIONS = {
    "CAP_GROWTH": "Growth of 100 from the left edge of the range, with dividends reinvested (total return).",
    "CAP_PRICE": "Adjusted close: past closes are adjusted for splits and dividends.",
    "CAP_COMPARE_LOCAL": "Compare shows every line as growth of 100, not as prices.",
    "CAP_CONE": "Shaded: the 68% and 95% ranges for the next 21 sessions, not a direction. "
                "Only the 5- and 21-session ranges are logged and graded; the sessions between "
                "are drawn for the eye.",
    "CAP_LOGGED_OTHER": "An earlier run logged a different range for this session. The logged range "
                        "is the one that is graded, not the one drawn here.",
    "CAP_NO_CONE": "No projected range: it needs at least 22 closes, a close from the site's "
                   "latest session and a forecast range for this ticker.",
    "CAP_NO_SESSIONS": "The projected range is not drawn: the list of coming sessions could not "
                       "be built.",
    "CAP_BRACKETS": "Brackets: past monthly forecasts at 68% and 95%, drawn at their outcome "
                    "dates; the line shows where the ticker landed.",
    "CAP_EARNINGS": "Earnings markers go back as far as the source's dates, at most the five years shown. "
                    "The typical earnings move is the median absolute two-session move around "
                    "past report dates (the session of the date and the next), shown from four "
                    "reports on.",
    "CAP_MARKERS": "Dotted lines mark dates; they do not predict anything.",
}


def test_caption_texts_are_verbatim_and_exported():
    text = FOCUS.read_text(encoding="ascii")
    assert len(CAPTIONS) == 10
    for name, caption in CAPTIONS.items():
        assert f'"{caption}"' in text, name
        assert re.search(rf"\b{name}: {name}\b", text), f"{name} is not exported under its own name"


@needs_node
def test_syntax():
    r = subprocess.run([NODE, "--check", str(FOCUS)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
__FAKE_DOM__
__FAKE_CHART__
vm.runInThisContext(fs.readFileSync(process.argv[3], "utf8"), { filename: "common.js" });
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"), { filename: "focus_chart.js" });

function eq(a, b) {
  const x = JSON.stringify(a), y = JSON.stringify(b);
  if (x !== y) { throw new Error("eq failed: " + x + " vs " + y); }
}
function near(a, b) {
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") {
    if (typeof a === "number" && typeof b === "number") {
      if (!(Math.abs(a - b) <= 1e-9)) { throw new Error("near failed: " + a + " vs " + b); }
      return;
    }
    if (a !== b) { throw new Error("near failed: " + JSON.stringify(a) + " vs " + JSON.stringify(b)); }
    return;
  }
  const ka = Object.keys(a), kb = Object.keys(b);
  if (ka.length !== kb.length) { throw new Error("near failed: keys " + JSON.stringify(a) + " vs " + JSON.stringify(b)); }
  for (const k of kb) { near(a[k], b[k]); }
}

var F = window.FocusChart;
var CAP_GROWTH = F.CAP_GROWTH, CAP_PRICE = F.CAP_PRICE, CAP_COMPARE_LOCAL = F.CAP_COMPARE_LOCAL,
    CAP_CONE = F.CAP_CONE, CAP_NO_CONE = F.CAP_NO_CONE, CAP_NO_SESSIONS = F.CAP_NO_SESSIONS,
    CAP_BRACKETS = F.CAP_BRACKETS, CAP_EARNINGS = F.CAP_EARNINGS, CAP_MARKERS = F.CAP_MARKERS;
// ranges
eq(F.rangeEnabled(5, "1M"), true); eq(F.rangeEnabled(29, "3M"), false); eq(F.rangeEnabled(53, "3M"), true);
eq(F.rangeEnabled(1255, "5Y"), true); eq(F.rangeEnabled(1249, "5Y"), false); eq(F.rangeEnabled(999, "9Y"), false);
eq(F.effectiveRange(300, "3Y"), "1Y"); eq(F.effectiveRange(300, "6M"), "6M"); eq(F.effectiveRange(5, "1Y"), "1M");
eq(F.windowStart(300, "1Y"), 48); eq(F.windowStart(1255, "5Y"), 0);
console.log("OK ranges");
// rebasing: returns 0.1, -0.5, 1.0, 0.1 give C = 1.1, 0.55, 1.1, 1.21
near(F.growthIndex([0.1, -0.5, 1.0, 0.1]), [1.1, 0.55, 1.1, 1.21]);
near(F.rebase(F.growthIndex([0.1, -0.5, 1.0, 0.1]), 1), [100, 200, 220]);
near(F.growthIndex([0.1, null, 0.1]), [1.1, 1.1, 1.21]);
near(F.priceLine(121, [0.1, -0.5, 1.0, 0.1]), [110, 55, 110, 121]);                    // 121/1.1, 110/2, 55/0.5
eq(F.priceLine(null, [0.1]), null); eq(F.priceLine(-1, [0.1]), null);
// a return of -1 (or below) cannot be undone: that slot's earlier neighbours are null, never Infinity, NaN or negative
function slotsOf(a) {
  return a.map(function (v) { return v === null ? "null" : (typeof v === "number" && isFinite(v) && v > 0 ? v : "BAD"); });
}
// price 100, returns 0.1, 0.2, -1, 0.5: slot 3 = 100, slot 2 = 100/1.5, the -1 return stops the walk
near(slotsOf(F.priceLine(100, [0.1, 0.2, -1, 0.5])), ["null", "null", 66.66666666666667, 100]);
// returns 0.1, -2, 0.2, 0.5: slot 3 = 100, slot 2 = 100/1.5, slot 1 = (100/1.5)/1.2 = 55.5556, the -2 return gives null
near(slotsOf(F.priceLine(100, [0.1, -2, 0.2, 0.5])), ["null", 55.55555555555556, 66.66666666666667, 100]);
console.log("OK rebase");
// axis
eq(F.joinAxis(["2026-12-17", "2026-12-18"], ["2026-12-18", "2026-12-21", "2026-12-22"], true),
   { labels: ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"], nPast: 2 });
eq(F.joinAxis(["2026-12-17", "2026-12-18"], ["2026-12-21"], false).labels.length, 2);
console.log("OK axis");
// compare
var W = ["2026-03-02", "2026-03-03", "2026-03-04"];
var late = F.compareLine({ returns: [0.5, 0.1], return_dates: ["2026-03-03", "2026-03-04"] }, W);
near(late.data, [null, 100, 110]); eq(late.from, "2026-03-03");
var gap = F.compareLine({ returns: [0.2, 0.1, 0.5], return_dates: ["2026-02-27", "2026-03-02", "2026-03-04"] }, W);
near(gap.data, [100, null, 150]); eq(gap.from, "2026-03-02");                            // C = 1.2, 1.32, 1.98
// the first return inside the window is -1: C = 0, 0, 0, so there is no base to divide by; every point is null, from is null
var wipe = F.compareLine({ returns: [-1, 0.5, 0.1], return_dates: ["2026-03-02", "2026-03-03", "2026-03-04"] }, W);
eq(wipe.data.map(function (v) { return v === null; }), [true, true, true]); eq(wipe.from, null);
console.log("OK compare");
// events
var labels = ["2026-07-31", "2026-08-03", "2026-08-04"];
eq(F.placeEvents([{ date: "2026-08-01", kind: "EARNINGS" }, { date: "2026-08-03", kind: "EX_DIVIDEND" },
                  { date: "2026-07-30", kind: "FOMC" }, { date: "2026-08-05", kind: "CPI" }], labels),
   [{ index: 1, events: [{ date: "2026-08-01", kind: "EARNINGS" }, { date: "2026-08-03", kind: "EX_DIVIDEND" }] }]);
var cal = { past: [{ date: "2026-10-28", kind: "FOMC", label: "FOMC decision" }],
            events: [{ date: "2026-12-09", kind: "FOMC", label: "x" }, { date: "2026-12-10", kind: "CPI", label: "y" },
                     { date: "2026-12-18", kind: "OPEX", label: "z" }, { date: "2027-01-08", kind: "NFP", label: "w" }] };
eq(F.marketEvents(cal, ["FOMC", "CPI", "NFP"]).map(function (e) { return e.date + " " + e.label; }),
   ["2026-10-28 Fed decision", "2026-12-09 Fed decision", "2026-12-10 CPI release", "2027-01-08 Jobs report"]);
eq(F.marketEvents(cal, ["CPI"]).length, 1); eq(F.marketEvents(null, ["FOMC"]), []);
eq(F.tickerEvents({ kind: "etf", chart: { events: [{ kind: "EARNINGS" }, { kind: "SPLIT" }] } }, ["EARNINGS", "SPLIT"]),
   [{ kind: "SPLIT" }]);
// a ticker whose chart block failed: a missing or null chart gives no events (hand value: nothing to filter)
eq(F.tickerEvents({ kind: "stock", chart: null }, ["SPLIT"]), []);
eq(F.tickerEvents({ kind: "stock" }, ["SPLIT"]), []);
console.log("OK events");
// text
eq(F.signedPct(0.1), "+10.0%"); eq(F.signedPct(-0.0106), "-1.1%"); eq(F.signedPct(0), "0.0%"); eq(F.signedPct(null), "n/a");
eq(F.eventLines({ index: 2, events: [{ date: "2026-03-05", kind: "EX_DIVIDEND", label: "Ex-dividend", day_move: 0.01, next_move: -0.02 }] }, null, "2026-03-06"),
   ["Ex-dividend, 2026-03-05: +1.0% that session, -2.0% the next"]);
eq(F.eventLines({ index: 4, events: [{ date: "2026-03-07", kind: "EARNINGS", label: "Earnings (expected)", day_move: null, next_move: null }] },
                { median: 0.045, count: 4 }, "2026-03-06"),
   ["Earnings (expected), 2026-03-07", "Typical move over two sessions: 4.5% (median of 4 reports)"]);
eq(F.eventLines({ index: 1, events: [{ date: "2026-03-04", kind: "FOMC", label: "Fed decision" }] }, null, "2026-03-06"),
   ["Fed decision, 2026-03-04"]);
// an event dated on the as-of day already has its moves (the boundary of "on or before")
eq(F.eventLines({ index: 2, events: [{ date: "2026-03-06", kind: "EX_DIVIDEND", label: "Ex-dividend", day_move: 0.01, next_move: 0.02 }] }, null, "2026-03-06"),
   ["Ex-dividend, 2026-03-06: +1.0% that session, +2.0% the next"]);
// a typical move without its count is skipped: the event line stands alone
eq(F.eventLines({ index: 4, events: [{ date: "2026-03-07", kind: "EARNINGS", label: "Earnings (expected)", day_move: null, next_move: null }] },
                { median: 0.04 }, "2026-03-06"),
   ["Earnings (expected), 2026-03-07"]);
console.log("OK text");
// cone and brackets
var cone = [{ k: 1, lo68: -0.01, hi68: 0.01, lo95: -0.02, hi95: 0.02 }, { k: 2, lo68: -0.02, hi68: 0.02, lo95: -0.04, hi95: 0.04 }];
var p = F.conePoints(cone, 110, 4, 6);
near(p.hi68, [null, null, null, 110, 111.1, 112.2]); near(p.lo95, [null, null, null, 110, 107.8, 105.6]);
near(F.conePoints(cone, 110, 4, 5).hi95, [null, null, null, 110, 112.2]);                // cut at nTotal
eq(F.conePoints([], 110, 4, 6), null);
// a missing cone gives null; a point with a null bound is null at that point in all four lines
// (hand value: 110 * (1 + 0.01) = 111.1 for the one point that is complete)
eq(F.conePoints(null, 110, 4, 6), null);
var holey = F.conePoints([{ k: 1, lo68: null, hi68: 0.01, lo95: -0.02, hi95: 0.02 },
                          { k: 2, lo68: -0.01, hi68: 0.01, lo95: -0.02, hi95: 0.02 }], 110, 4, 6);
near(holey.hi68, [null, null, null, 110, null, 111.1]); near(holey.lo95, [null, null, null, 110, null, 107.8]);
var vals = { "2026-03-04": 50 };
var fiveLabels = ["2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06", "2026-03-09"];
near(F.bracketBars([{ date: "2026-03-04", outcome_date: "2026-03-06", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 },
                    { date: "2026-01-02", outcome_date: "2026-03-06", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 },
                    { date: "2026-03-04", outcome_date: "2026-03-09", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 }],
                   fiveLabels, 4, function (d) { return vals[d]; }),
     [{ index: 3, lo68: 45, hi68: 55, lo95: 40, hi95: 60 }]);   // unknown base and a future outcome dropped
// a bracket with a null bound is skipped (only the complete one is left: 50 * 0.9 = 45, 50 * 1.1 = 55);
// a missing or non-array list of brackets is empty
near(F.bracketBars([{ date: "2026-03-04", outcome_date: "2026-03-06", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: null },
                    { date: "2026-03-04", outcome_date: "2026-03-06", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 }],
                   fiveLabels, 4, function (d) { return vals[d]; }),
     [{ index: 3, lo68: 45, hi68: 55, lo95: 40, hi95: 60 }]);
eq(F.bracketBars(null, fiveLabels, 4, function (d) { return vals[d]; }), []);
eq(F.bracketBars("abc", fiveLabels, 4, function (d) { return vals[d]; }), []);
console.log("OK cone");
// total functions: wrong-typed input gives the empty or null result, never a throw
eq(F.joinAxis(null, null, true), { labels: [], nPast: 0 });
eq(F.growthIndex(null), []); eq(F.placeEvents(null, null), []); eq(F.eventLines(null, null, null), []);
eq(F.compareLine(null, null), { data: [], from: null }); eq(F.marketEvents("x", "y"), []);
eq(F.tickerEvents(null, null), []); eq(F.rangeEnabled("a", "3M"), false);
// ---- the chart card: buildView, markerPlugin, draw
// hand view V: AAA has four returns 0.1, -0.5, 1.0, 0.1, so C = 1.1, 0.55, 1.1, 1.21 and the growth line is 100, 50, 100, 110
var item = { ticker: "AAA", kind: "stock", ok: true, as_of: "2026-03-06", price: 121,
  returns: [0.1, -0.5, 1.0, 0.1], return_dates: ["2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06"],
  chart: { cone: cone,
    brackets: [{ date: "2026-03-04", outcome_date: "2026-03-06", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 }],
    events: [{ date: "2026-03-07", kind: "EARNINGS", label: "Earnings (expected)", day_move: null, next_move: null },
             { date: "2026-03-05", kind: "EX_DIVIDEND", label: "Ex-dividend", day_move: 0.01, next_move: -0.02 }],
    typical_earnings_move: { median: 0.045, count: 4 } } };
var calendar = { sessions_ahead: ["2026-03-09", "2026-03-10"],
  past: [{ date: "2026-03-04", kind: "FOMC", label: "FOMC decision" }],
  events: [{ date: "2026-03-10", kind: "CPI", label: "CPI" }, { date: "2026-03-09", kind: "OPEX", label: "x" }] };
var ALL = ["EARNINGS", "EX_DIVIDEND", "SPLIT", "FOMC", "CPI", "NFP"];
var V = { item: item, others: [], range: "1Y", markers: ALL, brackets: true, calendar: calendar, siteAsOf: "2026-03-06", local: false };
var b = F.buildView(V);
eq(b.labels, ["2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06", "2026-03-09", "2026-03-10"]); eq(b.nPast, 4);
eq(b.datasets.map(function (d) { return d.label; }), ["AAA, growth of 100", "95% range, high", "95% range", "68% range, high", "68% range"]);
near(b.datasets[0].data, [100, 50, 100, 110, null, null]);                 // 1Y falls back to 1M: four returns
eq(b.datasets.map(function (d) { return d.fill; }).slice(1), [false, "-1", false, "-1"]);
near(b.datasets[3].data, [null, null, null, 110, 111.1, 112.2]);
eq(b.groups.map(function (g) { return g.index + ":" + g.events.map(function (e) { return e.kind; }).join("+"); }),
   ["1:FOMC", "2:EX_DIVIDEND", "4:EARNINGS", "5:CPI"]);                 // Saturday earnings on Monday 03-09; OPEX not a marker
near(b.bars, [{ index: 3, lo68: 45, hi68: 55, lo95: 40, hi95: 60 }]);   // base 50 on 2026-03-04
eq(b.captions, [CAP_GROWTH, CAP_CONE, CAP_BRACKETS, CAP_EARNINGS, CAP_MARKERS]); eq(b.yTitle, "Growth of 100 (total return)");
eq(b.typical, { median: 0.045, count: 4 }); eq(b.asOf, "2026-03-06");
// line style and colour: SD is loaded here, so the focus line takes its first colour; the cone lines have no points
eq(b.datasets[0].borderWidth, 2); eq(b.datasets[0].pointRadius, 0); eq(b.datasets[0].borderColor, SD.colors[0]);
eq(b.datasets.slice(1).map(function (d) { return d.pointRadius; }), [0, 0, 0, 0]);
// every line is as long as the joined axis (hand value: 4 past dates + 2 sessions ahead = 6)
eq(b.datasets.map(function (d) { return d.data.length; }), [6, 6, 6, 6, 6]);
// local, no compare: adjusted close, base 121, bracket base 55
var l = F.buildView(Object.assign({}, V, { local: true }));
near(l.datasets[0].data, [110, 55, 110, 121, null, null]); eq(l.datasets[0].label, "AAA, adjusted close");
near(l.bars, [{ index: 3, lo68: 49.5, hi68: 60.5, lo95: 44, hi95: 66 }]); eq(l.yTitle, "Adjusted close"); eq(l.captions[0], CAP_PRICE);
// the cone starts at the last price in price mode (hand values: base 121, 68% high bounds +0.01 and +0.02)
near(l.datasets[3].data, [null, null, null, 121, 122.21, 123.42]);
// local with compare: growth of 100 and the caption that says so
var bbb = { ticker: "BBB", ok: true, kind: "stock", returns: [0.5, 0.1], return_dates: ["2026-03-05", "2026-03-06"] };
var lc = F.buildView(Object.assign({}, V, { local: true, others: [bbb] }));
eq(lc.datasets[1].label, "BBB (from 2026-03-05)"); near(lc.datasets[1].data, [null, null, 100, 110, null, null]);
eq(lc.captions.slice(0, 2), [CAP_GROWTH, CAP_COMPARE_LOCAL]);
// a compare line is padded to the joined axis like the focus line (hand value: 6 labels, so 6 points each)
eq(lc.datasets.map(function (d) { return d.data.length; }), [6, 6, 6, 6, 6, 6]); eq(lc.datasets[1].borderWidth, 1);
eq(lc.yTitle, "Growth of 100 (total return)");
// a compare line that starts with the window carries the bare ticker; the public view never takes the price mode either
var ccc = { ticker: "CCC", ok: true, kind: "stock", returns: [0.2, 0.2, 0.2, 0.2], return_dates: item.return_dates };
eq(F.buildView(Object.assign({}, V, { others: [ccc] })).datasets[1].label, "CCC");
eq(F.buildView(Object.assign({}, V, { others: [ccc], local: true })).captions.slice(0, 2), [CAP_GROWTH, CAP_COMPARE_LOCAL]);
eq(F.buildView(Object.assign({}, V, { others: [ccc] })).captions.indexOf(CAP_COMPARE_LOCAL), -1);
// a compare ticker whose file failed is not drawn, and then the compare caption is not shown either
eq(F.buildView(Object.assign({}, V, { local: true, others: [{ ticker: "BBB", ok: false }] })).captions.indexOf(CAP_COMPARE_LOCAL), -1);
// stale ticker: no future part, no cone, coming earnings off the axis
var st = F.buildView(Object.assign({}, V, { siteAsOf: "2026-03-09" }));
eq(st.labels.length, 4); eq(st.datasets.length, 1); eq(st.captions.indexOf(CAP_NO_CONE) >= 0, true);
eq(st.groups.map(function (g) { return g.index; }), [1, 2]);
// no cone, no brackets switch, no markers, a fund, no data
eq(F.buildView(Object.assign({}, V, { item: Object.assign({}, item, { chart: Object.assign({}, item.chart, { cone: [] }) }) })).datasets.length, 1);
eq(F.buildView(Object.assign({}, V, { brackets: false })).bars, []);
eq(F.buildView(Object.assign({}, V, { markers: [] })).groups, []);
eq(F.buildView(Object.assign({}, V, { item: Object.assign({}, item, { kind: "etf" }) })).groups.map(function (g) { return g.index; }), [1, 2, 5]);
eq(F.buildView(Object.assign({}, V, { item: { ticker: "AAA", ok: false } })), { empty: "No data for AAA." });
eq(F.buildView(Object.assign({}, V, { item: Object.assign({}, item, { returns: [], return_dates: [] }) })).empty, "No data for AAA.");
// a ticker file whose chart block is null or missing still draws. Hand values: the line (1 dataset), the
// market markers on 2026-03-04 and 2026-03-10 (labels 1 and 5), no bars, no cone, a null typical move
[Object.assign({}, item, { chart: null }), (function () { var c = Object.assign({}, item); delete c.chart; return c; })()].forEach(function (nochart) {
  var nc = F.buildView(Object.assign({}, V, { item: nochart }));
  eq(nc.datasets.length, 1); eq(nc.bars, []); eq(nc.typical, null); eq(nc.asOf, "2026-03-06");
  eq(nc.groups.map(function (g) { return g.index; }), [1, 5]);
  eq(nc.captions, [CAP_GROWTH, CAP_NO_CONE, CAP_MARKERS]);               // no earnings events, so no earnings caption
  eq(nc.labels.length, 6);
});
// a stock whose chart holds events but none of kind EARNINGS gets no earnings caption either (hand value: the
// ex-dividend, the Fed day and the CPI day are markers, so the markers caption stays; cone and bracket are drawn)
var noearn = Object.assign({}, item, { chart: Object.assign({}, item.chart, { events: [item.chart.events[1]] }) });
eq(F.buildView(Object.assign({}, V, { item: noearn })).captions, [CAP_GROWTH, CAP_CONE, CAP_BRACKETS, CAP_MARKERS]);
// and the main view, whose chart does hold an earnings event, keeps it
eq(F.buildView(V).captions.indexOf(CAP_EARNINGS) >= 0, true);
// another range is logged for the session: said below the chart when the range is drawn, and only then
var rerun = Object.assign({}, item, { panels: { bands: { logged_other: ["21"] } } });
eq(F.buildView(Object.assign({}, V, { item: rerun })).captions,
   [CAP_GROWTH, CAP_CONE, F.CAP_LOGGED_OTHER, CAP_BRACKETS, CAP_EARNINGS, CAP_MARKERS]);
eq(F.buildView(Object.assign({}, V, { item: rerun })).datasets, F.buildView(V).datasets);
eq(F.buildView(Object.assign({}, V, { item: rerun, siteAsOf: "2026-03-09" })).captions.indexOf(F.CAP_LOGGED_OTHER), -1);
[null, {}, { bands: null }, { bands: {} }, { bands: { logged_other: [] } }, { bands: { logged_other: "21" } }].forEach(function (p) {
  eq(F.buildView(Object.assign({}, V, { item: Object.assign({}, item, { panels: p }) })).captions.indexOf(F.CAP_LOGGED_OTHER), -1);
});
// the cone caption. Today's ticker with a cone but no list of coming sessions says so; a stale ticker or an empty
// cone gets the plain one. Hand values for a missing calendar: 4 labels, the line only, the ex-dividend on label 2,
// the earnings (2026-03-07) off the axis, the bracket kept, so the captions are growth, no sessions, brackets, earnings, markers
var nosess = F.buildView(Object.assign({}, V, { calendar: null }));
eq(nosess.labels.length, 4); eq(nosess.datasets.length, 1);
eq(nosess.captions, [CAP_GROWTH, CAP_NO_SESSIONS, CAP_BRACKETS, CAP_EARNINGS, CAP_MARKERS]);
eq(F.buildView(Object.assign({}, V, { calendar: { sessions_ahead: [] } })).captions[1], CAP_NO_SESSIONS);
eq(F.buildView(Object.assign({}, V, { calendar: { events: [] } })).captions[1], CAP_NO_SESSIONS);
eq(F.buildView(Object.assign({}, V, { siteAsOf: "2026-03-09", calendar: null })).captions[1], CAP_NO_CONE);
eq(F.buildView(Object.assign({}, V, { calendar: null, item: Object.assign({}, item, { chart: Object.assign({}, item.chart, { cone: [] }) }) })).captions[1], CAP_NO_CONE);
eq(F.buildView(Object.assign({}, V, { calendar: null, item: Object.assign({}, item, { chart: null }) })).captions[1], CAP_NO_CONE);
// without the page's common helpers the view is still built, with no colour set
var sdKept = window.SD; delete window.SD;
var nosd = F.buildView(V);
window.SD = sdKept;
eq(nosd.datasets.length, 5); eq(nosd.datasets[0].borderColor, undefined); near(nosd.datasets[0].data, [100, 50, 100, 110, null, null]);
console.log("OK view");
// the plugin draws one dotted line per group and two strokes per bar
var calls = [], ctx = { save: function () { calls.push("save"); }, restore: function () { calls.push("restore"); },
  setLineDash: function (a) { calls.push("dash " + a.join(",")); }, beginPath: function () {},
  moveTo: function (x, y) { calls.push("move " + x + "," + y); }, lineTo: function (x, y) { calls.push("line " + x + "," + y); },
  stroke: function () { calls.push("stroke"); } };
F.markerPlugin([{ index: 1, events: [{ kind: "FOMC" }] }, { index: 4, events: [{ kind: "EARNINGS" }] }],
               [{ index: 3, lo68: 45, hi68: 55, lo95: 40, hi95: 60 }]).afterDatasetsDraw({ ctx: ctx,
  chartArea: { top: 0, bottom: 100, left: 0, right: 500 },
  scales: { x: { getPixelForValue: function (i) { return i * 10; } }, y: { getPixelForValue: function (v) { return 200 - v; } } } });
eq(calls.filter(function (c) { return c.indexOf("move") === 0; }), ["move 10,0", "move 40,0", "move 30,160", "move 30,155"]);
eq(calls.filter(function (c) { return c === "stroke"; }).length, 4); eq(calls[0], "save"); eq(calls[calls.length - 1], "restore");
eq(calls.indexOf("dash 4,4") < calls.indexOf("dash "), true);
eq(calls.filter(function (c) { return c.indexOf("line") === 0; }), ["line 10,100", "line 40,100", "line 30,140", "line 30,145"]);
eq(F.markerPlugin([], []).id, "sdMarkers");
console.log("OK plugin");
// draw: one live chart after two draws; tooltip text; captions in the box; no chart library is fine
var box = SD.el("div");
window.Chart = FakeChart; FakeChart.defaults = {}; FakeChart.made = [];
F.draw(box, V); F.draw(box, V);
var live = FakeChart.made.filter(function (m) { return !m.destroyed; });
eq(FakeChart.made.length, 2); eq(live.length, 1);
var conf = live[0].config;
eq(conf.type, "line"); eq(conf.plugins[0].id, "sdMarkers"); eq(conf.options.interaction.mode, "index");
eq(conf.data.labels, b.labels); eq(conf.data.datasets.length, 5);
eq(conf.options.plugins.tooltip.callbacks.afterBody([{ dataIndex: 4 }]),
   ["Earnings (expected), 2026-03-07", "Typical move over two sessions: 4.5% (median of 4 reports)"]);
eq(conf.options.plugins.tooltip.callbacks.afterBody([{ dataIndex: 2 }]), ["Ex-dividend, 2026-03-05: +1.0% that session, -2.0% the next"]);
eq(conf.options.plugins.tooltip.callbacks.afterBody([{ dataIndex: 0 }]), []);                 // a date with no marker
eq(conf.options.plugins.tooltip.callbacks.afterBody([]), []);
eq(conf.options.plugins.legend.labels.filter({ text: "95% range, high" }), false);
eq(conf.options.plugins.legend.labels.filter({ text: "AAA, growth of 100" }), true);
eq(conf.options.scales.y.title.text, "Growth of 100 (total return)");
var seen = allText(box);
b.captions.forEach(function (c) { if (seen.indexOf(c) < 0) { throw new Error("caption missing: " + c); } });
eq(collect(box, function (n) { return n.className === "caption"; }, []).length, b.captions.length);
if (/undefined|NaN|\bnull\b|Infinity|\[object/.test(seen)) { throw new Error("bad token in the card text: " + seen); }
// no data: one paragraph and no chart
var box2 = SD.el("div"); FakeChart.made = [];
F.draw(box2, Object.assign({}, V, { item: { ticker: "AAA", ok: false } }));
eq(box2.children.length, 1); eq(box2.children[0].tagName, "p"); eq(box2.children[0].textContent, "No data for AAA."); eq(FakeChart.made.length, 0);
// no chart library: nothing throws and the captions are there
window.Chart = undefined; FakeChart.made = [];
var box3 = SD.el("div");
F.draw(box3, V);
var seen3 = allText(box3);
b.captions.forEach(function (c) { if (seen3.indexOf(c) < 0) { throw new Error("caption missing without the library: " + c); } });
eq(FakeChart.made.length, 0);
console.log("OK draw");
// ---- the look: a colour and a label per marker kind, one line per range, theme colours
function grp(index, kinds, date) { return { index: index, events: kinds.map(function (k) { return { kind: k, date: date }; }) }; }
var D0 = "2026-03-06";                                                           // the as-of day of these hand cases
eq(F.markerStyles([grp(2, ["EARNINGS"], "2026-03-05")], D0),
   [{ index: 2, kind: "EARNINGS", row: 0, text: "Earnings", coming: false }]);
eq(F.markerStyles([grp(2, ["EX_DIVIDEND", "EARNINGS"], "2026-03-05")], D0),
   [{ index: 2, kind: "EARNINGS", row: 0, text: "Earnings +1", coming: false }]);     // first kind in KIND_ORDER, one more event
eq(F.markerStyles([grp(2, ["CPI", "FOMC", "NFP"], "2026-03-05")], D0)[0].text, "Fed +2");
var fedJobs = F.markerStyles([grp(1, ["FOMC"], "2026-03-04"), grp(3, ["NFP"], "2026-03-05")], D0);
eq(fedJobs.map(function (s) { return s.row; }), [0, 1]); eq(fedJobs.map(function (s) { return s.text; }), ["Fed", "Jobs"]);   // rows 2 and 3 close up
eq(F.labelRows(fedJobs), 2); eq(F.labelRows([]), 0); eq(F.labelRows(null), 0);
eq(F.markerStyles([grp(5, ["CPI"], "2026-03-10")], D0)[0].coming, true);
eq(F.markerStyles([grp(5, ["CPI"], D0)], D0)[0].coming, false);                      // on the as-of day is not coming
var two = F.markerStyles([grp(1, ["EARNINGS"], "2026-03-04"), grp(2, ["OTHER"], "2026-03-05")], D0);
eq(two.map(function (s) { return s.kind + ":" + s.text + ":" + s.row; }), ["EARNINGS:Earnings:0", "OTHER:OTHER:1"]);   // unknown kind last
eq(F.markerStyles([grp(2, ["OTHER"], "2026-03-05")], D0)[0].row, 0);
var shared = F.markerStyles([grp(1, ["SPLIT"], "2026-03-04"), grp(2, ["EX_DIVIDEND"], "2026-03-05"), grp(3, ["EARNINGS"], "2026-03-05")], D0);
eq(shared.map(function (s) { return s.row; }), [1, 1, 0]); eq(F.labelRows(shared), 2);   // split and dividend share a row
eq(F.markerStyles(null, D0), []); eq(F.markerStyles("x", D0), []); eq(F.markerStyles([null, { index: 1, events: [] }], D0), []);
eq(F.KIND_VARS, { EARNINGS: "--mk-earn", EX_DIVIDEND: "--mk-div", SPLIT: "--mk-split", FOMC: "--mk-fed", CPI: "--mk-cpi", NFP: "--mk-cpi" });
eq(F.KIND_SHORT, { EARNINGS: "Earnings", EX_DIVIDEND: "Div", SPLIT: "Split", FOMC: "Fed", CPI: "CPI", NFP: "Jobs" });
eq(F.KIND_ORDER, ["EARNINGS", "SPLIT", "EX_DIVIDEND", "FOMC", "CPI", "NFP"]);
eq(F.KIND_ROW, { EARNINGS: 0, SPLIT: 1, EX_DIVIDEND: 1, FOMC: 2, CPI: 3, NFP: 3 }); eq(F.LABEL_ROW, 17); eq(F.DENSE_GROUPS, 40);
// label placement (hand values: 50 - 20 = 30; the second starts at 40 < 70 + 3; the fourth is pushed from 280 to 310 - 40 - 2 = 268)
eq(F.placeLabels([{ x: 50, w: 40, row: 0 }, { x: 60, w: 40, row: 0 }, { x: 60, w: 40, row: 1 }, { x: 300, w: 40, row: 0 }], 0, 310),
   [{ x0: 30, w: 40, row: 0, i: 0 }, { x0: 40, w: 40, row: 1, i: 2 }, { x0: 268, w: 40, row: 0, i: 3 }]);
eq(F.placeLabels([], 0, 310), []); eq(F.placeLabels(null, 0, 310), []);
// any input order: the left label wins its row (x0 = 30, end 70; the label at 60 would start at 40)
eq(F.placeLabels([{ x: 60, w: 40, row: 0 }, { x: 50, w: 40, row: 0 }], 0, 310), [{ x0: 30, w: 40, row: 0, i: 1 }]);
// a label exactly 3 px after the last one is kept (x0 73 against end 70), 2 px is dropped
eq(F.placeLabels([{ x: 50, w: 40, row: 0 }, { x: 93, w: 40, row: 0 }], 0, 310).length, 2);
eq(F.placeLabels([{ x: 50, w: 40, row: 0 }, { x: 92, w: 40, row: 0 }], 0, 310).length, 1);
// the left edge: x 5 and w 40 would start at -15, so it starts at left + 2
eq(F.placeLabels([{ x: 5, w: 40, row: 0 }], 10, 310), [{ x0: 12, w: 40, row: 0, i: 0 }]);
eq(F.lineAlpha(40), 0.7); eq(F.lineAlpha(41), 0.35); eq(F.lineAlpha(0), 0.7);
eq(F.rangeLabel("95% range", 96.234, 104.06, 1), "95% range: 96.2 to 104.1");
eq(F.rangeLabel("68% range", 119.789, 122.2, 2), "68% range: 119.79 to 122.20");
eq(F.rangeLabel("95% range", null, 104.06, 1), "95% range: n/a"); eq(F.rangeLabel("95% range", 96, NaN, 1), "95% range: n/a");
eq(F.rangeLabel("95% range", undefined, undefined, 1), "95% range: n/a");
// buildView carries the styles of its groups and the number of label rows (hand values: FOMC row 2, ex-dividend row 1,
// earnings row 0, CPI row 3, all in use, so four rows; the earnings and CPI groups are after the as-of day)
eq(b.styles.length, b.groups.length);
eq(b.styles.map(function (s) { return s.kind + ":" + s.row + ":" + s.coming; }), ["FOMC:2:false", "EX_DIVIDEND:1:false", "EARNINGS:0:true", "CPI:3:true"]);
eq(b.labelRows, new Set(b.styles.map(function (s) { return s.row; })).size); eq(b.labelRows, 4);
eq(F.buildView(Object.assign({}, V, { markers: [] })).labelRows, 0); eq(F.buildView(Object.assign({}, V, { markers: [] })).styles, []);
console.log("OK look");
// the plugin: a label per kept group in the padding above the plot, in its kind's colour
function recordingCtx(withText) {
  var out = { calls: [], fills: [], strokes: [] };
  var c = { save: function () {}, restore: function () {}, beginPath: function () {}, moveTo: function () {}, lineTo: function () {},
    stroke: function () { out.strokes.push(c.strokeStyle + "|" + c.lineWidth); },
    setLineDash: function (a) { out.calls.push("dash " + a.join(",")); } };
  if (withText) {
    c.measureText = function (t) { return { width: 30 }; };
    c.roundRect = function (x, y, w, h) { out.calls.push("box " + x + "," + y + "," + w + "," + h); };
    c.rect = function (x, y, w, h) { out.calls.push("rect " + x + "," + y + "," + w + "," + h); };
    c.fill = function () { out.fills.push(c.fillStyle); };
    c.fillText = function (t, x, y) { out.calls.push("text " + t + " " + x + "," + y + " " + c.fillStyle); };
  }
  out.ctx = c;
  return out;
}
var AREA = { top: 50, bottom: 150, left: 0, right: 500 };
var XS = { x: { getPixelForValue: function (i) { return i * 10; } }, y: { getPixelForValue: function (v) { return 200 - v; } } };
var pg = [grp(1, ["FOMC"], "2026-03-04"), grp(4, ["EARNINGS"], "2026-03-07")];
var ps = F.markerStyles(pg, D0);                                                   // earnings row 0 (coming), Fed row 1; padding 17 * 2 + 6 = 40
// no stylesheet: grey lines and grey labels, text drawn when the context can measure it
var rg = recordingCtx(true);
F.markerPlugin(pg, [], ps).afterDatasetsDraw({ ctx: rg.ctx, chartArea: AREA, scales: XS });
eq(rg.strokes.slice(0, 2), ["rgba(128, 128, 128, 0.85)|1", "rgba(128, 128, 128, 0.85)|1"]);
// Fed at x 10: w 42, x0 = max(2, 10 - 21) = 2, y0 = 50 - 40 + 17 = 27; earnings at x 40: x0 = 19, y0 = 10; text at x0 + 21, y0 + 8
eq(rg.calls.filter(function (c) { return c.indexOf("box") === 0 || c.indexOf("text") === 0; }),
   ["box 2,27,42,15", "text Fed 23,35 rgba(128, 128, 128, 0.85)", "box 19,10,42,15", "text Earnings 40,18 rgba(128, 128, 128, 0.85)"]);
eq(rg.calls.indexOf("dash 2,2") > rg.calls.indexOf("text Fed 23,35 rgba(128, 128, 128, 0.85)"), true);   // only the coming one is dashed
eq(rg.fills, ["rgba(128, 128, 128, 0.18)", "rgba(128, 128, 128, 0.18)"]);
// a context that cannot measure text draws the lines and no labels, and a plugin without styles draws no labels
var rn = recordingCtx(false);
F.markerPlugin(pg, [], ps).afterDatasetsDraw({ ctx: rn.ctx, chartArea: AREA, scales: XS });
eq(rn.strokes.length, 2); eq(rn.fills, []);
var ro = recordingCtx(true);
F.markerPlugin(pg, []).afterDatasetsDraw({ ctx: ro.ctx, chartArea: AREA, scales: XS });
eq(ro.calls.filter(function (c) { return c.indexOf("text") === 0; }), []);
// with the theme: each line in its kind's colour at 0.7 (two groups), the box at 0.18 and 0.75, the text at 1
var themed = { "--mk-fed": "232, 164, 60", "--mk-earn": "76,141,255" };
window.getComputedStyle = function () { return { getPropertyValue: function (n) { return themed[n] || ""; } }; };
var rt = recordingCtx(true);
F.markerPlugin(pg, [], ps).afterDatasetsDraw({ ctx: rt.ctx, chartArea: AREA, scales: XS });
eq(rt.strokes.slice(0, 2), ["rgba(232, 164, 60, 0.7)|1", "rgba(76, 141, 255, 0.7)|1"]);
eq(rt.fills, ["rgba(232, 164, 60, 0.18)", "rgba(76, 141, 255, 0.18)"]);
eq(rt.strokes.slice(2), ["rgba(232, 164, 60, 0.75)|1", "rgba(76, 141, 255, 0.75)|1"]);
eq(rt.calls.filter(function (c) { return c.indexOf("text") === 0; }),
   ["text Fed 23,35 rgba(232, 164, 60, 1)", "text Earnings 40,18 rgba(76, 141, 255, 1)"]);
// more than 40 groups: the lines go to 0.35
var many = [], k;
for (k = 0; k < 41; k++) { many.push(grp(k, ["EARNINGS"], "2026-03-04")); }
var rm = recordingCtx(false);
F.markerPlugin(many, [], F.markerStyles(many, D0)).afterDatasetsDraw({ ctx: rm.ctx, chartArea: AREA, scales: XS });
eq(rm.strokes[0], "rgba(76, 141, 255, 0.35)|1");
// the theme is read when the plugin draws: a new colour shows without a new plugin
themed["--mk-fed"] = "1,2,3";
var rt2 = recordingCtx(false);
F.markerPlugin(pg, [], ps).afterDatasetsDraw({ ctx: rt2.ctx, chartArea: AREA, scales: XS });
eq(rt2.strokes[0], "rgba(1, 2, 3, 0.7)|1");
delete window.getComputedStyle;
console.log("OK colours");
// draw: theme colours, label padding, value axis on the right, one line per range in the tooltip
window.Chart = FakeChart; FakeChart.defaults = {}; FakeChart.made = [];
var boxL = SD.el("div");
F.draw(boxL, V);
var c0 = FakeChart.made[0].config;
eq(c0.data.datasets[0].borderColor, SD.colors[0]);                                  // no stylesheet: today's colour
eq(c0.data.datasets[0].fill, "start"); eq(c0.data.datasets[0].borderWidth, 2);
eq(c0.options.layout.padding.top, 17 * b.labelRows + 6); eq(c0.options.layout.padding.top, 74);
eq(c0.options.scales.y.position, "right"); eq(c0.options.scales.y.title.text, "Growth of 100 (total return)");
eq(c0.options.scales.x.ticks.maxTicksLimit <= 7, true); eq(c0.options.scales.y.ticks.maxTicksLimit <= 7, true);
eq(c0.options.scales.x.ticks.maxRotation, 0); eq(c0.options.scales.x.ticks.minRotation, 0);
eq(c0.plugins[0].id, "sdMarkers");
// the bars of the past forecasts are not datasets, so the value axis is told how far they reach: here one bar goes
// above and below every line (hand values: base 50, bounds -0.4 and +2.0, so 30 and 150; the lines span 50 to 114.4)
near([c0.options.scales.y.suggestedMin, c0.options.scales.y.suggestedMax], [40, 60]);        // the bar of V itself
var tallItem = Object.assign({}, item, { chart: Object.assign({}, item.chart, { brackets: [
  { date: "2026-03-04", outcome_date: "2026-03-06", lo68: -0.2, hi68: 1.0, lo95: -0.4, hi95: 2.0 },
  { date: "2026-03-04", outcome_date: "2026-03-05", lo68: -0.1, hi68: 0.1, lo95: -0.2, hi95: 0.2 }] }) });
FakeChart.made = []; F.draw(boxL, Object.assign({}, V, { item: tallItem }));
var yTall = FakeChart.made[0].config.options.scales.y;
near([yTall.suggestedMin, yTall.suggestedMax], [30, 150]);
// with the past forecasts switched off, or none to draw, the axis follows the lines alone
FakeChart.made = []; F.draw(boxL, Object.assign({}, V, { item: tallItem, brackets: false }));
eq(["suggestedMin", "suggestedMax"].map(function (k) { return k in FakeChart.made[0].config.options.scales.y; }), [false, false]);
eq(F.barReach([]), null); eq(F.barReach(null), null); eq(F.barReach([null, { lo95: "a", hi95: 3 }]), null);
var tt = c0.options.plugins.tooltip, dsL = c0.data.datasets;
eq(tt.filter({ dataset: { label: "95% range, high" } }), false); eq(tt.filter({ dataset: { label: "68% range, high" } }), false);
eq(tt.filter({ dataset: { label: "95% range" } }), true); eq(tt.filter({ dataset: { label: "AAA, growth of 100" } }), true);
// the low bound with the value of the dataset before it (hand values, growth of 100: base 110, 68% at +-1% on the first session)
eq(tt.callbacks.label({ datasetIndex: 4, dataIndex: 4, dataset: dsL[4] }), F.rangeLabel("68% range", dsL[4].data[4], dsL[3].data[4], 1));
eq(tt.callbacks.label({ datasetIndex: 4, dataIndex: 4, dataset: dsL[4] }), "68% range: 108.9 to 111.1");
eq(tt.callbacks.label({ datasetIndex: 2, dataIndex: 5, dataset: dsL[2] }), "95% range: 105.6 to 114.4");
eq(tt.callbacks.label({ datasetIndex: 0, dataIndex: 3, dataset: dsL[0] }), "AAA, growth of 100: 110.0");
eq(tt.callbacks.afterBody([{ dataIndex: 2 }]), ["Ex-dividend, 2026-03-05: +1.0% that session, -2.0% the next"]);   // event lines stay
// price mode: two decimals (base 121: 68% at +-1% is 119.79 to 122.21)
FakeChart.made = [];
F.draw(SD.el("div"), Object.assign({}, V, { local: true }));
var cp2 = FakeChart.made[0].config, dsP = cp2.data.datasets;
eq(cp2.options.plugins.tooltip.callbacks.label({ datasetIndex: 4, dataIndex: 4, dataset: dsP[4] }), "68% range: 119.79 to 122.21");
eq(cp2.options.plugins.tooltip.callbacks.label({ datasetIndex: 0, dataIndex: 3, dataset: dsP[0] }), "AAA, adjusted close: 121.00");
// a point with no value says n/a, not NaN
eq(tt.callbacks.label({ datasetIndex: 4, dataIndex: 0, dataset: dsL[4] }), "68% range: n/a");
// every marker switched off: no padding above the plot
FakeChart.made = [];
F.draw(SD.el("div"), Object.assign({}, V, { markers: [] }));
eq(FakeChart.made[0].config.options.layout.padding.top, 0);
// compare lines are 1.1 wide; the fills are the accent at 0.24 and 0.11 (no stylesheet: unchanged)
var ddd = { ticker: "DDD", ok: true, kind: "stock", returns: [0.2, 0.2, 0.2, 0.2], return_dates: item.return_dates };
FakeChart.made = [];
F.draw(SD.el("div"), Object.assign({}, V, { others: [ccc, ddd] }));
eq(FakeChart.made[0].config.data.datasets.slice(1, 3).map(function (d) { return d.borderWidth; }), [1.1, 1.1]);
// with the theme
var skin = { "--accent-rgb": "76,141,255", "--cmp1": "232, 164, 60", "--cmp2": "46,200,150", "--mk-earn": "10,20,30" };
window.getComputedStyle = function () { return { getPropertyValue: function (n) { return skin[n] || ""; } }; };
FakeChart.made = [];
F.draw(SD.el("div"), Object.assign({}, V, { others: [ccc, ddd] }));
var ds3 = FakeChart.made[0].config.data.datasets;
eq(ds3.map(function (d) { return d.label; }).slice(0, 3), ["AAA, growth of 100", "CCC", "DDD"]);
eq(ds3[0].borderColor, "rgba(76, 141, 255, 1)"); eq(ds3[0].fill, "start"); eq(ds3[0].backgroundColor, "rgba(76, 141, 255, 0.1)");
eq(ds3[1].borderColor, "rgba(232, 164, 60, 1)"); eq(ds3[2].borderColor, "rgba(46, 200, 150, 1)");
eq(ds3[1].borderWidth, 1.1); eq(ds3[2].borderWidth, 1.1); eq(ds3[0].borderWidth, 2);
eq(ds3[3].label, "95% range, high"); eq(ds3[4].backgroundColor, "rgba(76, 141, 255, 0.11)"); eq(ds3[6].backgroundColor, "rgba(76, 141, 255, 0.24)");
eq(ds3[4].fill, "-1"); eq(ds3[6].fill, "-1");
// the datasets of buildView itself are not changed by drawing
eq(F.buildView(V).datasets[0].borderColor, SD.colors[0]);
delete window.getComputedStyle;
window.Chart = undefined;
console.log("OK drawlook");
// ---- compare line colours, date labels, marker colours
// the compare lines take --cmp1, --cmp2, --cmp3 in the order the compare tickers appear, then start again
var eee = { ticker: "EEE", ok: true, kind: "stock", returns: [0.2, 0.2, 0.2, 0.2], return_dates: item.return_dates };
var fff = { ticker: "FFF", ok: true, kind: "stock", returns: [0.2, 0.2, 0.2, 0.2], return_dates: item.return_dates };
var skinA = { "--accent-rgb": "76,141,255", "--cmp1": "10, 20, 30", "--cmp2": "40, 50, 60", "--cmp3": "70, 80, 90",
              "--cmp4": "11, 21, 31", "--cmp5": "41, 51, 61", "--cmp6": "71, 81, 91", "--cmp7": "101, 111, 121" };
window.getComputedStyle = function () { return { getPropertyValue: function (n) { return skinA[n] || ""; } }; };
window.Chart = FakeChart; FakeChart.defaults = {};
function lineColours(others, from, to) {
  FakeChart.made = [];
  F.draw(SD.el("div"), Object.assign({}, V, { others: others }));
  return FakeChart.made[0].config.data.datasets.slice(from, to).map(function (d) { return d.borderColor; });
}
eq(lineColours([ccc, ddd, eee], 1, 4), ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)", "rgba(70, 80, 90, 1)"]);
eq(lineColours([ccc, ddd], 1, 3), ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)"]);
eq(lineColours([ccc, ddd, eee, fff], 1, 5),
   ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)", "rgba(70, 80, 90, 1)", "rgba(11, 21, 31, 1)"]);
// up to eight tickers: seven compare lines take --cmp1 to --cmp7 in order, solid for the first three and dashed [6, 3] after
function cmpTicker(name) { return { ticker: name, ok: true, kind: "stock", returns: [0.2, 0.2, 0.2, 0.2], return_dates: item.return_dates }; }
var seven = ["C1", "C2", "C3", "C4", "C5", "C6", "C7"].map(cmpTicker);
eq(lineColours(seven, 1, 8), ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)", "rgba(70, 80, 90, 1)", "rgba(11, 21, 31, 1)",
                              "rgba(41, 51, 61, 1)", "rgba(71, 81, 91, 1)", "rgba(101, 111, 121, 1)"]);
var sevenSets = FakeChart.made[0].config.data.datasets;
eq(sevenSets.slice(1, 8).map(function (d) { return d.label; }), ["C1", "C2", "C3", "C4", "C5", "C6", "C7"]);
eq(sevenSets.slice(1, 4).map(function (d) { return d.borderDash; }), [undefined, undefined, undefined]);
eq(sevenSets.slice(4, 8).map(function (d) { return d.borderDash; }), [[6, 3], [6, 3], [6, 3], [6, 3]]);
eq(sevenSets[0].borderDash, undefined);                                    // the focused line stays solid
eq(sevenSets.slice(8).filter(function (d) { return d.borderDash !== undefined; }).length, 0);   // the ranges are not dashed
// the eighth compare line starts the colours again (--cmp1) and is dashed; the ninth takes --cmp2
var nine = seven.concat([cmpTicker("C8"), cmpTicker("C9")]);
eq(lineColours(nine, 8, 10), ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)"]);
eq(FakeChart.made[0].config.data.datasets.slice(8, 10).map(function (d) { return d.borderDash; }), [[6, 3], [6, 3]]);
// the datasets of buildView themselves carry no dash: it is added at drawing
eq(F.buildView(Object.assign({}, V, { others: seven })).datasets.slice(1, 8).map(function (d) { return d.borderDash; }),
   [undefined, undefined, undefined, undefined, undefined, undefined, undefined]);
// a compare ticker whose file failed is not drawn, so it does not use up a colour
eq(lineColours([ccc, { ticker: "BAD", ok: false }, ddd], 1, 3), ["rgba(10, 20, 30, 1)", "rgba(40, 50, 60, 1)"]);
// the Compare bars and the chart agree: for each ticker that is drawn, SD.tickerColors gives the colour the chart gives its line
function triple(c) { return c.match(/\d+/g).slice(0, 3).join(","); }
var fwItems = [cmpTicker("C1"), { ticker: "BAD", ok: false }, cmpTicker("C3"), cmpTicker("C4")];
["C1", "C3", "C4"].forEach(function (focus) {
  var fwFocus = fwItems.filter(function (it) { return it.ticker === focus; })[0];
  var fwOthers = fwItems.filter(function (it) { return it.ok === true && it.ticker !== focus; });
  FakeChart.made = [];
  F.draw(SD.el("div"), Object.assign({}, V, { item: fwFocus, others: fwOthers }));
  var fwSets = FakeChart.made[0].config.data.datasets;
  var fwBars = SD.tickerColors(fwItems, focus);
  eq(fwSets[0].label.indexOf(focus), 0);
  eq(triple(fwBars[fwItems.indexOf(fwFocus)]), triple(fwSets[0].borderColor), "focus line, focus " + focus);
  fwOthers.forEach(function (o, k) {
    eq(fwSets[k + 1].label.indexOf(o.ticker), 0);
    eq(triple(fwBars[fwItems.indexOf(o)]), triple(fwSets[k + 1].borderColor), "line of " + o.ticker + ", focus " + focus);
  });
  var drawn = fwSets.slice(0, 1 + fwOthers.length).map(function (d) { return triple(d.borderColor); });
  eq(drawn.indexOf(triple(fwBars[1])), -1, "the failed item takes no drawn line's colour, focus " + focus);
});
// the date labels skip each other with room between them, never rotate
FakeChart.made = [];
F.draw(SD.el("div"), V);
var xt = FakeChart.made[0].config.options.scales.x.ticks;
eq(xt.autoSkip, true); eq(xt.autoSkipPadding, 12); eq(xt.maxRotation, 0); eq(xt.minRotation, 0); eq(xt.maxTicksLimit, 7);
// each kind's colour is read once for a whole pass, and read again on the next pass
var fifty = [], kk;
for (kk = 0; kk < 50; kk++) { fifty.push(grp(kk, [kk % 2 === 0 ? "EARNINGS" : "FOMC"], "2026-03-04")); }
var fiftyStyles = F.markerStyles(fifty, D0);
var themeA = { "--mk-earn": "76,141,255", "--mk-fed": "232, 164, 60" };
var reads = 0;
window.getComputedStyle = function () { reads += 1; return { getPropertyValue: function (n) { return themeA[n] || ""; } }; };
var plug = F.markerPlugin(fifty, [], fiftyStyles);
var big = { top: 50, bottom: 150, left: 0, right: 600 };
var XS50 = { x: { getPixelForValue: function (i) { return i * 12; } }, y: { getPixelForValue: function (v) { return 200 - v; } } };
var first = recordingCtx(true);
plug.afterDatasetsDraw({ ctx: first.ctx, chartArea: big, scales: XS50 });
eq(reads <= 6, true); eq(reads >= 2, true);
eq(first.strokes[0], "rgba(76, 141, 255, 0.35)|1"); eq(first.strokes[1], "rgba(232, 164, 60, 0.35)|1");
eq(first.fills.length > 0, true);
themeA["--mk-earn"] = "1,2,3"; themeA["--mk-fed"] = "4,5,6";
reads = 0;
var second = recordingCtx(true);
plug.afterDatasetsDraw({ ctx: second.ctx, chartArea: big, scales: XS50 });
eq(reads <= 6, true); eq(reads >= 2, true);
eq(second.strokes[0], "rgba(1, 2, 3, 0.35)|1"); eq(second.strokes[1], "rgba(4, 5, 6, 0.35)|1");
eq(second.fills[0], "rgba(1, 2, 3, 0.18)");
eq(second.calls.filter(function (c) { return c.indexOf("text Earnings") === 0; })[0].slice(-16), "rgba(1, 2, 3, 1)");
delete window.getComputedStyle;
window.Chart = undefined;
console.log("OK palette");
console.log("DONE");
"""

OK_NAMES = ["ranges", "rebase", "axis", "compare", "events", "text", "cone", "view", "plugin", "draw",
            "look", "colours", "drawlook", "palette"]


def full_harness():
    return HARNESS.replace("__FAKE_DOM__", FAKE_DOM_JS).replace("__FAKE_CHART__", FAKE_CHART_JS)


@needs_node
def test_harness(tmp_path):
    common = write_common(tmp_path)
    (tmp_path / "harness.js").write_text(full_harness(), encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(FOCUS), str(common)],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    lines = r.stdout.split("\n")
    for name in OK_NAMES:
        assert f"OK {name}" in lines, name
    assert "DONE" in lines


def test_harness_text_has_no_banned_pairs():
    for token in BANNED[:3]:
        assert token not in HARNESS, token
        assert token not in full_harness(), token
