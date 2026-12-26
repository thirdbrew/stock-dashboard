/* Market: draws the Market and Screener views and the detail card they share. Every number, colour step
   and rectangle comes from market_data.js; the page itself (views, storage, chosen tickers) is app.js,
   which hands this script a small host object in start(). */
(function () {
  "use strict";

  var NARROW = 720;                 // under this width the sectors stand under each other
  var PAGE_ROWS = 50;
  var LIST_LOADING = "Loading the figures of the whole list.";
  var LIST_BROKEN = "The figures of the whole list could not be loaded.";
  // the two lines the Radar tab uses when the page has no list-wide file
  var LIST_NONE_LOCAL = "The list-wide parts are not available here; they come with the nightly public build.";
  var LIST_NONE = "The list-wide parts could not be loaded.";
  var SCREEN_NOTE = "A screen describes what is true of a name today. It says nothing about what its price does next.";
  var EIGHT_NOTE = "Eight tickers are already chosen. Remove one in My tickers first.";

  var host = null;
  var view = null;                  // "market", "screener" or null while My tickers is shown
  var status = "new";               // "new", "loading", "failed", "none" or "ready"
  var data = null;                  // what MarketData.read made of the file
  var choices = null;               // { period, filters, sort }
  var picked = null;                // the ticker in the detail card
  var opener = null;                // the control that opened it, to give the keyboard back
  var rowsShown = PAGE_ROWS;
  var filtersOpen = false;          // on a narrow screen only: a wide one always shows them
  var parts = {};                   // nodes that are changed after they were made
  var mapWidth = 0;

  function D() { return window.MarketData; }
  function byId(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }
  function add(parent, tag, cls, text) { return parent.appendChild(el(tag, cls, text)); }
  function button(parent, cls, text, onClick) {
    var b = add(parent, "button", cls, text);
    b.type = "button";
    if (onClick) { b.addEventListener("click", onClick); }
    return b;
  }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } return node; }
  function press(node, on) { node.setAttribute("aria-pressed", on ? "true" : "false"); }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function isLocal() { return host.local === true; }
  function keep() { host.changed(choices); }

  // the ticker of the tile or row an event happened in, looking outwards up to `box`
  function tickerAt(target, box) {
    for (var n = target; n && n !== box; n = n.parentNode) {
      var t = n.getAttribute ? n.getAttribute("data-ticker") : null;
      if (t) { return { ticker: t, node: n }; }
    }
    return null;
  }
  function openOnClick(box) {
    box.addEventListener("click", function (e) {
      var hit = tickerAt(e && e.target, box);
      if (hit) { openDetail(hit.ticker, hit.node); }
    });
  }

  // ---- the file: fetched at the first visit of either view, once; again only when the reader asks

  function load() {
    if (status === "loading" || status === "ready") { return; }
    status = "loading";
    draw();
    host.load().then(function (file) {
      var made = D().read(file, host.tickers, isLocal());
      if (made === null) { throw new Error("bad file"); }
      data = made;
      status = made.rows.length ? "ready" : "none";
    }).catch(function (err) {
      status = err && err.status === 404 ? "none" : "failed";
    }).then(draw);
  }

  // the line that stands in a view without figures; true when there is one
  function noFigures(root) {
    if (status === "ready") { return false; }
    clear(root);
    var box = add(root, "div", "card mk-card");
    add(box, "p", "muted", status === "failed" ? LIST_BROKEN
      : (status === "none" ? (isLocal() ? LIST_NONE_LOCAL : LIST_NONE) : LIST_LOADING));
    if (status === "failed") { button(box, "", "Try again", load); }
    return true;
  }

  // The list's figures can be of another close than the rest of the page: a file of the last visit, or a
  // build that is just being replaced. One line says so, with both dates.
  function sayDates(root) {
    if (!data.asOf || !host.asOf || data.asOf === host.asOf) { return; }
    add(root, "p", "banner", "The figures below are of the close of " + D().dateWords(data.asOf) +
      "; the rest of the page is of the close of " + D().dateWords(host.asOf) + ".");
  }

  function draw() {
    if (view === "market") { drawMarket(); } else if (view === "screener") { drawScreener(); }
  }

  // ---- the Market view

  function drawMarket() {
    var root = byId("view-market");
    if (!root || noFigures(root)) { return; }
    clear(root);
    add(root, "h2", "vh", "Market");
    sayDates(root);
    var seg = add(root, "div", "seg fill mk-periods");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Period");
    var marks = [];
    D().PERIODS.forEach(function (p) {
      var b = button(seg, "", p[1], function () {
        if (choices.period === p[0]) { return; }
        choices.period = p[0];
        keep();
        marks.forEach(function (m) { press(m[1], m[0] === choices.period); });
        drawPeriod();
      });
      marks.push([p[0], b]);
      press(b, p[0] === choices.period);
    });
    parts.period = add(root, "div");
    drawPeriod();
  }

  function periodWords() {
    var word = "";
    D().PERIODS.forEach(function (p) { if (p[0] === choices.period) { word = p[1]; } });
    return word;
  }

  // everything the period governs
  function drawPeriod() {
    var box = clear(parts.period);
    drawBreadth(box);
    drawFunds(box);
    drawSectors(box);
    drawMapCard(box);
    drawBiggest(box);
  }

  function drawBreadth(box) {
    var b = D().breadth(data.rows, choices.period), of = b.up + b.down + b.flat;
    var card = add(box, "section", "card mk-card");
    card.setAttribute("aria-label", "The day");
    add(card, "h3", "", "Close of " + D().dateWords(data.asOf));
    var line = add(card, "p", "mk-breadth");
    [["up", b.up, "rose"], ["flat", b.flat, "unchanged"], ["down", b.down, "fell"]].forEach(function (c) {
      var part = add(line, "span", "mk-count mk-" + c[0]);
      add(part, "b", "", c[1]);
      add(part, "span", "", " " + c[2]);
    });
    var bar = add(card, "div", "mk-split");
    bar.setAttribute("aria-hidden", "true");
    [["up", b.up], ["flat", b.flat], ["down", b.down]].forEach(function (c) {
      if (c[1] > 0) { add(bar, "span", "mk-" + c[0]).style.flexGrow = String(c[1]); }
    });
    add(card, "p", "caption", of + " stocks over " + periodWords() + ", moves to one decimal." +
      (b.missing ? " " + plural(b.missing, "stock has", "stocks have") + " no figure for it." : ""));
    var facts = add(card, "div", "mk-facts");
    if (b.averaged) {
      add(facts, "span", "", Math.round(100 * b.above / b.averaged) + "% of stocks are above their 200-day average");
    }
    [["high", b.high], ["low", b.low]].forEach(function (c) {
      button(facts, "mk-link", c[1] + " at a 252-session " + c[0], function () {
        choices.filters = D().cleanFilters({ kind: "stock", high: c[0] === "high", low: c[0] === "low" }, isLocal());
        rowsShown = PAGE_ROWS;
        keep();
        host.go("screener");
      });
    });
    if (data.leftOut.length) {
      add(card, "p", "caption", "Left out, because their latest prices are not from this session: " + data.leftOut.slice(0, 20).join(", ") +
        (data.leftOut.length > 20 ? " and " + (data.leftOut.length - 20) + " more" : "") + ".");
    }
  }

  function heading(box, words, note) {
    var h = add(box, "h3", "mk-head", words);
    if (note) { add(h, "span", "muted", note); }
    return h;
  }

  function drawFunds(box) {
    var part = add(box, "section", "mk-part");
    heading(part, "Indexes and other markets", "moves of the funds named");
    var grid = add(part, "div", "mk-funds");
    D().FUND_TILES.forEach(function (f) {
      var row = D().find(data.rows, f[0]), raw = row ? row[choices.period] : null;
      var tile = button(grid, "card mk-fund");
      add(tile, "span", "mk-label", f[1]);
      add(tile, "span", "mk-value " + D().signClass(choices.period, raw), D().text(choices.period, raw));
      add(tile, "span", "mk-tick", f[0]);
      if (row) { tile.setAttribute("data-ticker", f[0]); } else { tile.disabled = true; }
    });
    openOnClick(grid);
  }

  function drawSectors(box) {
    var part = add(box, "section", "card mk-card");
    heading(part, "Sectors", "by the move of the sector's fund");
    var rows = D().sectorRows(data.rows, choices.period), most = 0;
    rows.forEach(function (r) { if (r.move !== null) { most = Math.max(most, Math.abs(r.move)); } });
    var list = add(part, "div", "mk-sectors");
    rows.forEach(function (r) {
      var line = button(list, "mk-sector"), side = D().signClass(choices.period, r.move);
      var name = add(line, "span", "mk-name", r.name);
      add(name, "span", "mk-tick", r.ticker);
      var bar = add(line, "span", "mk-bar");
      if (r.move !== null && most > 0 && side) {
        add(bar, "span", side).style.width = (50 * Math.abs(r.move) / most).toFixed(2) + "%";
      }
      add(line, "span", "mk-num " + side, D().text(choices.period, r.move));
      add(line, "span", "mk-rose muted", "rose " + r.up + " of " + r.of);
      if (r.move !== null) { line.setAttribute("data-ticker", r.ticker); } else { line.disabled = true; }
    });
    openOnClick(list);
  }

  function stepClass(s) { return "hm hm-" + (s === null ? "na" : s === 0 ? "0" : (s < 0 ? "d" : "u") + Math.abs(s)); }

  function drawMapCard(box) {
    var part = add(box, "section", "card mk-card");
    heading(part, "Heat map", "every stock, by sector, over " + periodWords());
    var key = add(part, "div", "mk-legend");
    D().legend(choices.period, D().breadth(data.rows, choices.period).missing > 0).forEach(function (s) {
      var item = add(key, "span", stepClass(s.step), s.mark);
      item.setAttribute("title", s.words);
    });
    add(part, "p", "caption", "Move in percent; each colour starts at the number written on it.");
    parts.map = add(part, "div", "mk-map");
    parts.map.setAttribute("role", "group");
    parts.map.setAttribute("aria-label", "Heat map of the stocks");
    parts.mapNote = add(part, "p", "caption");
    wireMap(parts.map);
    drawMap();
  }

  function px(n) { return n.toFixed(2) + "px"; }

  function drawMap() {
    var map = parts.map, w = map ? map.clientWidth : 0;
    if (!map || !(w > 0)) { return; }
    mapWidth = w;
    clear(map);
    var made = D().mapGroups(data.rows), narrow = w < NARROW, first = true;
    var boxes = narrow ? D().stackedMap(made.groups, w, 340, 96)
      : D().wideMap(made.groups, w, Math.round(Math.min(720, Math.max(500, w * 0.58))));
    if (!narrow) {
      var bottom = 0;
      boxes.forEach(function (b) { bottom = Math.max(bottom, b.y + b.h); });
      map.style.height = px(bottom);
    } else {
      map.style.height = "auto";
    }
    boxes.forEach(function (b) {
      var node = add(map, "div", narrow ? "mk-box mk-stacked" : "mk-box");
      if (!narrow) { node.style.left = px(b.x); node.style.top = px(b.y); node.style.width = px(b.w); }
      node.style.height = px(b.h);
      if (b.head) { add(node, "div", "mk-boxhead", b.label); }
      b.tiles.forEach(function (t) {
        if (!t.rect) { return; }
        var raw = t.row[choices.period], move = D().text(choices.period, raw), r = t.rect;
        var tile = add(node, "button", stepClass(D().step(choices.period, raw)));
        tile.type = "button";
        // half a pixel of the page shows on each side of a tile; the smallest tiles keep one pixel of colour
        tile.style.left = px(r.x + 0.5);
        tile.style.top = px(r.y + 0.5);
        tile.style.width = px(Math.max(1, r.w - 1));
        tile.style.height = px(Math.max(1, r.h - 1));
        tile.setAttribute("data-ticker", t.ticker);
        tile.setAttribute("aria-label", t.ticker + ", " + move);
        tile.setAttribute("tabindex", first ? "0" : "-1");    // one stop for the keyboard; the arrow keys move on
        first = false;
        var fit = D().tileText(r.w - 1, r.h - 1, t.ticker, move);
        if (fit.ticker) {
          tile.style.fontSize = fit.size + "px";
          add(tile, "span", "hm-t", t.ticker);
          if (fit.move) { add(tile, "span", "hm-m", move); }
        }
      });
    });
    parts.mapNote.textContent = "The size of a tile follows the company's value, with the shares of all its classes; " +
      "where two classes are on the list, each has its own" + (narrow ? "; sizes compare within a sector, not between sectors." : ".") +
      (made.missing ? " " + plural(made.missing, "stock has", "stocks have") + " no known share count and " +
        (made.missing === 1 ? "is" : "are") + " drawn at the smallest size of the sector." : "");
  }

  // the map's own hover label, its clicks and its arrow keys
  function wireMap(map) {
    openOnClick(map);
    var tip = byId("market-tip");
    function hide() { if (tip) { tip.hidden = true; } }
    map.addEventListener("pointermove", function (e) {
      var hit = e.pointerType === "mouse" && tip ? tickerAt(e.target, map) : null;
      if (!hit) { hide(); return; }
      var row = D().find(data.rows, hit.ticker);
      if (!row) { hide(); return; }
      if (tip.getAttribute("data-of") !== hit.ticker + choices.period || tip.hidden) {
        clear(tip);
        add(tip, "b", "", row.ticker + "  " + D().text(choices.period, row[choices.period]));
        add(tip, "span", "", row.name);
        tip.setAttribute("data-of", hit.ticker + choices.period);
        tip.hidden = false;
      }
      var right = window.innerWidth - tip.offsetWidth - 8;
      tip.style.left = px(Math.max(8, Math.min(right, e.clientX + 14)));
      tip.style.top = px(e.clientY + 18 + tip.offsetHeight > window.innerHeight ? e.clientY - tip.offsetHeight - 10 : e.clientY + 18);
    });
    map.addEventListener("pointerleave", hide);
    map.addEventListener("keydown", function (e) {
      var to = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : (e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0);
      if (!to || typeof map.querySelectorAll !== "function") { return; }
      var tiles = Array.prototype.slice.call(map.querySelectorAll(".hm")), at = tiles.indexOf(e.target);
      var next = at < 0 ? null : tiles[at + to];
      if (!next) { return; }
      e.preventDefault();
      e.target.setAttribute("tabindex", "-1");
      next.setAttribute("tabindex", "0");
      next.focus();
    });
  }

  function drawBiggest(box) {
    var two = D().biggest(data.rows, choices.period, 10), wrap = add(box, "div", "mk-two");
    [["Largest rises", two.up], ["Largest falls", two.down]].forEach(function (side) {
      var part = add(wrap, "section", "card mk-card");
      heading(part, side[0], "stocks, over " + periodWords());
      var list = add(part, "div", "mk-moves");
      if (!side[1].length) { add(list, "p", "muted", "None in this period."); }
      side[1].forEach(function (r) {
        var line = button(list, "mk-move");
        line.setAttribute("data-ticker", r.ticker);
        add(line, "b", "", r.ticker);
        var name = add(line, "span", "mk-who");
        add(name, "span", "mk-long", r.name);
        add(name, "span", "muted", D().shortGroup(r.group));
        var num = add(line, "span", "mk-num");
        add(num, "span", D().signClass(choices.period, r[choices.period]), D().text(choices.period, r[choices.period]));
        if (choices.period === "d1") {
          var size = D().shown("z", r.z);
          add(num, "span", "muted mk-sigma", size === null ? "n/a" : Math.abs(size).toFixed(2) + " sigmas");
        }
      });
      openOnClick(list);
    });
    if (choices.period === "d1") {
      add(box, "p", "caption", "A sigma is the size of an ordinary one-day move of that stock, as the volatility model set it before the session.");
    }
  }

  // ---- the Screener view

  function drawScreener() {
    var root = byId("view-screener");
    if (!root || noFigures(root)) { return; }
    clear(root);
    add(root, "h2", "vh", "Screener");
    sayDates(root);
    var presets = add(root, "div", "sc-presets");
    presets.setAttribute("role", "group");
    presets.setAttribute("aria-label", "Ready-made screens");
    parts.presets = D().PRESETS.map(function (p, i) {
      return button(presets, "pill", p[0], function () { setFilters(D().presetFilters(i)); });
    });
    var side = add(root, "div", "sc-side"), bar = add(side, "div", "sc-bar");
    parts.open = button(bar, "sc-open", "Filters", function () { filtersOpen = !filtersOpen; markOpen(); });
    parts.open.setAttribute("aria-controls", "sc-filters");
    parts.clear = [button(bar, "sc-clear", "Clear all", clearAll)];
    parts.panel = add(side, "section", "card mk-card sc-filters");
    parts.panel.id = "sc-filters";
    parts.panel.setAttribute("aria-label", "Filters");
    drawFilters(parts.panel);
    parts.results = add(root, "section", "card mk-card sc-result");
    parts.results.setAttribute("aria-label", "Result");
    parts.count = add(parts.results, "p", "sc-count");
    parts.count.setAttribute("role", "status");
    parts.rest = add(parts.results, "div");
    markPills();
    syncFields();
    markOpen();
    drawResults();
  }

  function markOpen() {
    parts.open.setAttribute("aria-expanded", filtersOpen ? "true" : "false");
    parts.panel.className = "card mk-card sc-filters" + (filtersOpen ? " open" : "");
  }

  function clearAll() { setFilters(D().emptyFilters()); }

  // new filters from a preset or from Clear all: the controls follow them
  function setFilters(filters) {
    choices.filters = filters;
    syncFields();
    filtersChanged();
  }

  function filtersChanged() {
    rowsShown = PAGE_ROWS;
    keep();
    markPills();
    drawResults();
  }

  function pills(parent, label, list) {
    var row = add(parent, "div", "sc-row");
    add(row, "span", "sc-label", label);
    var box = add(row, "div", "sc-pills");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", label);
    return list.map(function (item) {
      var b = button(box, "pill", item.text, function () { item.click(); filtersChanged(); });
      return { node: b, on: item.on };
    });
  }

  // a pill that adds its value to a list of the filters, or takes it out
  function listPill(field, value, words) {
    return { text: words, on: function () { return choices.filters[field].indexOf(value) >= 0; },
             click: function () {
               var on = choices.filters[field].indexOf(value) >= 0;
               choices.filters[field] = choices.filters[field].filter(function (x) { return x !== value; }).concat(on ? [] : [value]);
             } };
  }

  function drawFilters(box) {
    var made = [];
    made = made.concat(pills(box, "Kind", [["all", "All"], ["stock", "Stocks"], ["etf", "Funds"]].map(function (k) {
      return { text: k[1], on: function () { return choices.filters.kind === k[0]; }, click: function () { choices.filters.kind = k[0]; } };
    })));
    made = made.concat(pills(box, "Sector", D().SECTORS.map(function (s) { return listPill("groups", s[0], s[1]); })));
    made = made.concat(pills(box, "Fund group", D().FUND_GROUPS.map(function (g) { return listPill("groups", g, g.replace(/ funds$/, "")); })));
    made = made.concat(pills(box, "Condition", D().CONDITIONS.map(function (c) {
      return { text: c[1], on: function () { return choices.filters[c[0]]; }, click: function () { choices.filters[c[0]] = !choices.filters[c[0]]; } };
    })));
    made = made.concat(pills(box, "Trend", D().TRENDS.map(function (t) {
      return listPill("trend", t, t.charAt(0).toUpperCase() + t.slice(1));
    })));
    made = made.concat(pills(box, "Fair value model", D().MODEL_RANGES.map(function (m) { return listPill("model", m[0], m[1]); })));
    parts.pills = made;
    var grid = add(box, "div", "sc-fields");
    parts.inputs = [];
    D().FIGURES.forEach(function (f) {
      if (!f.filter || (f.local && !isLocal())) { return; }
      var field = add(grid, "div", "sc-field");
      add(field, "span", "sc-label", f.label + (f.unit ? ",\u00a0" + f.unit : ""));
      ["Lowest", "Highest"].forEach(function (which, side) {
        var input = add(field, "input", "sc-input");
        input.type = "number";
        input.setAttribute("step", "any");
        input.setAttribute("placeholder", which.toLowerCase());
        input.setAttribute("aria-label", which + " " + f.label + (f.unit === "%" ? ", in percent" : ""));
        input.addEventListener("input", function () { setBound(f.key, side, input); });
        parts.inputs.push({ key: f.key, side: side, node: input });
      });
    });
    var foot = add(box, "div", "sc-foot");
    parts.done = button(foot, "sc-done", "Show the names", function () { filtersOpen = false; markOpen(); });
    parts.clear.push(button(foot, "sc-clear", "Clear all", clearAll));
  }

  function setBound(key, side, input) {
    var entry = D().readBound(input.value, !!(input.validity && input.validity.badInput));
    var marks = parts.bad[key] || [false, false];
    marks[side] = entry.bad;
    parts.bad[key] = marks;
    var pair = choices.filters.ranges[key] ? choices.filters.ranges[key].slice() : [null, null];
    pair[side] = entry.value;
    var ranges = {};
    Object.keys(choices.filters.ranges).forEach(function (k) { if (k !== key) { ranges[k] = choices.filters.ranges[k]; } });
    if (pair[0] !== null || pair[1] !== null) { ranges[key] = pair; }
    choices.filters.ranges = ranges;
    filtersChanged();
  }

  function markPills() { parts.pills.forEach(function (p) { press(p.node, p.on()); }); }

  // writes the filters into the number fields: only when they were set elsewhere, never while somebody types
  function syncFields() {
    parts.bad = {};
    parts.inputs.forEach(function (i) {
      var pair = choices.filters.ranges[i.key], n = pair ? pair[i.side] : null;
      i.node.value = "0";                    // an entry the browser could not read goes only with a real change
      i.node.value = n === null || n === undefined ? "" : String(n);
    });
  }

  // marks the fields of the filters that are not used, for the eye and for a screen reader
  function markFields(problems) {
    parts.inputs.forEach(function (i) {
      var hit = problems.some(function (p) { return p.key === i.key && p.sides[i.side]; });
      if (hit) { i.node.setAttribute("aria-invalid", "true"); } else { i.node.removeAttribute("aria-invalid"); }
    });
  }

  function sortWords() {
    var key = choices.sort.key, down = choices.sort.down, words;
    if (D().firstDown(key)) { words = down ? "largest first" : "smallest first"; }
    else if (key === "earnings") { words = down ? "latest first" : "soonest first"; }
    else { words = down ? "Z to A" : "A to Z"; }
    return D().columnLabel(key).replace(/, USD.*$/, "").toLowerCase().replace("spy", "SPY") + ", " + words;
  }

  function drawResults() {
    var problems = D().senseless(choices.filters, parts.bad), f = D().usable(choices.filters, parts.bad);
    var on = D().filtersOn(f).length, got = D().screen(data.rows, f, data.asOf);
    var rows = D().sortRows(got.rows, choices.sort), box = clear(parts.rest);
    markFields(problems);
    parts.presets.forEach(function (b, i) { press(b, !problems.length && D().sameFilters(f, D().presetFilters(i))); });
    parts.open.textContent = on ? "Filters (" + on + ")" : "Filters";
    parts.clear.forEach(function (b) { b.disabled = on === 0 && !problems.length; });
    parts.done.textContent = "Show " + plural(rows.length, "name", "names");
    clear(parts.count);
    add(parts.count, "b", "", rows.length + " of " + data.rows.length + " names");
    add(parts.count, "span", "muted", " at the close of " + D().shortDate(data.asOf) + ", by " + sortWords());
    if (on) { add(box, "p", "muted", "With: " + D().filterWords(f).join("; ") + "."); }
    problems.forEach(function (p) { add(box, "p", "warning", p.words); });
    if (got.missing.length) {
      add(box, "p", "", plural(got.without, "name is", "names are") + " left out only because a figure is missing: " +
        got.missing.map(function (m) {
          return m.label + " " + m.n + (m.funds && m.funds < m.n ? " (" + plural(m.funds, "fund", "funds") + ")" : (m.funds ? " (all funds)" : ""));
        }).join(", ") + ".");
    }
    add(box, "p", "caption", SCREEN_NOTE);
    if (!rows.length) { return; }
    var tools = add(box, "div", "sc-tools");
    var said = null;
    button(tools, "", "Copy tickers", function () { copyTickers(rows, said); });
    said = add(tools, "span", "muted");
    said.setAttribute("role", "status");
    drawTable(box, rows, f);
    if (rows.length > rowsShown) {
      button(box, "sc-more", "Show 50 more", function () { rowsShown += PAGE_ROWS; redrawTable(); });
      add(box, "span", "muted", rowsShown + " of " + rows.length + " shown");
    }
    if (isLocal()) { add(box, "p", "caption", "For a fund, company value is its total assets. Where two share classes of one company are listed (Alphabet, Fox, " +
      "News Corp), each shows the value of its own class."); }
  }

  // the results again with the sideways position of the table kept
  function redrawTable() {
    var left = parts.scroll ? parts.scroll.scrollLeft : 0;
    drawResults();
    if (parts.scroll) { parts.scroll.scrollLeft = left; }
  }

  function drawTable(box, rows, f) {
    var keys = ["ticker", "name"].concat(D().columns(f, choices.sort));
    parts.scroll = add(box, "div", "table-scroll sc-scroll");
    var table = add(parts.scroll, "table", "sc-table"), hr = add(add(table, "thead"), "tr"), body = add(table, "tbody");
    var heads = {};
    keys.forEach(function (key) {
      var th = add(hr, "th", key === "name" ? "sc-name" : (key === "ticker" ? "sc-first" : "")), on = choices.sort.key === key;
      if (on) { th.setAttribute("aria-sort", choices.sort.down ? "descending" : "ascending"); }
      var label = D().columnLabel(key);
      heads[key] = button(th, "sc-sort" + (label.length > 14 ? " long" : "") + (on ? " on" : ""), label, function () {
        choices.sort = { key: key, down: on ? !choices.sort.down : D().firstDown(key) };
        rowsShown = PAGE_ROWS;
        keep();
        redrawTable();
        if (parts.heads[key] && parts.heads[key].focus) { parts.heads[key].focus(); }
      });
    });
    parts.heads = heads;
    rows.slice(0, rowsShown).forEach(function (row) {
      var tr = add(body, "tr");
      tr.setAttribute("data-ticker", row.ticker);
      keys.forEach(function (key) {
        if (key === "ticker") { button(add(tr, "td", "sc-first"), "sc-tick", row.ticker); return; }
        if (key === "name") { add(tr, "td", "sc-name", row.name); return; }
        var move = /^[dm]\d+$/.test(key) ? D().signClass(key, row[key]) : "";
        add(tr, "td", move, D().cellText(key, row));
      });
    });
    openOnClick(body);
  }

  // every name that passes, not only the rows on the screen, in the order of the table
  function copyTickers(rows, said) {
    var words = rows.map(function (r) { return r.ticker; }).join(", "), done = "Copied " + plural(rows.length, "ticker.", "tickers.");
    function byHand() {
      var area = add(document.body, "textarea", "vh"), ok = false;
      area.value = words;
      try { area.select(); ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(area);
      said.textContent = ok ? done : "This browser did not allow the copy.";
    }
    try {
      navigator.clipboard.writeText(words).then(function () { said.textContent = done; }, byHand);
    } catch (e) { byHand(); }
  }

  // ---- the detail card

  function openDetail(ticker, from) {
    var row = data ? D().find(data.rows, ticker) : null, card = byId("market-detail");
    if (!row || !card) { return; }
    picked = ticker;
    opener = from || null;
    clear(card);
    var who = add(card, "div", "md-who");
    add(who, "b", "", row.ticker);
    add(who, "span", "", row.name);
    add(who, "span", "muted", D().shortGroup(row.group));
    // on a wide screen the button stands beside the name, on a phone the stylesheet puts it under the figures
    var foot = add(card, "div", "md-foot"), said = add(foot, "span", "muted");
    said.setAttribute("role", "status");
    button(foot, "md-open", "Open in My tickers", function () {
      if (host.open(ticker)) { closeDetail(); } else { said.textContent = EIGHT_NOTE; }
    });
    var shut = button(card, "md-close", "Close", closeDetail);
    var grid = add(card, "div", "md-grid");
    function cell(label, words, cls) {
      var c = add(grid, "div");
      add(c, "span", "mk-label", label);
      add(c, "span", "md-value" + (cls ? " " + cls : ""), words);
    }
    D().PERIODS.forEach(function (p) { cell(p[1], D().text(p[0], row[p[0]]), D().signClass(p[0], row[p[0]])); });
    cell("Volatility 1y", D().text("vol", row.vol));
    cell("Yield", D().text("yield", row["yield"]));
    cell("Next earnings", row.earnings ? D().shortDate(row.earnings) : (row.kind === "etf" ? "none" : D().NA));
    if (isLocal()) {
      cell("Last close", D().text("price", row.price));
      cell(row.kind === "etf" ? "Assets, bn" : "Value, bn", D().text("value", row.value));
    }
    card.hidden = false;
    if (from && shut.focus && typeof from.matches === "function" && from.matches(":focus-visible")) { shut.focus(); }
  }

  function closeDetail() {
    var card = byId("market-detail");
    if (!card || card.hidden) { return; }
    card.hidden = true;
    picked = null;
    // the keyboard goes back to where the card was opened from, when that is still on the page
    if (opener && opener.focus && document.contains && document.contains(opener)) { opener.focus({ preventScroll: true }); }
    opener = null;
  }

  // ---- what app.js calls

  // host: { local, tickers (the index's list), asOf (the index's date), saved (the saved choices or null), load() (a promise of the
  // file), changed(choices), go(view), open(ticker) (true when it was opened, false when eight are chosen) }
  function start(theHost) {
    host = theHost;
    choices = D().cleanChoices(host.saved, isLocal());
    if (typeof window.addEventListener === "function") {
      window.addEventListener("resize", function () {
        if (view === "market" && status === "ready" && parts.map && parts.map.clientWidth !== mapWidth) { drawMap(); }
      });
    }
    document.addEventListener("keydown", function (e) { if (e && e.key === "Escape") { closeDetail(); } });
  }

  // called with "market" or "screener" when that view is shown, and with null when My tickers is
  function show(which) {
    if (which !== view) { closeDetail(); }
    var tip = byId("market-tip");
    if (tip) { tip.hidden = true; }
    view = which;
    if (!view) { return; }
    if (status === "new") { load(); } else { draw(); }
  }

  window.Market = { start: start, show: show, picked: function () { return picked; } };
})();
