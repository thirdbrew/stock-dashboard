"""Tests for site/static/layout.js: the pure view functions (header text, key figures, tab, theme).

Offline; made-up data only. A static test reads the file as text; the node tests run when `node`
is on PATH.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from build import _WORDS as ADVICE_WORDS

REPO = Path(__file__).resolve().parent.parent
LAYOUT = REPO / "site" / "static" / "layout.js"
NODE = shutil.which("node")

needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

# pairs and calls the published JavaScript must not contain (pairs built piecewise so that this
# file never holds them as one piece of text)
BANNED = ["=" + ">", "-" + ">", "<" + "-", "http", "innerHTML", "outerHTML", "insertAdjacentHTML",
          "document", "document.write", "eval(", "window.localStorage", "localStorage"]


def test_static_text_rules():
    raw = LAYOUT.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("ascii")  # raises when a byte is not ASCII
    for token in BANNED:
        assert token not in text, token
    assert not re.search(r"""["'`]/""", text), "a string starts with a slash"
    assert not ADVICE_WORDS.search(text)
    assert "window.Layout" in text


@needs_node
def test_syntax():
    r = subprocess.run([NODE, "--check", str(LAYOUT)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
globalThis.window = {};
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"), { filename: "layout.js" });

function eq(a, b) {
  const x = JSON.stringify(a), y = JSON.stringify(b);
  if (x !== y) { throw new Error("eq failed: " + x + " vs " + y); }
}

var L = window.Layout;
eq(L.THEMES, ["dark", "light"]);
eq(L.KEY_LABELS, ["1 month", "3 months", "12 months", "Volatility 1y", "Beta vs SPY", "Worst fall 1y", "Yield"]);
eq(L.PUBLIC_NOTE, "Growth of 100 shown; price levels appear only in local mode.");
// signed and signClass: the sign and the colour follow the ROUNDED value
eq(L.signed(0.0123), "+1.2%"); eq(L.signed(-0.008), "-0.8%"); eq(L.signed(0), "0.0%"); eq(L.signed(-0.0004), "0.0%");
eq(L.signed(0.01234, 2), "+1.23%"); eq(L.signed(null), "n/a"); eq(L.signed(NaN), "n/a"); eq(L.signed("0.1"), "n/a");
eq(L.signClass(0.0123), "pos"); eq(L.signClass(-0.008), "neg"); eq(L.signClass(-0.0004), ""); eq(L.signClass(null), "");
eq(L.signClass(0.0004), ""); eq(L.signed(0.0004), "0.0%");
console.log("OK signed");
// tab and theme
eq(L.activeTab("risk", ["compare", "risk"]), "risk"); eq(L.activeTab("gone", ["compare", "risk"]), "compare");
eq(L.activeTab(null, ["compare"]), "compare"); eq(L.activeTab("risk", []), null); eq(L.activeTab(5, ["a"]), "a");
eq(L.themeFor("light", true), "light"); eq(L.themeFor("dark", false), "dark"); eq(L.themeFor(null, false), "light");
eq(L.themeFor(null, true), "dark"); eq(L.themeFor("blue", undefined), "dark");
console.log("OK tab");
// header
var item = { ticker: "AAA", name: "AAA", kind: "stock", ok: true, as_of: "2026-12-04", returns: [0.01, -0.0234], price: 123.456 };
var entry = { ticker: "AAA", name: "Alpha Co", kind: "stock" };
var pub = { symbol: "AAA", name: "Alpha Co", kind: "Stock", change: "-2.34%", changeClass: "neg",
            asOf: "as of 2026-12-04", price: null, note: L.PUBLIC_NOTE };
eq(L.headerView(item, entry, false), pub);
eq(L.headerView(item, entry, true), Object.assign({}, pub, { price: "Last close 123.46", note: "" }));
eq(L.headerView(item, null, false).name, "");
eq(L.headerView(item, { ticker: "AAA", name: "Alpha Co", kind: "etf" }, false).kind, "Fund");
var nodata = { ticker: "AAA", name: "AAA", ok: false, panels: {} };
var nd = L.headerView(nodata, null, true);
eq(nd.change, "n/a"); eq(nd.changeClass, ""); eq(nd.asOf, "no data"); eq(nd.price, null);
var none = L.headerView(null, null, false);
eq(none.symbol, ""); eq(none.asOf, "no data");
console.log("OK header");
// key figures
var full = { panels: { compare: { ret_1m: 0.0312, ret_3m: -0.05, ret_12m: 0.2, vol_1y: 0.1834, beta: 1.2345,
                                  max_drawdown: -0.1267, yield: 0.0123 } } };
var kf = L.keyFigures(full);
eq(kf.map(function (k) { return k.label; }), L.KEY_LABELS);
eq(kf.map(function (k) { return k.text; }), ["+3.1%", "-5.0%", "+20.0%", "18.3%", "1.23", "-12.7%", "1.23%"]);
eq(kf.map(function (k) { return k.cls; }), ["pos", "neg", "pos", "", "", "", ""]);
var part = L.keyFigures({ panels: { compare: { ret_1m: null, ret_3m: 0.1, ret_12m: 0.1, vol_1y: 0.1, beta: 1, max_drawdown: -0.1 } } });
eq(part[0].text, "n/a"); eq(part[6].text, "n/a");
[{ panels: {} }, { panels: { compare: null } }, null].forEach(function (it) {
  var k = L.keyFigures(it);
  eq(k.length, 7); eq(k.map(function (x) { return x.text; }), ["n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"]);
});
console.log("OK keys");
// a figure that rounds to zero prints no minus
function figs(c) { return L.keyFigures({ panels: { compare: c } }).map(function (k) { return k.text; }); }
eq(figs({ max_drawdown: -0.0004 })[5], "0.0%"); eq(figs({ vol_1y: 0 })[3], "0.0%"); eq(figs({ yield: -0.00004 })[6], "0.00%");
eq(figs({ max_drawdown: -0.1267 })[5], "-12.7%"); eq(figs({ vol_1y: 0.1834 })[3], "18.3%"); eq(figs({ yield: 0.0123 })[6], "1.23%");
eq(figs({ max_drawdown: -0.0005 })[5], "-0.1%"); eq(figs({ yield: null })[6], "n/a"); eq(figs({ max_drawdown: "x" })[5], "n/a");
console.log("OK zero");
// a missing or non-text as-of date never prints "undefined"; the change is still shown
var noDate = { ticker: "AAA", name: "AAA", ok: true, returns: [0.01, -0.0234] };
var hv = L.headerView(noDate, null, false);
eq(hv.asOf, "no data"); eq(hv.change, "-2.34%"); eq(hv.changeClass, "neg");
eq(L.headerView(Object.assign({}, noDate, { as_of: 5 }), null, false).asOf, "no data");
eq(L.headerView(Object.assign({}, noDate, { as_of: null }), null, false).asOf, "no data");
eq(L.headerView(Object.assign({}, noDate, { as_of: "2026-12-04" }), null, false).asOf, "as of 2026-12-04");
console.log("OK asof");
// the bell's count: each condition of an ok item's radar block, plus one for a move outside the 95% range
function radarItem(conds, outside, ok) {
  return { ticker: "AAA", ok: ok === undefined ? true : ok,
           panels: { radar: { move: outside === null ? null : { ret: 0.02, z: 2.2, outside: outside }, prev: null, rise: null,
                              extreme: null, earnings: null, ex_dividend: null, short_top_tenth: false, conditions: conds } } };
}
eq(L.radarCount([radarItem(["a", "b", "c"], 95), radarItem([], 0)]), 4);
eq(L.radarCount([radarItem([], 95)]), 1); eq(L.radarCount([radarItem(["a"], 68)]), 1); eq(L.radarCount([radarItem([], 68)]), 0);
eq(L.radarCount([radarItem(["a", "b"], null)]), 2); eq(L.radarCount([]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: false, panels: {} }]), 0);
eq(L.radarCount([radarItem(["a", "b"], 95, false)]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true, panels: {} }]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true }]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true, panels: { radar: null } }]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true, panels: { radar: { move: null, conditions: "x" } } }]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true, panels: { radar: { move: { outside: 95 }, conditions: null } } }]), 0);
eq(L.radarCount([{ ticker: "AAA", ok: true, panels: { radar: { conditions: [] } } }]), 0);
eq(L.radarCount([null, 5, "x", radarItem(["a"], 0)]), 1);
eq(L.radarCount(null), 0); eq(L.radarCount(undefined), 0); eq(L.radarCount("x"), 0); eq(L.radarCount({}), 0);
console.log("OK radar");
// with the page's as-of date, an item from an older session counts nothing
function dated(conds, outside, asOf) {
  var it = radarItem(conds, outside); it.as_of = asOf; return it;
}
var fresh2 = dated(["a", "b"], 0, "2026-12-04"), stale3 = dated(["a", "b", "c"], 95, "2026-12-03");
eq(L.radarCount([fresh2, stale3], "2026-12-04"), 2);
eq(L.radarCount([fresh2, stale3]), 6);
eq(L.radarCount([fresh2, stale3], ""), 6); eq(L.radarCount([fresh2, stale3], null), 6);
eq(L.radarCount([fresh2, stale3], 20261204), 6); eq(L.radarCount([fresh2, stale3], undefined), 6);
eq(L.radarCount([stale3], "2026-12-04"), 0);
eq(L.radarCount([radarItem(["a"], 0)], "2026-12-04"), 1);
eq(L.radarCount([dated(["a"], 0, 5)], "2026-12-04"), 1);
eq(L.radarCount([dated(["a"], 0, "2026-12-04")], "2026-12-04"), 1);
console.log("OK radar_asof");
// tabScroll(tabLeft, tabWidth, stripWidth, stripScrollWidth, current): the strip's new scrollLeft
// already fully inside the visible part: kept, also with the tab exactly at both edges
eq(L.tabScroll(100, 80, 300, 1000, 50), 50);
eq(L.tabScroll(50, 300, 300, 1000, 50), 50);
eq(L.tabScroll(0, 100, 400, 1000, 0), 0);
// off to the right, or cut by the right edge: the tab is centred
eq(L.tabScroll(700, 100, 400, 1000, 0), 550);
eq(L.tabScroll(320, 100, 400, 1000, 0), 170);
// off to the left, or cut by the left edge
eq(L.tabScroll(350, 100, 400, 2000, 900), 200);
eq(L.tabScroll(880, 100, 400, 2000, 900), 730);
// a strip narrower than the tab: never fully inside, so the tab is centred
eq(L.tabScroll(500, 300, 200, 1000, 0), 550);
eq(L.tabScroll(0, 300, 200, 1000, 0), 50);
// the clamp at both ends
eq(L.tabScroll(900, 100, 400, 1000, 0), 600);
eq(L.tabScroll(0, 100, 400, 1000, 300), 0);
eq(L.tabScroll(10, 40, 400, 1000, 300), 0);
eq(L.tabScroll(500, 100, 400, 300, 0), 0);
// the result is a number that is never below 0 and never above scrollWidth - stripWidth
for (var tl = -50; tl <= 1100; tl += 37) {
  for (var cur = 0; cur <= 600; cur += 150) {
    var got = L.tabScroll(tl, 90, 400, 1000, cur);
    if (!(got >= 0 && got <= 600)) { throw new Error("out of range: " + tl + " " + cur + " " + got); }
  }
}
// any argument that is not a finite number gives current, and 0 when that is not a finite number either
eq(L.tabScroll(NaN, 100, 400, 1000, 70), 70); eq(L.tabScroll(100, "100", 400, 1000, 70), 70);
eq(L.tabScroll(100, 100, null, 1000, 70), 70); eq(L.tabScroll(100, 100, 400, undefined, 70), 70);
eq(L.tabScroll(100, 100, 400, Infinity, 70), 70); eq(L.tabScroll(-Infinity, 100, 400, 1000, 70), 70);
eq(L.tabScroll(100, 100, 400, 1000, undefined), 0); eq(L.tabScroll(700, 100, 400, 1000, NaN), 0);
eq(L.tabScroll(700, 100, 400, 1000, "5"), 0); eq(L.tabScroll(700, 100, 400, 1000, null), 0);
eq(L.tabScroll(NaN, 100, 400, 1000, NaN), 0); eq(L.tabScroll(), 0); eq(L.tabScroll(1, 2), 0);
console.log("OK tabscroll");
console.log("DONE");
"""

OK_NAMES = ["signed", "tab", "header", "keys", "zero", "asof", "radar", "radar_asof", "tabscroll"]


@needs_node
def test_harness(tmp_path):
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(LAYOUT)],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    lines = r.stdout.split("\n")
    for name in OK_NAMES:
        assert f"OK {name}" in lines, name
    assert "DONE" in lines


def test_harness_text_has_no_banned_pairs():
    for token in BANNED[:3]:
        assert token not in HARNESS, token
