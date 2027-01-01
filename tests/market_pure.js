// Run by tests/test_market_view.py: site/static/market_data.js on made-up and random tables.
"use strict";
const fs = require("fs"), vm = require("vm");
globalThis.window = globalThis;
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"), { filename: "market_data.js" });
var M = window.MarketData;
function eq(a, b, what) {
  const x = JSON.stringify(a), y = JSON.stringify(b);
  if (x !== y) { throw new Error((what || "eq") + ": got " + x + " wanted " + y); }
}
function ok(x, what) { if (!x) { throw new Error("not so: " + what); } }
var seed = 20261222;
function R() { seed = (seed * 1664525 + 1013904223) % 4294967296; return seed / 4294967296; }
function pick(list) { return list[Math.floor(R() * list.length)]; }

// ---- figures as shown
eq(M.shown("d1", 0.04949), 4.9); eq(M.shown("d1", 0.0396), 4); eq(M.text("d1", 0.0396), "+4.0%"); eq(M.text("d1", -0.0004), "0.0%");
ok(!Object.is(M.shown("d1", -0.0004), -0), "no negative zero");
eq([M.shown("d1", null), M.shown("d1", "0.1"), M.shown("nope", 1)], [null, null, null]);
eq(M.text("yield", 0.04), "4.00%"); eq(M.text("vol", 0.25), "25.0%"); eq(M.text("beta", 1.234), "1.23"); eq(M.text("value", 1.2345e12), "1234.5");
eq(M.text("price", 12), "12.00"); eq(M.text("weight", 3.456), "3.456%"); eq(M.text("dtc", 42.96), "43.0"); eq(M.text("z", 2.051), "+2.05"); eq(M.text("m1", NaN), "n/a");
eq([M.signClass("d1", 0.01), M.signClass("d1", -0.01), M.signClass("d1", 0.0001), M.signClass("d1", null)], ["pos", "neg", "", ""]);
eq(M.dateWords("2026-12-21"), "Monday, December 21, 2026"); eq(M.dateWords("2024-02-29"), "Thursday, February 29, 2024"); eq(M.dateWords(null), "n/a");
eq(M.shortDate("2027-01-28"), "Jan 28"); eq(M.addDays("2026-12-21", 14), "2027-01-04");
// the digits of My tickers: one rounding of the same number, by the page's own function (layout.js, argument 7)
vm.runInThisContext(fs.readFileSync(process.argv[7], "utf8"), { filename: "layout.js" });
eq(M.text("fall", -0.614499), "-61.4%", "rounded once");
eq(M.text("fall", Number((-0.614499).toFixed(4))), "-61.5%", "a number that was rounded before shows another digit");
for (var u = 0; u < 20000; u++) {
  var y = (R() - 0.5) * 2, c = { ret_1m: y, ret_3m: y, ret_12m: y, vol_1y: y, beta: y, max_drawdown: y, yield: y };
  var theirs = window.Layout.keyFigures({ panels: { compare: c } }).map(function (k) { return k.text; });
  eq(["m1", "m3", "m12", "vol", "beta", "fall", "yield"].map(function (k) { return M.text(k, y).replace(/^-(0\.0+)$/, "$1"); }), theirs.map(function (w) { return w.replace(/^-(0\.0+)$/, "$1"); }), "the same digits for " + y);
  var assets = Math.round(1e12 * R()); eq(M.text("value", assets), (assets / 1e9).toFixed(1));
}
console.log("OK figures");

// ---- the colour steps, at every border, both ways, by the number as shown
Object.keys(M.STEPS).forEach(function (p) {
  M.STEPS[p].forEach(function (b, i) {
    [1, -1].forEach(function (sign) {
      eq(M.step(p, sign * b / 100), sign * (i + 1), p + " at " + b);
      eq(M.step(p, sign * (b - 0.1) / 100), sign * i || 0, p + " just under " + b);
      eq(M.step(p, sign * (b - 0.04) / 100), sign * (i + 1), p + " shown as " + b);
      eq(M.step(p, sign * (b - 0.06) / 100), sign * i || 0, p + " shown under " + b);
    });
  });
  eq(M.step(p, 9), 3); eq(M.step(p, -0.99), -3); eq(M.step(p, 0), 0); eq(M.step(p, null), null);
  var l = M.legend(p);
  eq(l.map(function (s) { return s.step; }), [-3, -2, -1, 0, 1, 2, 3]);
  eq(M.legend(p, true).slice(7), [{ step: null, words: "no figure for this period", mark: "no figure" }], "an entry of its own"); eq(l[3].mark, "0");
  eq(l[0].mark, "-" + M.STEPS[p][2]); eq(l[4].words, "+" + M.STEPS[p][0] + "% to under +" + M.STEPS[p][1] + "%");
});
eq(M.STEPS, { d1: [0.5, 1.5, 2.5], d5: [1, 3, 5], m1: [2, 6, 10], m3: [4, 12, 20], m12: [8, 24, 40] });
console.log("OK steps");

// ---- the treemap: areas in proportion, nothing outside the box, no overlap, the whole box used
function checkMap(values, x, y, w, h, what) {
  var rects = M.squarify(values, x, y, w, h), total = 0, area = 0, eps = 1e-6 * (w + h);
  values.forEach(function (v) { if (v > 0) { total += v; } });
  eq(rects.length, values.length, what);
  rects.forEach(function (r, i) {
    if (!(values[i] > 0)) { eq(r, null, what + ": nothing for " + values[i]); return; }
    ok(r.x >= x - eps && r.y >= y - eps && r.x + r.w <= x + w + eps && r.y + r.h <= y + h + eps, what + ": inside " + JSON.stringify(r));
    ok(Math.abs(r.w * r.h - values[i] / total * w * h) <= 1e-6 * w * h, what + ": area of " + i);
    area += r.w * r.h;
    for (var k = 0; k < i; k++) {
      var q = rects[k];
      if (!q) { continue; }
      var wide = Math.min(r.x + r.w, q.x + q.w) - Math.max(r.x, q.x), high = Math.min(r.y + r.h, q.y + q.h) - Math.max(r.y, q.y);
      ok(wide <= eps || high <= eps, what + ": " + i + " over " + k);
    }
  });
  if (total > 0) { ok(Math.abs(area - w * h) <= 1e-6 * w * h, what + ": the box is filled"); }
  return rects;
}
eq(M.squarify([], 0, 0, 10, 10), []); eq(M.squarify([5], 3, 4, 10, 20), [{ x: 3, y: 4, w: 10, h: 20 }], "one name");
eq(M.squarify([1, 2], 0, 0, 0, 10), [null, null]); eq(M.squarify([0, -1, NaN, null, "x"], 0, 0, 5, 5), [null, null, null, null, null]);
checkMap([1, 1, 1, 1], 0, 0, 100, 100, "equal").forEach(function (r) { ok(Math.abs(r.w - 50) < 1e-9 && Math.abs(r.h - 50) < 1e-9, "four equal squares"); });
checkMap([6, 6, 4, 3, 2, 2, 1], 0, 0, 6, 4, "the paper's example");
eq(M.squarify([6, 6, 4, 3, 2, 2, 1], 0, 0, 6, 4).slice(0, 2).map(function (r) { return [Math.round(r.w), Math.round(r.h)]; }), [[3, 2], [3, 2]], "the paper's first row");
checkMap([3, 0, 1, -2, 5], 0, 0, 30, 20, "with holes"); checkMap([1e-6, 1e6], 0, 0, 300, 200, "far apart");
var t, i;
for (t = 0; t < 300; t++) {
  var n = 1 + Math.floor(R() * 90), vals = [];
  for (i = 0; i < n; i++) { vals.push(R() < 0.1 ? 1 : Math.pow(10, 5 * R() - 2)); }
  checkMap(vals, 50 * R(), 50 * R(), 20 + 1200 * R(), 20 + 900 * R(), "random " + t);
}
// far from slices: with ordinary sizes a tile's sides stay within a small ratio
var worst = 0;
M.squarify([9, 8, 7, 6, 5, 5, 4, 4, 3, 3, 2, 2, 2, 1, 1, 1], 0, 0, 800, 500).forEach(function (r) { worst = Math.max(worst, r.w / r.h, r.h / r.w); });
ok(worst < 3, "sides within a ratio of 3, got " + worst);
console.log("OK treemap");

// ---- what is written on a tile
eq(M.tileText(200, 150, "AAA", "+1.3%"), { size: 22, ticker: true, move: true }); eq(M.tileText(34, 14, "AAA", "+1.3%").move, false);
eq(M.tileText(34, 14, "AAA", "+1.3%").ticker, true); eq(M.tileText(8, 8, "AAA", "+1.3%"), { size: 0, ticker: false, move: false });
for (t = 0; t < 400; t++) {
  var tw = 5 + 200 * R(), th = 5 + 120 * R(), f = M.tileText(tw, th, pick(["A", "BRK-B", "GOOGL"]), pick(["0.0%", "-12.3%", "+165.4%"]));
  ok(f.size <= 22 && (f.ticker || !f.move) && (!f.ticker || (f.size >= 9 && f.size * (f.move ? 2 : 1) < th)), "text fits " + JSON.stringify([tw, th, f]));
}

// the longest usual moves stay inside, at every size of a tile, by an estimate on the wide side
["+900.0%", "-100.0%", "+1234.5%"].forEach(function (move) {
  for (var side = 6; side < 160; side += 1) {
    var fit = M.tileText(side, side, "GOOGL", move);
    if (fit.move) { ok(move.length * 0.5 * fit.size * 0.86 <= side - 4, move + " inside " + side); }
  }
});

// ---- the groups of the map
function stock(ticker, group, weight, more) {
  return Object.assign({ ticker: ticker, name: ticker + " Co", kind: "stock", group: group, weight: weight, price: null, value: null }, more || {});
}
var g = M.mapGroups([stock("A", "Energy", 2), stock("B", "Energy", null), stock("C", "Energy", 5), stock("D", "Materials", null), stock("E", null, 1),
                     { ticker: "F", kind: "etf", group: "World funds", weight: null }]);
eq(g.missing, 2, "two without a size"); eq(g.groups.map(function (x) { return x.name; }), ["Energy", "Materials", "Sector not known"]);
eq(g.groups[0].items.map(function (x) { return [x.ticker, x.size]; }), [["C", 5], ["A", 2], ["B", 2]], "the smallest size of its sector");
eq(g.groups[1].items.map(function (x) { return x.size; }), [1], "the smallest of the list when the sector has none");
eq(M.mapGroups([]), { groups: [], missing: 0 }); eq(M.wideMap([], 100, 100), []); eq(M.stackedMap([], 100, 300, 96), []);
eq(M.mapGroups([stock("A", "Energy", null)]).groups[0].size, 1, "no size anywhere");
var many = [];
for (i = 0; i < 503; i++) { many.push(stock("T" + i, M.SECTORS[Math.floor(R() * R() * 11)][0], R() < 0.1 ? null : Math.pow(10, 3 * R() - 2))); }
var made = M.mapGroups(many), wideBoxes = M.wideMap(made.groups, 1100, 640), tall = M.stackedMap(made.groups, 340, 340, 96);
[wideBoxes, tall].forEach(function (boxes) {
  var count = 0;
  boxes.forEach(function (b) {
    b.tiles.forEach(function (q) {
      count += 1;
      ok(q.rect.y >= b.head - 1e-6 && q.rect.x + q.rect.w <= b.w + 1e-6 && q.rect.y + q.rect.h <= b.h + 1e-6, "tile in its box");
    });
  });
  eq(count, 503, "every stock has a tile");
});
wideBoxes.forEach(function (b) { ok(b.x >= -1e-6 && b.y >= -1e-6 && b.x + b.w <= 1100.001 && b.y + b.h <= 640.001, "box in the map"); });
eq(tall[0].h, 340); ok(tall.every(function (b) { return b.h >= 96 && b.w === 340; }), "none under 96 px");
console.log("OK map");

// ---- reading the file
var file = { as_of: "2026-12-04", left_out: ["ZZZ", 5], fields: ["ticker", "kind", "d1"], rows: [["AAA", "stock", 0.01], ["BBB", "stock"], ["AAA", "stock", 0.5], [5], "x"],
             local: { price: [10, 20], value: [1e9, null] } };
eq(M.read(file, [{ ticker: "AAA", name: "Alpha" }, null], false),
   { asOf: "2026-12-04", leftOut: ["ZZZ"], rows: [{ ticker: "AAA", kind: "stock", d1: 0.01, name: "Alpha", price: null, value: null },
                                                  { ticker: "BBB", kind: "stock", d1: null, name: "", price: null, value: null }] });
eq(M.read(file, [], true).rows.map(function (r) { return [r.price, r.value]; }), [[10, 1e9], [20, null]]);
[null, [], "x", {}, { fields: [], rows: null }, { rows: [] }].forEach(function (bad) { eq(M.read(bad, [], false), null); });
eq(M.read({ fields: ["ticker"], rows: [] }, null, false).rows, []);
console.log("OK read");

// ---- the Market view's figures
var day = [stock("A", "Energy", 1, { d1: 0.02, vs200: 0.1, high: true, low: false }), stock("B", "Energy", 1, { d1: -0.03, vs200: -0.1, high: false, low: true }),
           stock("C", "Energy", 1, { d1: 0.0003, vs200: null, high: null, low: null }), stock("D", "Utilities", 1, { d1: null, vs200: 0.0001, high: false, low: false }),
           { ticker: "XLE", kind: "etf", group: "Sector funds", d1: 0.01, vs200: 1, high: true }, { ticker: "XLU", kind: "etf", d1: 0.03 }];
eq(M.breadth(day, "d1"), { up: 1, down: 1, flat: 1, missing: 1, above: 1, averaged: 3, high: 1, low: 1 });
var sectors = M.sectorRows(day, "d1");
eq(sectors.length, 11); eq(sectors.slice(0, 2).map(function (s) { return [s.ticker, s.up, s.of]; }), [["XLU", 0, 0], ["XLE", 1, 3]]);
eq(sectors[2].move, null, "a missing fund comes last");
eq(M.biggest(day, "d1", 10), { up: [day[0]], down: [day[1]] }, "0.0% is neither a rise nor a fall");
var tie = M.biggest([stock("B", "x", 1, { d1: 0.1 }), stock("A", "x", 1, { d1: 0.1 }), stock("C", "x", 1, { d1: 0.2 })], "d1", 2).up;
eq(tie.map(function (r) { return r.ticker; }), ["C", "A"], "ties by ticker");
console.log("OK market");

// ---- the filter against a second formula, on random tables: a name passes when every number PRINTED for
// it lies in the bounds; the second formula reads the printed text and keeps its own books
var ASOF = "2026-12-04", table = [];
function randomRow(k) {
  function num(size, digits) { var x = R(); return x < 0.12 ? null : Number(((R() - 0.4) * size).toFixed(digits)); }
  var etf = R() < 0.2;
  return { ticker: "T" + (1000 + k), name: "N" + k, kind: etf ? "etf" : "stock",
           group: R() < 0.05 ? null : (etf ? pick(M.FUND_GROUPS) : pick(M.SECTORS)[0]),
           weight: etf ? null : num(3, 3), d1: num(0.08, 4), d5: num(0.1, 4), m1: num(0.3, 4), m3: num(0.4, 4), m12: num(0.9, 4), z: num(5, 3),
           outside: pick([0, 0, 68, 95, null]), vol: num(0.8, 4), beta: num(3, 3), fall: num(0.5, 4), yield: num(0.09, 5), vs200: num(0.4, 4),
           trend: pick(["rising", "mixed", "falling", null, "n/a"]), fv: num(2, 4), fv_conf: "high", fv_range: pick(["below", "inside", "above", null]), high: pick([true, false, false, null]),
           low: pick([true, false, null]), earnings: pick([null, "2026-12-04", "2026-12-05", "2026-12-18", "2026-12-19", "2027-02-01"]),
           dtc: num(140, 2), price: num(400, 3), value: num(9e11, 0) };
}
function randomFilters() {
  var f = M.emptyFilters();
  if (R() < 0.3) { f.kind = pick(["stock", "etf"]); }
  if (R() < 0.3) { f.groups = [pick(M.SECTORS)[0], pick(M.FUND_GROUPS), pick(M.SECTORS)[0]]; }
  M.filterKeys(true).forEach(function (key) {
    if (R() > 0.13) { return; }
    // a bound taken from a printed number of the table, so that borders are met often
    var at = Number(M.text(key, pick(table)[key]).replace(/[+%]/g, ""));
    if (!isFinite(at)) { return; }
    f.ranges[key] = pick([[at, null], [null, at], [at - 1, at], [at, at], [at, at - 1]]);
  });
  ["high", "low", "outside", "soon"].forEach(function (c) { f[c] = R() < 0.12; });
  if (R() < 0.2) { f.model = pick([["below"], ["inside", "above"], ["below", "above"]]); }
  if (R() < 0.2) { f.trend = pick([["rising"], ["mixed", "falling"], ["rising", "mixed", "falling"]]); }
  return M.cleanFilters(f, true);
}
function second(row, f) {
  var fails = false, lacks = [];
  function hold(key, missing, good) { if (missing) { lacks.push(key); } else if (!good) { fails = true; } }
  if (f.kind !== "all") { hold("kind", false, f.kind === row.kind); }
  if (f.groups.length) { hold("group", row.group === null, f.groups.includes(row.group)); }
  for (var key in f.ranges) {
    var printed = M.text(key, row[key]), n = Number(printed.replace("%", "").replace("+", "")), b = f.ranges[key];
    hold(key, printed === "n/a", !(b[0] !== null && n < b[0]) && !(b[1] !== null && n > b[1]));
  }
  if (f.high) { hold("high", row.high === null, row.high); }
  if (f.low) { hold("low", row.low === null, row.low); }
  if (f.outside) { hold("outside", row.outside === null, row.outside === 95); }
  if (f.soon) { hold("soon", row.earnings === null, ["2026-12-05", "2026-12-18"].includes(row.earnings)); }
  if (f.trend.length) { hold("trend", !["rising", "mixed", "falling"].includes(row.trend), f.trend.includes(row.trend)); }
  if (f.model.length) { hold("fv_range", row.fv_range === null, f.model.includes(row.fv_range)); }
  return { fails: fails, lacks: lacks };
}
var some = 0, partial = 0;
for (t = 0; t < 500; t++) {
  table = [];
  for (i = 0; i < 60; i++) { table.push(randomRow(i)); }
  var filters = randomFilters(), got = M.screen(table, filters, ASOF), want = [], without = 0, by = {};
  table.forEach(function (row) {
    var s = second(row, filters);
    if (s.fails) { return; }
    if (!s.lacks.length) { want.push(row.ticker); return; }
    without += 1;
    s.lacks.forEach(function (k) { by[k] = by[k] || [0, 0]; by[k][0] += 1; by[k][1] += row.kind === "etf" ? 1 : 0; });
  });
  eq(got.rows.map(function (r) { return r.ticker; }), want, "screen " + JSON.stringify(filters));
  eq(got.without, without, "left out without a figure");
  var books = {};
  got.missing.forEach(function (m) { books[m.key] = [m.n, m.funds]; });
  function sorted(o) { return Object.keys(o).sort().map(function (k) { return [k, o[k]]; }); }
  eq(sorted(books), sorted(by), "for which filter");
  if (want.length && want.length < 60) { some += 1; }
  if (without) { partial += 1; }
}
ok(some > 150 && partial > 100, "the random cases say something: " + some + ", " + partial);
// what is compared is what is shown, borders included
function passes(key, raw, lo, hi) {
  var row = stock("A", "Energy", 1), ranges = {};
  row[key] = raw; ranges[key] = [lo, hi];
  return M.screen([row], M.cleanFilters({ ranges: ranges }, true), ASOF).rows.length === 1;
}
ok(passes("m1", 0.0396, 4, null), "3.96% is shown as 4.0% and passes at least 4"); ok(!passes("m1", 0.0394, 4, null), "3.94% does not");
ok(passes("m12", -0.1996, null, -20), "-19.96% is shown as -20.0%"); ok(passes("vol", 0.1994, null, 19.9) && !passes("vol", 0.1996, null, 19.9), "under 20%");
ok(passes("value", 9.9996e9, 10, null) && passes("beta", 1.004, null, 1), "and in the other units");
// entries that make no sense: the filter is not used, and the reason is said
eq([["", false], ["", true], ["-", false], ["e", false], ["1e400", false], [" 4 ", false], ["-2.5", false], ["1e2", false]].map(function (c) { var b = M.readBound(c[0], c[1]); return [b.value, b.bad]; }),
   [[null, false], [null, true], [null, true], [null, true], [null, true], [4, false], [-2.5, false], [100, false]]);
var odd = M.cleanFilters({ ranges: { m1: [5, 1], vol: [1, 5], beta: [2, 2], yield: [null, 3] }, high: true }, false);
eq(M.senseless(odd, {}), [{ key: "m1", sides: [true, true], words: "1 month is not used: its lowest value is above its highest." }]);
eq(M.senseless(odd, { m1: [false, false], yield: [true, false], d1: [true, true], d5: [false, true] }).map(function (s) { return [s.key, s.sides, s.words]; }),
   [["d1", [true, true], "1 session is not used: neither value is a number."], ["d5", [false, true], "5 sessions is not used: its highest value is not a number."],
    ["m1", [true, true], "1 month is not used: its lowest value is above its highest."], ["yield", [true, false], "Yield is not used: its lowest value is not a number."]]);
eq(M.usable(odd, { yield: [true, false] }), M.cleanFilters({ ranges: { vol: [1, 5], beta: [2, 2] }, high: true }, false)); eq(odd.ranges.m1, [5, 1], "the entry itself stays");
console.log("OK screen");

// ---- sorting: a name without the figure last both ways, ties by ticker, the input untouched
var list = [stock("B", "x", 1, { m1: 0.1 }), stock("D", "x", 1, { m1: null }), stock("A", "x", 1, { m1: 0.1 }), stock("C", "x", 1, { m1: 0.3 }), stock("E", "x", 1, {})];
function order(sort) { return M.sortRows(list, sort).map(function (r) { return r.ticker; }).join(""); }
eq(order({ key: "m1", down: true }), "CABDE"); eq(order({ key: "m1", down: false }), "ABCDE");
eq(order({ key: "ticker", down: false }), "ABCDE"); eq(order({ key: "ticker", down: true }), "EDCBA");
eq(list.map(function (r) { return r.ticker; }).join(""), "BDACE");
var dated = [stock("A", "x", 1, { earnings: null }), stock("B", "x", 1, { earnings: "2027-01-02" }), stock("C", "x", 1, { earnings: "2026-12-30" })];
function dates(down) { return M.sortRows(dated, { key: "earnings", down: down }).map(function (r) { return r.ticker; }).join(""); }
eq(dates(false), "CBA"); eq(dates(true), "BCA");
for (t = 0; t < 100; t++) {
  table = []; for (i = 0; i < 40; i++) { table.push(randomRow(i)); }
  var by1 = pick(["d1", "vol", "weight", "value", "dtc"]), down = R() < 0.5, out = M.sortRows(table, { key: by1, down: down });
  for (i = 1; i < out.length; i++) {
    var a = out[i - 1][by1], b = out[i][by1];
    ok(a === null ? b === null : (b === null || (down ? a >= b : a <= b)), "sorted by " + by1);
    if (a === b) { ok(out[i - 1].ticker < out[i].ticker, "ties by ticker"); }
  }
}
console.log("OK sort");

// ---- the columns: the usual ones and every field with a filter or the sort
var none = M.emptyFilters(), byWeight = { key: "weight", down: true };
eq(M.columns(none, byWeight), ["d1", "m1", "m12", "vol", "yield", "weight"]); eq(M.columns(none, { key: "ticker", down: false }), ["d1", "m1", "m12", "vol", "yield"]);
eq(M.columns(M.cleanFilters({ kind: "stock", groups: ["Energy"], ranges: { fv: [null, 0], beta: [1, null] }, high: true, outside: true, soon: true, trend: ["rising"] }, false), byWeight),
   ["group", "d1", "m1", "m12", "vol", "beta", "yield", "fv", "fv_conf", "weight", "z", "trend", "earnings"]);
eq(M.cellText("group", { group: "Information Technology" }), "Technology"); eq(M.cellText("trend", { trend: null }), "n/a"); eq(M.cellText("d1", { d1: 0.1 }), "+10.0%");

// ---- presets, each replacing all filters
eq(M.PRESETS.map(function (p) { return p[0]; }), ["At a 252-session high", "At a 252-session low", "Down 20% or more in 12 months", "Yield 4% or more",
                                                  "Volatility under 20%", "Earnings in the next 14 days", "Below the model's range"]);
var cases = [stock("A", "x", 1, { high: true, low: false, m12: -0.2, yield: 0.04, vol: 0.1999, earnings: "2026-12-18", fv: -0.5, fv_range: "below" }),
             stock("B", "x", 1, { high: false, low: true, m12: -0.1994, yield: 0.03994, vol: 0.1994, earnings: "2026-12-19", fv: -0.1, fv_range: "inside" })];
eq(M.PRESETS.map(function (p, k) { return M.screen(cases, M.presetFilters(k), ASOF).rows.map(function (r) { return r.ticker; }).join(""); }), ["A", "B", "A", "A", "B", "A", "A"]);
M.PRESETS.forEach(function (p, k) {
  eq(M.filtersOn(M.presetFilters(k)).length, 1);
  ok(M.sameFilters(M.presetFilters(k), M.presetFilters(k)) && !M.sameFilters(M.presetFilters(k), none), "told apart");
});
eq(M.filterWords(none), []);
eq(M.filterWords(M.cleanFilters({ kind: "etf", groups: ["Information Technology", "Bond funds"], ranges: { yield: [4, null], beta: [null, 1.5], m1: [-2, 3] }, high: true, trend: ["falling", "rising"], model: ["inside", "below"] }, false)),
   ["Funds", "Technology or Bond funds", "1 month -2% to 3%", "Beta vs SPY 1.5 or less", "Yield 4% or more", "At a 252-session high", "Trend rising or falling", "Below or inside the model's range"]);
eq(M.columns(M.cleanFilters({ model: ["below"] }, false), byWeight), ["d1", "m1", "m12", "vol", "yield", "fv_range", "weight"]);
console.log("OK presets");

// ---- saved choices: damaged or unknown parts take their defaults, the good parts stay
var clean = { period: "d1", filters: none, sort: byWeight };
[null, undefined, 5, "x", [], {}, { period: "y9", filters: 5, sort: "x" }, { period: 5, filters: [], sort: { key: "nope", down: true } }, { sort: { key: "m1", down: "yes" } },
 { filters: { kind: "bond", groups: "Energy", ranges: { m1: "4", vol: [null, null], nope: [1, 2], price: [1, 2], beta: ["1", NaN] }, high: 1, trend: ["up"], model: ["cheapest", 5] } },
 { period: "constructor" }].forEach(function (raw) { eq(M.cleanChoices(raw, false), clean, "damaged " + JSON.stringify(raw)); });
eq(M.cleanChoices({ period: "m12", filters: { kind: "etf", groups: ["Bond funds", "Nowhere"], ranges: { m1: [4, "x"] }, soon: true, trend: ["falling", "rising"] },
                    sort: { key: "name", down: false } }, false),
   { period: "m12", filters: { kind: "etf", groups: ["Bond funds"], ranges: { m1: [4, null] }, high: false, low: false, outside: false, soon: true, trend: ["rising", "falling"], model: [] },
     sort: { key: "name", down: false } });
var dollars = { sort: { key: "value", down: false }, filters: { ranges: { price: [1, null] } } };
eq(M.cleanChoices(dollars, false), clean, "a local choice on the public page");
eq(M.cleanChoices(dollars, true).sort, { key: "value", down: false }); eq(M.cleanChoices(null, true).sort, { key: "value", down: true });
var round = M.cleanChoices(JSON.parse(JSON.stringify(M.cleanChoices({ filters: { ranges: { m1: [-3.5, 4] } } }, true))), true);
eq(round.filters.ranges, { m1: [-3.5, 4] }, "saved and read back");
console.log("OK saved");

// ---- the names both sides write: the build's fields, the universe's sectors, groups and funds
var fields = JSON.parse(process.argv[3]), funds = JSON.parse(process.argv[6]);
M.FIGURES.forEach(function (x) { ok(x.local || fields.indexOf(x.key) >= 0, "a field of the build: " + x.key); });
["ticker", "kind", "group", "outside", "trend", "fv_conf", "fv_range", "high", "low", "earnings"].forEach(function (x) { ok(fields.indexOf(x) >= 0, x); });
eq(M.SECTORS.map(function (s) { return s[0]; }).sort(), JSON.parse(process.argv[4]), "the sectors of the universe");
eq(M.FUND_GROUPS.slice().sort(), JSON.parse(process.argv[5]), "the fund groups of the universe");
M.SECTORS.forEach(function (s) { ok(funds.indexOf(s[2]) >= 0, s[2]); });
M.FUND_TILES.forEach(function (s) { ok(funds.indexOf(s[0]) >= 0, s[0]); });
console.log("DONE");
