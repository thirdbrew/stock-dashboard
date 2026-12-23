/* Layout: pure view functions for the page header, the key figures, the panel tab, the theme, the radar count
   and the choice between the three views.
   No page access and no storage here; app.js calls these and does the drawing. */
(function () {
  "use strict";

  var THEMES = ["dark", "light"];
  var VIEWS = [["tickers", "My tickers"], ["market", "Market"], ["screener", "Screener"]];
  var KEY_LABELS = ["1 month", "3 months", "12 months", "Volatility 1y", "Beta vs SPY", "Worst fall 1y", "Yield"];
  var PUBLIC_NOTE = "Growth of 100 shown; price levels appear only in local mode.";
  var NA = "n/a";

  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function isObj(x) { return x !== null && typeof x === "object"; }

  // the rounded text of a fraction as a percent, without a sign; negative zero is dropped
  function roundedText(x, digits) {
    var t = (100 * x).toFixed(digits);
    if (parseFloat(t) === 0) { return { text: (0).toFixed(digits), sign: 0 }; }
    return { text: t, sign: x > 0 ? 1 : -1 };
  }

  function digitsOf(digits) { return isNum(digits) ? digits : 1; }

  function signed(x, digits) {
    if (!isNum(x)) { return NA; }
    var r = roundedText(x, digitsOf(digits));
    return (r.sign > 0 ? "+" : "") + r.text + "%";
  }

  function signClass(x, digits) {
    if (!isNum(x)) { return ""; }
    var r = roundedText(x, digitsOf(digits));
    return r.sign > 0 ? "pos" : (r.sign < 0 ? "neg" : "");
  }

  function firstName(symbol, a, b) {
    var c = [a, b];
    for (var i = 0; i < c.length; i++) {
      if (typeof c[i] === "string" && c[i] !== "" && c[i] !== symbol) { return c[i]; }
    }
    return "";
  }

  function headerView(item, entry, local) {
    var it = isObj(item) ? item : {};
    var en = isObj(entry) ? entry : {};
    var symbol = typeof it.ticker === "string" ? it.ticker : "";
    var kindRaw = typeof en.kind === "string" ? en.kind : it.kind;
    var has = it.ok === true && Array.isArray(it.returns) && it.returns.length > 0;
    var last = has ? it.returns[it.returns.length - 1] : null;
    return {
      symbol: symbol,
      name: firstName(symbol, en.name, it.name),
      kind: kindRaw === "etf" ? "Fund" : "Stock",
      change: has ? signed(last, 2) : NA,
      changeClass: has ? signClass(last, 2) : "",
      asOf: has && typeof it.as_of === "string" ? "as of " + it.as_of : "no data",
      price: (local === true && has && isNum(it.price)) ? "Last close " + it.price.toFixed(2) : null,
      note: local === true ? "" : PUBLIC_NOTE
    };
  }

  // an unsigned percent through the same rounding as signed: a value that rounds to zero has no minus
  function pct(x, digits) { return isNum(x) ? roundedText(x, digits).text + "%" : NA; }

  function keyFigures(item) {
    var panels = isObj(item) && isObj(item.panels) ? item.panels : {};
    var c = isObj(panels.compare) ? panels.compare : {};
    var texts = [
      signed(c.ret_1m, 1), signed(c.ret_3m, 1), signed(c.ret_12m, 1),
      pct(c.vol_1y, 1),
      isNum(c.beta) ? c.beta.toFixed(2) : NA,
      pct(c.max_drawdown, 1),
      pct(c.yield, 2)
    ];
    var classes = [
      signClass(c.ret_1m, 1), signClass(c.ret_3m, 1), signClass(c.ret_12m, 1), "", "", "", ""
    ];
    var out = [];
    for (var i = 0; i < KEY_LABELS.length; i++) {
      out.push({ label: KEY_LABELS[i], text: texts[i], cls: classes[i] });
    }
    return out;
  }

  function activeTab(saved, enabled) {
    if (!Array.isArray(enabled) || enabled.length === 0) { return null; }
    if (typeof saved === "string" && enabled.indexOf(saved) >= 0) { return saved; }
    return enabled[0];
  }

  function themeFor(saved, prefersDark) {
    if (typeof saved === "string" && THEMES.indexOf(saved) >= 0) { return saved; }
    return prefersDark === false ? "light" : "dark";
  }

  function isView(name) { return VIEWS.some(function (v) { return v[0] === name; }); }

  // The view to show: the one the address names (the text after its "#"), else the saved one, else My
  // tickers. A name that is not a view counts as none.
  function viewFor(hash, saved) {
    var named = typeof hash === "string" ? hash.replace(/^#/, "") : "";
    if (isView(named)) { return named; }
    return isView(saved) ? saved : VIEWS[0][0];
  }

  // The number the bell shows: over the items that loaded and have a radar block, each named condition
  // counts one, and a move outside the 95% range counts one more. A block that is not shaped as the build
  // writes it (conditions not a list) counts nothing, as does anything else that is not an item.
  // With the page's as-of date as a second argument, an item whose own as-of date is a text that differs from
  // it (its prices were not refreshed) counts nothing; without it every loaded item counts.
  function radarCount(items, asOf) {
    if (!Array.isArray(items)) { return 0; }
    var total = 0;
    var dated = typeof asOf === "string" && asOf !== "";
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      if (!isObj(item) || item.ok !== true || !isObj(item.panels) || !isObj(item.panels.radar)) { continue; }
      if (dated && typeof item.as_of === "string" && item.as_of !== asOf) { continue; }
      var block = item.panels.radar;
      if (!Array.isArray(block.conditions)) { continue; }
      total += block.conditions.length;
      if (isObj(block.move) && block.move.outside === 95) { total += 1; }
    }
    return total;
  }

  // The new scrollLeft of the tab strip that brings one tab into view. All numbers come in: the tab's
  // left edge and width inside the strip's content, the strip's visible width, its content width and its
  // current scrollLeft. The current value comes back when the tab is already fully inside the visible
  // part; otherwise the value that centres the tab, kept between 0 and the content width less the visible
  // width (and never below 0). Any argument that is not a finite number gives the current value when
  // that is a finite number, and 0 when it is not.
  function tabScroll(tabLeft, tabWidth, stripWidth, stripScrollWidth, current) {
    var fallback = isNum(current) ? current : 0;
    if (!isNum(tabLeft) || !isNum(tabWidth) || !isNum(stripWidth) || !isNum(stripScrollWidth) || !isNum(current)) {
      return fallback;
    }
    if (tabLeft >= current && tabLeft + tabWidth <= current + stripWidth) { return current; }
    var centred = tabLeft + tabWidth / 2 - stripWidth / 2;
    var most = Math.max(0, stripScrollWidth - stripWidth);
    return Math.min(Math.max(0, centred), most);
  }

  window.Layout = {
    THEMES: THEMES, VIEWS: VIEWS, KEY_LABELS: KEY_LABELS, PUBLIC_NOTE: PUBLIC_NOTE,
    signed: signed, signClass: signClass, headerView: headerView, keyFigures: keyFigures,
    activeTab: activeTab, themeFor: themeFor, viewFor: viewFor, radarCount: radarCount, tabScroll: tabScroll
  };
})();
