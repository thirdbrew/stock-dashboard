// Run by tests/test_market_view.py after the fake page of tests/test_build.py: app.js, market_data.js and
// market.js together, with made-up names.
const dataSource = fs.readFileSync(process.argv[5], "utf8"), marketSource = fs.readFileSync(process.argv[6], "utf8");
const FIELDS = JSON.parse(process.argv[7]);
const LINES = JSON.parse(process.argv[8]);        // the Radar tab's two lines for a page without the list

// the extra names and the page's five tickers; AAA has the largest move and is at its high
function marketFile(o) {
  var rows = [], price = [], value = [], listed = (o.extra || []).concat(TICKERS);
  listed.forEach(function (t, i) {
    var etf = t === "SPY" || t === "QQQ" || t === "ETF1", r = {};
    FIELDS.forEach(function (f) { r[f] = null; });
    Object.assign(r, { ticker: t, kind: etf ? "etf" : "stock", group: etf ? "Broad US funds" : (i % 2 ? "Energy" : "Utilities"),
      weight: etf ? null : 1 + i / 10, d1: t === "AAA" ? 0.09 : (i % 3 - 1) / 100, d5: 0.01, m1: i / 1000, m3: 0.02, m12: -0.01 * i,
      z: 1.5, outside: 0, vol: 0.1 + i / 100, beta: 1, fall: -0.1, yield: 0.01, vs200: i % 2 ? 0.1 : -0.1, trend: "rising",
      high: t === "AAA", low: false, earnings: etf ? null : "2026-12-10", dtc: 50 });
    rows.push(FIELDS.map(function (f) { return r[f]; }));
    price.push(10 + i);
    value.push(1e9 * (1 + i));
  });
  var out = { as_of: "2026-12-04", left_out: ["GONE"], fields: FIELDS, rows: rows };
  if (o.mode === "local") { out.local = { price: price, value: value }; }
  return out;
}
var MANY = [];
for (var q = 0; q < 60; q++) { MANY.push("X" + (100 + q)); }

// the fake page with the parts of the two views; o.market lists the answers to the requests for the list
var plainEnv = makeEnv;
makeEnv = function (o) {
  var env = plainEnv(o), make = env.doc.createElement, inner = env.fetch, answers = (o.market || [marketFile(o)]).slice();
  function dress(el) { el.style = {}; return el; }
  env.doc.createElement = function (t) { return dress(make(t)); };
  ["view-switch", "view-market", "view-screener", "market-detail", "market-tip"].forEach(function (id) { env.ids[id] = dress(new El("div")); });
  env.ids["market-detail"].hidden = env.ids["market-tip"].hidden = true;
  env.asked = 0;
  env.fetch = function (url) {
    if (url !== "data/market.json") { return inner(url); }
    env.asked += 1;
    var a = answers.length > 1 ? answers.shift() : answers[0];
    if (a === "down") { return Promise.reject(new TypeError("offline")); }
    if (typeof a === "number") { return Promise.resolve({ ok: false, status: a }); }
    return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(a))); } });
  };
  return env;
};
Object.defineProperty(El.prototype, "clientWidth", { get: function () { return this._width === undefined ? 1100 : this._width; },
                                                     set: function (v) { this._width = v; }, configurable: true });

async function open(name, o) {
  o = o || {};
  var on = {}, trail = [o.hash || ""], place = { hostname: "x.test" };
  function told() { (on.hashchange || []).forEach(function (fn) { fn({}); }); }
  // an address that keeps its trail; a change tells the page a moment later, as a browser does
  Object.defineProperty(place, "hash", {
    get: function () { return trail[trail.length - 1]; },
    set: function (v) { v = "#" + String(v).replace(/^#/, ""); if (v !== trail[trail.length - 1]) { trail.push(v); setImmediate(told); } } });
  Object.defineProperty(globalThis, "location", { get: function () { return place; }, set: function () {}, configurable: true });
  globalThis.addEventListener = function (t, fn) { (on[t] = on[t] || []).push(fn); };
  globalThis.window = globalThis;
  delete globalThis.Market;
  delete globalThis.MarketData;
  if (!o.noMarket) {
    vm.runInThisContext(dataSource, { filename: "market_data.js" });
    vm.runInThisContext(marketSource, { filename: "market.js" });
  }
  var env = await scenario(name, Object.assign({ hostname: "x.test", scrollTo: true }, o));
  env.trail = trail;
  env.back = async function () { trail.pop(); told(); await settle(); };
  return env;
}
function root(env) { return env.doc.documentElement.getAttribute("data-view"); }
function go(env, id) { findNode(env.ids["view-switch"], function (n) { return n.id === "view-button-" + id; }).fire("click", {}); return settle(); }
function all(node, test) { var out = []; (function walk(n) { n.children.forEach(function (c) { if (test(c)) { out.push(c); } walk(c); }); })(node); return out; }
function cls(node, name) { return all(node, function (n) { return n.className.split(" ").indexOf(name) >= 0; }); }
function btn(node, text) { return findNode(node, function (n) { return n.tagName === "button" && n.textContent === text; }); }
function press(node, text) { btn(node, text).fire("click", {}); }
function field(node, label) { return findNode(node, function (n) { return n.getAttribute("aria-label") === label; }); }
function typeIn(input, text) { input.value = text; input.fire("input", {}); }
function saved(env) { return JSON.parse(env.storage.data); }
function has(text, part) { if (text.indexOf(part) < 0) { throw new Error(JSON.stringify(part) + " not in " + JSON.stringify(text.slice(0, 700))); } }
function hasNot(text, part) { if (text.indexOf(part) >= 0) { throw new Error(JSON.stringify(part) + " in " + JSON.stringify(text.slice(0, 700))); } }
function rowsOf(env) {
  return all(env.ids["view-screener"], function (n) { return n.tagName === "tr" && n.getAttribute("data-ticker"); })
    .map(function (n) { return n.getAttribute("data-ticker"); });
}
// a click on the node of a ticker inside `box`, told to the node and to everything around it, as a browser does
function tap(box, ticker) {
  var n = findNode(box, function (x) { return x.getAttribute("data-ticker") === ticker; });
  for (var p = n; p; p = p.parentNode) { p.fire("click", { target: n }); }
}
var shownWords = [];
function note(env) { ["view-switch", "view-market", "view-screener", "market-detail"].forEach(function (id) { shownWords.push(env.ids[id].textContent); }); }
var DENIED = { getItem: function () { throw new Error("denied"); }, setItem: function () { throw new Error("denied"); } };

(async function () {
  // a first visit is My tickers, and nothing of the other views is fetched or saved
  var e = await open("first", {});
  eq(root(e), "tickers", "first view"); eq(e.asked, 0, "no list yet"); eq(FocusChart.draws.length, 1, "the chart is drawn"); eq(e.calls.compare.length, 1, "and the panel");
  eq(e.ids["view-switch"].children.map(function (b) { return b.textContent; }), ["My tickers", "Market", "Screener"], "three buttons");
  eq(pressed(e.ids["view-switch"].children), ["true", "false", "false"], "marks");
  eq([saved(e).view, saved(e).market], [undefined, undefined], "nothing new is saved"); eq(e.trail, [""], "the address is left alone");

  // Market: the list is fetched once, My tickers is not drawn again, and the address takes the view's name
  var ticks = e.fetched.length;
  await go(e, "market");
  eq(root(e), "market", "shown"); eq(e.asked, 1, "fetched"); eq(e.trail, ["", "#market"], "the address"); eq(saved(e).view, "market", "saved");
  eq(pressed(e.ids["view-switch"].children), ["false", "true", "false"], "marks");
  var text = e.ids["view-market"].textContent;
  ["Close of Friday, December 4, 2026", "GONE", "S&P 500", "Largest rises", "sigmas"].forEach(function (part) { has(text, part); });
  eq(cls(e.ids["view-market"], "mk-sector").length, 11, "eleven sectors"); eq(cls(e.ids["view-market"], "mk-fund").length, 8, "eight funds");
  eq(cls(e.ids["view-market"], "mk-box").length, 2, "the two sectors of its stocks"); note(e);
  await go(e, "screener"); await go(e, "market"); await go(e, "tickers");
  eq(e.asked, 1, "fetched once for the life of the page"); eq(e.fetched.length, ticks, "no ticker file is fetched again");
  eq([FocusChart.draws.length, e.calls.compare.length], [1, 1], "My tickers is as it was left"); eq(saved(e).view, undefined, "the first view is saved as none");
  // the browser's Back button walks the views back, at last to the view of the address without a name
  eq(e.trail, ["", "#market", "#screener", "#market", "#tickers"], "the trail");
  var walk = [];
  for (var k = 0; k < 4; k++) { await e.back(); walk.push(root(e)); }
  eq(walk, ["market", "screener", "market", "tickers"], "back"); eq(e.trail, [""], "with no new entry");
  console.log("OK switch");

  // the address wins over the saved view; unknown names count as none
  e = await open("hash", { hash: "#screener", saved: JSON.stringify({ view: "market", tickers: ["AAA"] }) });
  eq(root(e), "screener", "the address wins"); eq(e.asked, 1, "its list is fetched"); eq(chosen(e), ["AAA"], "the rest of the saved value is read");
  e = await open("saved", { saved: JSON.stringify({ view: "market" }) }); eq(root(e), "market", "the saved view");
  await go(e, "tickers"); await e.back(); eq(root(e), "market", "and Back returns to it");
  e = await open("tickers", { hash: "#tickers", saved: JSON.stringify({ view: "market" }) }); eq(root(e), "tickers", "the address can name the first view");
  for (var bad of ["moon", 5, null, ["market"], {}]) {
    e = await open("junk", { hash: "#nowhere", saved: JSON.stringify({ view: bad }) });
    eq([root(e), e.asked, saved(e).view], ["tickers", 0, undefined], "junk is dropped");
  }
  console.log("OK address");

  // opened in Market: the bell counts, and the chart and the panels wait until My tickers is on the page
  e = await open("hidden", { hash: "#market", radar: true });
  eq(FocusChart.draws.length, 0, "no chart in a hidden box"); eq(Object.keys(e.calls), [], "no panel"); eq(e.ids["radar-count"].textContent, "4", "the bell counts");
  themeBtn(e, "light").fire("click", {}); eq(FocusChart.draws.length, 0, "a new theme draws nothing hidden");
  await go(e, "tickers"); eq([FocusChart.draws.length, e.calls.compare.length], [1, 1], "drawn once, now"); eq(e.ids["head-symbol"].textContent, "SPY", "and the header");
  // the bell and the search box lead to My tickers
  await go(e, "screener"); e.ids["radar-bell"].fire("click", {}); await settle(); eq([root(e), saved(e).tab], ["tickers", "radar"], "the bell opens its tab");
  await go(e, "market"); type(e, "aaa"); await settle(); eq([root(e), chosen(e)], ["tickers", ["SPY", "QQQ", "AAA"]], "a ticker that is added");
  await go(e, "market"); type(e, "nope"); await settle(); eq(root(e), "market", "a refused one stays"); has(e.ids["message"].textContent, "NOPE is not in this site's list.");
  type(e, "AAA"); await settle(); eq([root(e), e.ids["message"].textContent], ["tickers", "AAA is already chosen."], "one that is there leads there too, and says so");
  console.log("OK lead");

  // a list that cannot be loaded: one line and Try again; a list that is not there: the Radar tab's line
  e = await open("down", { hash: "#market", market: ["down", 500, { fields: 5 }, marketFile({})] });
  for (var round = 0; round < 3; round++) {
    eq(e.ids["view-market"].textContent, "The figures of the whole list could not be loaded.Try again", "failed, round " + round);
    note(e); press(e.ids["view-market"], "Try again"); await settle();
  }
  eq(e.asked, 4, "asked again only by hand"); has(e.ids["view-market"].textContent, "Close of Friday");
  e = await open("not there", { hash: "#screener", market: [404] }); eq(e.ids["view-screener"].textContent, LINES.none, "not there"); note(e);
  await go(e, "market"); eq(e.ids["view-market"].textContent, LINES.none, "in both"); eq(e.asked, 1, "asked once");
  var empty = { as_of: "2026-12-04", left_out: [], fields: FIELDS, rows: [], local: { price: [], value: [] } };
  e = await open("empty", { hash: "#market", mode: "local", market: [empty] }); eq(e.ids["view-market"].textContent, LINES.local, "the local server");
  e = await open("no script", { hash: "#market", noMarket: true }); eq(e.ids["message"].textContent, "This view could not be drawn.", "a page without the script says so");
  await go(e, "tickers"); eq(FocusChart.draws.length, 1, "My tickers works");
  e = await open("no index", { hash: "#market", noIndex: true }); eq([root(e), e.ids["view-switch"].hidden], ["tickers", true], "no data at all"); has(e.ids["message"].textContent, "could not be loaded");
  console.log("OK failing");

  // the period governs the page and is remembered
  e = await open("period", { hash: "#market", extra: MANY, saved: JSON.stringify({ market: { period: "m1" } }) });
  var page = e.ids["view-market"], seg = cls(page, "mk-periods")[0];
  eq(pressed(seg.children), ["false", "false", "true", "false", "false"], "the saved period"); has(page.textContent, "over 1 month");
  eq(cls(page, "mk-box").length, 2, "two sectors"); eq(all(cls(page, "mk-map")[0], function (n) { return n.getAttribute("data-ticker"); }).length, 62, "a tile for every stock");
  seg.children[4].fire("click", {}); eq(saved(e).market.period, "m12", "saved"); has(page.textContent, "over 12 months"); eq(e.asked, 1, "nothing is fetched"); hasNot(page.textContent, "sigmas");
  // the two buttons open the Screener with their condition on, for the stocks they counted
  press(page, "1 at a 252-session high"); await settle();
  eq([root(e), saved(e).market.filters.high, saved(e).market.filters.kind], ["screener", true, "stock"], "leads to the Screener"); eq(rowsOf(e), ["AAA"], "and its names");
  // a tile without a figure is unlike the 0 step, and the legend names it only when there is one
  var gap = marketFile({}); gap.rows[2][FIELDS.indexOf("m1")] = null; gap.rows[3][FIELDS.indexOf("m1")] = 0;
  var g = await open("gap", { hash: "#market", market: [gap], saved: JSON.stringify({ market: { period: "m1" } }) }), gv = g.ids["view-market"];
  eq(all(cls(gv, "mk-map")[0], function (n) { return n.getAttribute("data-ticker"); }).map(function (n) { return [n.getAttribute("data-ticker"), n.className, n.getAttribute("aria-label")]; }).sort(),
     [["AAA", "hm hm-na", "AAA, n/a"], ["BBB", "hm hm-0", "BBB, 0.0%"]], "no figure and zero");
  has(cls(gv, "mk-legend")[0].textContent, "no figure"); has(gv.textContent, "1 stock has no figure for it."); note(g);
  cls(gv, "mk-periods")[0].children[1].fire("click", {}); hasNot(gv.textContent, "no figure");
  console.log("OK market");

  // the detail card
  e = await open("detail", { hash: "#market", extra: MANY, mode: "local" });
  var card = e.ids["market-detail"]; page = e.ids["view-market"]; eq(card.hidden, true, "closed at first");
  tap(cls(page, "mk-map")[0], "AAA"); eq(card.hidden, false, "open"); note(e);
  ["AAA name", "+9.0%", "Dec 10", "Last close"].forEach(function (part) { has(card.textContent, part); });
  (e.doc.listeners.keydown || []).forEach(function (fn) { fn({ key: "Escape" }); }); eq(card.hidden, true, "Escape closes it");
  tap(cls(page, "mk-funds")[0], "SPY"); has(card.textContent, "Assets, bn"); press(card, "Close"); eq(card.hidden, true, "Close closes it");
  tap(cls(page, "mk-moves")[0], "AAA"); press(card, "Open in My tickers"); await settle();
  eq([root(e), chosen(e), saved(e).focus, card.hidden], ["tickers", ["SPY", "QQQ", "AAA"], "AAA", true], "opened, chosen and in focus");
  eq(FocusChart.draws[FocusChart.draws.length - 1].item.ticker, "AAA", "and drawn");
  await go(e, "market"); tap(cls(page, "mk-funds")[0], "SPY"); press(card, "Open in My tickers"); await settle();
  eq([root(e), chosen(e), saved(e).focus, e.ids["head-symbol"].textContent], ["tickers", ["SPY", "QQQ", "AAA"], "SPY", "SPY"], "one already chosen takes the focus");
  e = await open("eight", { hash: "#market", extra: MANY, saved: JSON.stringify({ tickers: MANY.slice(0, 8) }) }); card = e.ids["market-detail"];
  tap(cls(e.ids["view-market"], "mk-moves")[0], "AAA"); press(card, "Open in My tickers"); await settle();
  eq([root(e), chosen(e)], ["market", MANY.slice(0, 8)], "nothing is removed"); has(card.textContent, "Eight tickers are already chosen."); hasNot(card.textContent, "Last close"); note(e);
  await go(e, "screener"); eq(card.hidden, true, "the card closes with its view");
  console.log("OK detail");

  // the Screener
  e = await open("screener", { hash: "#screener", extra: MANY, mode: "local" });
  var s = e.ids["view-screener"], HIGHEST = "Highest Volatility 1y, in percent", LOWEST = "Lowest Volatility 1y, in percent";
  has(s.textContent, "65 of 65 names"); has(s.textContent, "It says nothing about what its price does next."); eq([rowsOf(e).length, rowsOf(e)[0]], [50, "ETF1"], "fifty rows, the largest first");
  press(s, "Show 50 more"); eq(rowsOf(e).length, 65, "all"); eq(btn(s, "Show 50 more"), null, "no more");
  press(s, "Volatility under 20%"); has(s.textContent, "10 of 65 names"); has(s.textContent, "Filters (1)"); has(s.textContent, "With: Volatility 1y 19.9% or less."); eq(btn(s, "Volatility under 20%").getAttribute("aria-pressed"), "true", "the preset is marked"); note(e);
  var high = field(s, HIGHEST), low = field(s, LOWEST); eq([high.value, high.type, high.getAttribute("inputmode")], ["19.9", "number", null], "and stands in the field");
  typeIn(high, "12"); has(s.textContent, "3 of 65 names"); eq(saved(e).market.filters.ranges, { vol: [null, 12] }, "saved");
  press(s, "At a 252-session low"); eq([saved(e).market.filters.ranges, saved(e).market.filters.low, high.value], [{}, true, ""], "a preset replaces all filters"); has(s.textContent, "0 of 65 names");
  press(s, "Below the model's range"); has(s.textContent, "65 names are left out only because a figure is missing: Model range 65 (3 funds)."); eq(saved(e).market.filters.model, ["below"], "the tab's answer");
  press(s, "Clear all"); has(s.textContent, "65 of 65 names"); eq(btn(s, "Clear all").disabled, true, "nothing to clear");
  // an entry that makes no sense: the field is marked, a line says which filter is not used and why, and Clear all works
  function marks() { return [low.getAttribute("aria-invalid"), high.getAttribute("aria-invalid")]; }
  for (var entry of ["-", "e", "1e400"]) {
    typeIn(high, entry); has(s.textContent, "65 of 65 names"); has(s.textContent, "Volatility 1y is not used: its highest value is not a number."); eq(marks(), [null, "true"], "marked");
    eq(btn(s, "Clear all").disabled, false, "can be cleared"); press(s, "Clear all"); eq([marks(), high.value, btn(s, "Clear all").disabled], [[null, null], "", true], "cleared"); hasNot(s.textContent, "is not used");
  }
  high.validity = { badInput: true }; typeIn(high, ""); has(s.textContent, "Volatility 1y is not used: its highest value is not a number."); eq(marks(), [null, "true"], "a browser that gives an empty text"); note(e);
  high.validity = { badInput: false }; typeIn(low, "30"); typeIn(high, "20"); has(s.textContent, "65 of 65 names"); has(s.textContent, "Volatility 1y is not used: its lowest value is above its highest."); eq(marks(), ["true", "true"], "both fields");
  press(s, "Stocks"); eq([low.value, high.value, marks()], ["30", "20", ["true", "true"]], "another filter leaves the fields alone"); has(s.textContent, "62 of 65 names"); has(s.textContent, "Filters (1)");
  typeIn(high, "40"); hasNot(s.textContent, "is not used"); eq(marks(), [null, null], "put right"); has(s.textContent, "11 of 65 names"); press(s, "Clear all");
  press(s, "Ticker"); eq(rowsOf(e).slice(0, 2), ["AAA", "BBB"], "sorted by a heading"); press(s, "Ticker"); eq(rowsOf(e)[0], "X159", "turned round");
  eq(saved(e).market.sort, { key: "ticker", down: true }, "saved"); has(s.textContent, "by ticker, Z to A");
  var copied = null;
  Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: function (t) { copied = t; return Promise.resolve(); } } }, configurable: true, writable: true });
  press(s, "Funds"); press(s, "Copy tickers"); await settle(); eq(copied, "SPY, QQQ, ETF1", "all names in the order of the table"); has(s.textContent, "Copied 3 tickers.");
  tap(findNode(s, function (n) { return n.tagName === "tbody"; }), "QQQ"); has(e.ids["market-detail"].textContent, "QQQ name");
  // choices that are damaged in storage never stop the view
  for (var junk of [5, "x", [], { filters: 3, sort: 4, period: 5 }, { filters: { ranges: { vol: "x" }, groups: 7, trend: {} } }]) {
    e = await open("damaged", { hash: "#screener", saved: JSON.stringify({ market: junk }) }); has(e.ids["view-screener"].textContent, "5 of 5 names");
  }
  hasNot(e.ids["view-screener"].textContent, "USD"); note(e);
  e = await open("no storage", { hash: "#screener", storage: DENIED }); press(e.ids["view-screener"], "Stocks"); has(e.ids["view-screener"].textContent, "2 of 5 names");
  // the date of the figures is on the count line; a list of another close than the page says so in both views
  var older = marketFile({}); older.as_of = "2026-12-03";
  e = await open("older", { hash: "#screener", market: [older] }); has(e.ids["view-screener"].textContent, "5 of 5 names at the close of Dec 3, by share of all company value, largest first");
  await go(e, "market");
  ["view-screener", "view-market"].forEach(function (id) { has(e.ids[id].textContent, "The figures below are of the close of Thursday, December 3, 2026; the rest of the page is of the close of Friday, December 4, 2026."); }); note(e);
  e = await open("same", { hash: "#screener" }); hasNot(e.ids["view-screener"].textContent, "the rest of the page");
  console.log("OK screener");
  console.log("WORDS " + JSON.stringify(shownWords));
  console.log("DONE");
})().catch(function (err) { console.error("FAIL " + (err && err.stack || err)); process.exit(1); });
