/* Market data: the pure half of the Market and Screener views. It reads data/market.json, colours and
   lays out the map, and filters and sorts the table. No page access and no storage here; market.js
   does the drawing. */
(function () {
  "use strict";

  var NA = "n/a";
  var PERIODS = [["d1", "1 session"], ["d5", "5 sessions"], ["m1", "1 month"], ["m3", "3 months"], ["m12", "12 months"]];
  // the map's colour borders of each period, in percent as shown; the same for every tile
  var STEPS = { d1: [0.5, 1.5, 2.5], d5: [1, 3, 5], m1: [2, 6, 10], m3: [4, 12, 20], m12: [8, 24, 40] };
  // each sector: its name in the data, a short name, and the fund that holds it
  var SECTORS = [
    ["Communication Services", "Communication", "XLC"], ["Consumer Discretionary", "Consumer discretionary", "XLY"],
    ["Consumer Staples", "Consumer staples", "XLP"], ["Energy", "Energy", "XLE"], ["Financials", "Financials", "XLF"],
    ["Health Care", "Health care", "XLV"], ["Industrials", "Industrials", "XLI"],
    ["Information Technology", "Technology", "XLK"], ["Materials", "Materials", "XLB"],
    ["Real Estate", "Real estate", "XLRE"], ["Utilities", "Utilities", "XLU"]
  ];
  var FUND_GROUPS = ["Broad US funds", "World funds", "Sector funds", "Bond funds", "Factor funds", "Commodity funds",
                     "Real estate funds", "Crypto funds"];
  var FUND_TILES = [["SPY", "S&P 500"], ["QQQ", "Nasdaq-100"], ["DIA", "Dow"], ["IWM", "Small companies"],
                    ["VXUS", "World outside US"], ["TLT", "Long Treasuries"], ["GLD", "Gold"], ["IBIT", "Bitcoin"]];
  var UNGROUPED = "Sector not known";

  // How each figure is shown. `times` (and `over`, a divisor) turns the stored number into the shown one and
  // `digits` rounds it, once, with the sums the tabs of My tickers use, so that both show the same digits;
  // `filter` marks the figures with a lowest and a highest value, `local` those that exist in local mode only.
  // `weight` comes rounded to three decimals, so all three are shown: two would round it a second time.
  var FIGURES = [
    { key: "d1", label: "1 session", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "d5", label: "5 sessions", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "m1", label: "1 month", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "m3", label: "3 months", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "m12", label: "12 months", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "vol", label: "Volatility 1y", unit: "%", times: 100, digits: 1, filter: true },
    { key: "beta", label: "Beta vs SPY", unit: "", times: 1, digits: 2, filter: true },
    { key: "fall", label: "Worst fall 1y", unit: "%", times: 100, digits: 1, filter: true },
    { key: "yield", label: "Yield", unit: "%", times: 100, digits: 2, filter: true },
    { key: "vs200", label: "Price vs 200-day average", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "fv", label: "Price vs model base value", unit: "%", times: 100, digits: 1, plus: true, filter: true },
    { key: "dtc", label: "Days-to-cover percentile", unit: "", times: 1, digits: 1, filter: true },
    { key: "price", label: "Last close, USD", unit: "", times: 1, digits: 2, filter: true, local: true },
    { key: "value", label: "Company value, USD bn", unit: "", times: 1, over: 1e9, digits: 1, filter: true, local: true },
    { key: "weight", label: "Share of all company value", unit: "%", times: 1, digits: 3 },
    { key: "z", label: "Last session, in sigmas", unit: "", times: 1, digits: 2, plus: true }
  ];
  var TEXTS = { ticker: "Ticker", name: "Name", group: "Sector or group", trend: "Trend", earnings: "Next earnings",
                fv_conf: "Model confidence", fv_range: "Model range" };
  var CONDITIONS = [["high", "At a 252-session high"], ["low", "At a 252-session low"],
                    ["outside", "Last session outside its own 95% range"], ["soon", "Earnings in the next 14 days"]];
  // the Fair value tab's own three answers; a name without a verdict there has none here
  var MODEL_RANGES = [["below", "Below the model's range"], ["inside", "Inside the model's range"], ["above", "Above the model's range"]];
  var TRENDS = ["rising", "mixed", "falling"];
  var SOON_DAYS = 14;
  var PRESETS = [
    ["At a 252-session high", { high: true }], ["At a 252-session low", { low: true }],
    ["Down 20% or more in 12 months", { ranges: { m12: [null, -20] } }],
    ["Yield 4% or more", { ranges: { yield: [4, null] } }],
    ["Volatility under 20%", { ranges: { vol: [null, 19.9] } }],
    ["Earnings in the next 14 days", { soon: true }],
    ["Below the model's range", { model: ["below"] }]
  ];
  var BASE_COLUMNS = ["d1", "m1", "m12", "vol", "yield"];

  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function isObj(x) { return x !== null && typeof x === "object" && !Array.isArray(x); }
  function isDate(x) { return typeof x === "string" && /^\d{4}-\d{2}-\d{2}$/.test(x); }
  function has(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }

  var BY_KEY = {};
  FIGURES.forEach(function (f) { BY_KEY[f.key] = f; });

  // ---- figures as the page shows them

  // the number the page prints for a stored value, or null: this is what filters and colours compare
  function shown(key, raw) {
    var f = BY_KEY[key];
    if (!f || !isNum(raw)) { return null; }
    var n = Number((f.over ? raw / f.over : raw * f.times).toFixed(f.digits));
    return n === 0 ? 0 : n;                          // no negative zero
  }

  function text(key, raw) {
    var n = shown(key, raw), f = BY_KEY[key];
    if (n === null) { return NA; }
    return (f.plus && n > 0 ? "+" : "") + n.toFixed(f.digits) + f.unit;
  }

  // the class that colours a move: the sign of the number as shown
  function signClass(key, raw) {
    var n = shown(key, raw);
    return n === null || n === 0 ? "" : (n > 0 ? "pos" : "neg");
  }

  // the map's step of a move: -3 to 3, or null without a figure; a border belongs to the stronger step
  function step(period, raw) {
    var n = shown(period, raw);
    if (n === null || !has(STEPS, period)) { return null; }
    var size = Math.abs(n), borders = STEPS[period], s = 0;
    while (s < 3 && size >= borders[s]) { s += 1; }
    return n < 0 ? 0 - s || 0 : s;
  }

  var DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December"];

  function utc(iso) { return new Date(Date.UTC(Number(iso.slice(0, 4)), Number(iso.slice(5, 7)) - 1, Number(iso.slice(8, 10)))); }

  function dateWords(iso) {
    if (!isDate(iso)) { return NA; }
    var d = utc(iso);
    return DAYS[d.getUTCDay()] + ", " + MONTHS[d.getUTCMonth()] + " " + d.getUTCDate() + ", " + d.getUTCFullYear();
  }

  function shortDate(iso) {
    if (!isDate(iso)) { return NA; }
    var d = utc(iso);
    return MONTHS[d.getUTCMonth()].slice(0, 3) + " " + d.getUTCDate();
  }

  function addDays(iso, n) {
    var d = utc(iso);
    d.setUTCDate(d.getUTCDate() + n);
    return d.toISOString().slice(0, 10);
  }

  function shortGroup(name) {
    for (var i = 0; i < SECTORS.length; i++) { if (SECTORS[i][0] === name) { return SECTORS[i][1]; } }
    return typeof name === "string" && name ? name : UNGROUPED;
  }

  // ---- the file

  // The names of data/market.json as objects, one for each row, with the company names of the index. A file
  // of another shape gives null; one without rows gives an empty list. The dollar figures are read only when
  // the page is in local mode.
  function read(file, tickers, local) {
    if (!isObj(file) || !Array.isArray(file.fields) || !Array.isArray(file.rows)) { return null; }
    var names = {}, seen = {}, rows = [];
    (Array.isArray(tickers) ? tickers : []).forEach(function (t) {
      if (isObj(t) && typeof t.ticker === "string") { names[t.ticker] = t.name; }
    });
    var extra = local === true && isObj(file.local) ? file.local : {};
    file.rows.forEach(function (cells, i) {
      if (!Array.isArray(cells)) { return; }
      var row = {};
      file.fields.forEach(function (name, k) { row[name] = k < cells.length ? cells[k] : null; });
      if (typeof row.ticker !== "string" || !row.ticker || has(seen, row.ticker)) { return; }
      seen[row.ticker] = true;
      row.name = has(names, row.ticker) && typeof names[row.ticker] === "string" ? names[row.ticker] : "";
      row.price = Array.isArray(extra.price) && isNum(extra.price[i]) ? extra.price[i] : null;
      row.value = Array.isArray(extra.value) && isNum(extra.value[i]) ? extra.value[i] : null;
      rows.push(row);
    });
    var left = Array.isArray(file.left_out) ? file.left_out.filter(function (t) { return typeof t === "string"; }) : [];
    return { asOf: isDate(file.as_of) ? file.as_of : null, leftOut: left, rows: rows };
  }

  function stocksOf(rows) { return rows.filter(function (r) { return r.kind === "stock"; }); }

  function find(rows, ticker) {
    for (var i = 0; i < rows.length; i++) { if (rows[i].ticker === ticker) { return rows[i]; } }
    return null;
  }

  // ---- the Market view

  // how many stocks rose, fell and stood still in the period (by the move as shown), and the three conditions
  function breadth(rows, period) {
    var out = { up: 0, down: 0, flat: 0, missing: 0, above: 0, averaged: 0, high: 0, low: 0 };
    stocksOf(rows).forEach(function (r) {
      var n = shown(period, r[period]), avg = shown("vs200", r.vs200);
      if (n === null) { out.missing += 1; } else if (n > 0) { out.up += 1; } else if (n < 0) { out.down += 1; } else { out.flat += 1; }
      if (avg !== null) { out.averaged += 1; if (avg > 0) { out.above += 1; } }
      if (r.high === true) { out.high += 1; }
      if (r.low === true) { out.low += 1; }
    });
    return out;
  }

  function byNumber(key, down) {
    return function (a, b) {
      var x = isNum(a[key]) ? a[key] : null, y = isNum(b[key]) ? b[key] : null;
      if (x === null || y === null) { return x === y ? byTicker(a, b) : (x === null ? 1 : -1); }
      return x === y ? byTicker(a, b) : (down ? y - x : x - y);
    };
  }
  function byTicker(a, b) { return a.ticker < b.ticker ? -1 : (a.ticker > b.ticker ? 1 : 0); }

  // the eleven sectors by their fund's move, largest rise first, and how many of a sector's stocks rose
  function sectorRows(rows, period) {
    var stocks = stocksOf(rows);
    var out = SECTORS.map(function (s) {
      var fund = find(rows, s[2]), up = 0, of = 0;
      stocks.forEach(function (r) {
        var n = r.group === s[0] ? shown(period, r[period]) : null;
        if (n !== null) { of += 1; if (n > 0) { up += 1; } }
      });
      return { ticker: s[2], name: s[1], group: s[0], move: fund && isNum(fund[period]) ? fund[period] : null, up: up, of: of };
    });
    return out.sort(byNumber("move", true));
  }

  // the n largest rises and the n largest falls among the stocks
  function biggest(rows, period, n) {
    function side(sign) {
      return stocksOf(rows).filter(function (r) { var m = shown(period, r[period]); return m !== null && m * sign > 0; })
        .sort(byNumber(period, sign > 0)).slice(0, n);
    }
    return { up: side(1), down: side(-1) };
  }

  // The stocks by group for the map, each group's largest first, the groups by their size. A stock without a
  // company value takes the smallest size of its group (of the whole list when its group has none) and is counted.
  function mapGroups(rows) {
    var stocks = stocksOf(rows), least = null, groups = [], byName = {}, missing = 0;
    function smaller(a, b) { return a === null || b < a ? b : a; }
    stocks.forEach(function (r) {
      var name = typeof r.group === "string" && r.group ? r.group : UNGROUPED;
      if (!has(byName, name)) { byName[name] = { name: name, label: shortGroup(name), least: null, size: 0, items: [] }; groups.push(byName[name]); }
      var known = isNum(r.weight) && r.weight > 0;
      if (known) { byName[name].least = smaller(byName[name].least, r.weight); least = smaller(least, r.weight); } else { missing += 1; }
      byName[name].items.push({ row: r, ticker: r.ticker, size: known ? r.weight : null });
    });
    groups.forEach(function (g) {
      g.items.forEach(function (it) {
        if (it.size === null) { it.size = g.least !== null ? g.least : (least !== null ? least : 1); }
        g.size += it.size;
      });
      g.items.sort(function (a, b) { return b.size - a.size || byTicker(a, b); });
    });
    groups.sort(function (a, b) { return b.size - a.size || (a.name < b.name ? -1 : 1); });
    return { groups: groups, missing: missing };
  }

  // The squarified treemap (Bruls, Huizing and van Wijk, 2000): one rectangle {x, y, w, h} for each value, in
  // the order given, with areas in proportion to the values and together filling the box. Rows are laid along
  // the shorter side, and a row is closed when one more tile would make its worst tile longer. A value that is
  // not a positive number, or a box without area, gives null.
  function squarify(values, x, y, w, h) {
    var out = values.map(function () { return null; });
    var order = [], total = 0;
    values.forEach(function (v, i) { if (isNum(v) && v > 0) { order.push(i); total += v; } });
    if (!order.length || !(isNum(w) && isNum(h) && w > 0 && h > 0 && isFinite(total))) { return out; }
    order.sort(function (a, b) { return values[b] - values[a] || a - b; });
    var scale = w * h / total, at = 0;

    // the longest side ratio in a row of areas from `first` up to `last`, of sum `sum`, along `side`
    function worst(first, last, sum, side) {
      var big = values[order[first]] * scale, small = values[order[last]] * scale, s = sum * sum, l = side * side;
      return Math.max(l * big / s, s / (l * small));
    }

    while (at < order.length) {
      var side = Math.min(w, h), end = at, sum = values[order[at]] * scale;
      while (end + 1 < order.length) {
        var next = sum + values[order[end + 1]] * scale;
        if (worst(at, end + 1, next, side) > worst(at, end, sum, side)) { break; }
        end += 1;
        sum = next;
      }
      // the last row takes what is left of the box, so that rounding leaves no sliver
      var done = end === order.length - 1;
      var thick = done ? Math.max(w, h) : Math.min(sum / side, Math.max(w, h)), along = 0;
      for (var k = at; k <= end; k++) {
        var len = k === end ? side - along : values[order[k]] * scale / sum * side;
        out[order[k]] = w >= h ? { x: x, y: y + along, w: thick, h: len } : { x: x + along, y: y, w: len, h: thick };
        along += len;
      }
      if (w >= h) { x += thick; w -= thick; } else { y += thick; h -= thick; }
      at = end + 1;
    }
    return out;
  }

  var HEAD_HEIGHT = 17;

  // One box: its heading strip (when there is room for one) and its tiles, in the box's own coordinates.
  function boxOf(group, x, y, w, h) {
    var head = h >= 44 && w >= 34 ? HEAD_HEIGHT : 0;
    var rects = squarify(group.items.map(function (it) { return it.size; }), 0, head, w, h - head);
    return { name: group.name, label: group.label, x: x, y: y, w: w, h: h, head: head,
             tiles: group.items.map(function (it, i) { return { row: it.row, ticker: it.ticker, rect: rects[i] }; }) };
  }

  // every group in one map of the given width and height
  function wideMap(groups, w, h) {
    var rects = squarify(groups.map(function (g) { return g.size; }), 0, 0, w, h);
    return groups.map(function (g, i) { var r = rects[i]; return boxOf(g, r.x, r.y, r.w, r.h); });
  }

  // the groups under each other at full width: heights follow the size, the largest `most` pixels, none under `least`
  function stackedMap(groups, w, most, least) {
    var top = groups.length ? groups[0].size : 1;
    return groups.map(function (g) { return boxOf(g, 0, 0, w, Math.max(least, Math.round(most * g.size / top))); });
  }

  // What fits on a tile: the ticker and the move, the ticker alone, or nothing, with the font size in pixels.
  // Widths are estimated from the number of characters, on the wide side, so that no text is cut.
  function tileText(w, h, ticker, move) {
    function fits(size, lines) {
      var wide = ticker.length * 0.72 * size;
      if (lines === 2) { wide = Math.max(wide, move.length * 0.6 * size * 0.86); }
      return wide + 5 <= w && size * (lines === 2 ? 2.25 : 1.15) + 3 <= h;
    }
    var most = Math.min(22, Math.max(10, Math.floor(Math.sqrt(w * h) / 5.5)));
    for (var lines = 2; lines >= 1; lines--) {
      for (var size = most; size >= (lines === 2 ? 10 : 9); size--) {
        if (fits(size, lines)) { return { size: size, ticker: true, move: lines === 2 }; }
      }
    }
    return { size: 0, ticker: false, move: false };
  }

  // the text of each of the seven colours, strongest fall to strongest rise read left to right, and with
  // `gaps` an eighth entry for the tiles without a figure
  function legend(period, gaps) {
    var b = STEPS[period];
    var out = [-3, -2, -1, 0, 1, 2, 3].map(function (s) {
      var size = Math.abs(s), sign = s < 0 ? "-" : "+", from = size ? b[size - 1] : 0, to = size < 3 ? b[size] : null;
      var words = size === 0 ? "less than " + b[0] + "% either way"
        : (size === 3 ? sign + from + "% or more" : sign + from + "% to under " + sign + to + "%");
      return { step: s, words: words, mark: size === 0 ? "0" : sign + from };
    });
    if (gaps) { out.push({ step: null, words: "no figure for this period", mark: "no figure" }); }
    return out;
  }

  // ---- the Screener view

  function emptyFilters() {
    return { kind: "all", groups: [], ranges: {}, high: false, low: false, outside: false, soon: false, trend: [], model: [] };
  }

  function filterKeys(local) {
    return FIGURES.filter(function (f) { return f.filter && (local === true || !f.local); }).map(function (f) { return f.key; });
  }

  function groupNames() { return SECTORS.map(function (s) { return s[0]; }).concat(FUND_GROUPS); }

  function oneOf(list, value) { return list.indexOf(value) >= 0; }
  function pick(list, wanted) { return Array.isArray(wanted) ? list.filter(function (x) { return oneOf(wanted, x); }) : []; }

  // filters with every unknown or damaged part dropped, always a complete new object
  function cleanFilters(raw, local) {
    var out = emptyFilters();
    if (!isObj(raw)) { return out; }
    if (raw.kind === "stock" || raw.kind === "etf") { out.kind = raw.kind; }
    out.groups = pick(groupNames(), raw.groups);
    out.trend = pick(TRENDS, raw.trend);
    out.model = pick(MODEL_RANGES.map(function (m) { return m[0]; }), raw.model);
    CONDITIONS.forEach(function (c) { out[c[0]] = raw[c[0]] === true; });
    if (isObj(raw.ranges)) {
      filterKeys(local).forEach(function (key) {
        var pair = has(raw.ranges, key) ? raw.ranges[key] : null;
        if (!Array.isArray(pair)) { return; }
        var lo = isNum(pair[0]) ? pair[0] : null, hi = isNum(pair[1]) ? pair[1] : null;
        if (lo !== null || hi !== null) { out.ranges[key] = [lo, hi]; }
      });
    }
    return out;
  }

  // the filters that are on, in the order of the page: [{key, label}]
  function filtersOn(filters) {
    var out = [];
    if (filters.kind !== "all") { out.push({ key: "kind", label: "Kind" }); }
    if (filters.groups.length) { out.push({ key: "group", label: TEXTS.group }); }
    FIGURES.forEach(function (f) { if (has(filters.ranges, f.key)) { out.push({ key: f.key, label: f.label }); } });
    CONDITIONS.forEach(function (c) { if (filters[c[0]]) { out.push({ key: c[0], label: c[1] }); } });
    if (filters.trend.length) { out.push({ key: "trend", label: TEXTS.trend }); }
    if (filters.model.length) { out.push({ key: "fv_range", label: TEXTS.fv_range }); }
    return out;
  }

  // the filters that are on as short texts, in the order of the page: "Yield 4% or more"
  function filterWords(filters) {
    return filtersOn(filters).map(function (f) {
      if (f.key === "kind") { return filters.kind === "etf" ? "Funds" : "Stocks"; }
      if (f.key === "group") { return filters.groups.map(shortGroup).join(" or "); }
      if (f.key === "trend") { return "Trend " + filters.trend.join(" or "); }
      if (f.key === "fv_range") { var m = filters.model.join(" or "); return m.charAt(0).toUpperCase() + m.slice(1) + " the model's range"; }
      if (!has(filters.ranges, f.key)) { return f.label; }
      var pair = filters.ranges[f.key], unit = BY_KEY[f.key].unit;
      if (pair[0] === null) { return f.label + " " + pair[1] + unit + " or less"; }
      if (pair[1] === null) { return f.label + " " + pair[0] + unit + " or more"; }
      return f.label + " " + pair[0] + unit + " to " + pair[1] + unit;
    });
  }

  // whether a name passes one filter: true, false, or null when it has no figure for it
  function passes(row, key, filters, asOf) {
    var v = row[key];
    if (key === "kind") { return row.kind === filters.kind; }
    if (key === "group") { return typeof v === "string" && v ? oneOf(filters.groups, v) : null; }
    if (key === "trend") { return oneOf(TRENDS, v) ? oneOf(filters.trend, v) : null; }
    if (key === "fv_range") { return typeof v === "string" && v ? oneOf(filters.model, v) : null; }
    if (key === "high" || key === "low") { return typeof v === "boolean" ? v : null; }
    if (key === "outside") { return isNum(v) ? v === 95 : null; }
    if (key === "soon") { return isDate(row.earnings) && isDate(asOf) ? row.earnings > asOf && row.earnings <= addDays(asOf, SOON_DAYS) : null; }
    var n = shown(key, v), pair = filters.ranges[key];
    if (n === null) { return null; }
    return (pair[0] === null || n >= pair[0]) && (pair[1] === null || n <= pair[1]);
  }

  // The names that pass every filter, in the order given, and the names left out only because a figure is
  // missing: they fail no filter, and lack the figure of at least one. `missing` says for which filter and how
  // many (a name that lacks two counts at both), and `without` how many names that is.
  function screen(rows, filters, asOf) {
    var on = filtersOn(filters), counts = {}, out = [], without = 0;
    rows.forEach(function (row) {
      var lacks = [], fails = false;
      on.forEach(function (f) {
        var p = passes(row, f.key, filters, asOf);
        if (p === false) { fails = true; } else if (p === null) { lacks.push(f.key); }
      });
      if (fails) { return; }
      if (!lacks.length) { out.push(row); return; }
      without += 1;
      lacks.forEach(function (key) {
        counts[key] = counts[key] || { n: 0, funds: 0 };
        counts[key].n += 1;
        if (row.kind === "etf") { counts[key].funds += 1; }
      });
    });
    return {
      rows: out, without: without,
      missing: on.filter(function (f) { return has(counts, f.key); }).map(function (f) {
        return { key: f.key, label: f.label, n: counts[f.key].n, funds: counts[f.key].funds };
      })
    };
  }

  // What stands in a number field: { value: a number or null, bad: true when it is no number }. A browser
  // gives an empty text for an entry it cannot read and says so apart, as `badInput`.
  function readBound(entry, badInput) {
    var words = String(entry).trim(), n = Number(words);
    if (words === "") { return { value: null, bad: badInput === true }; }
    return isFinite(n) ? { value: n, bad: false } : { value: null, bad: true };
  }

  // The filters that cannot be used, with the reason: a field that holds no number (`bad` maps the figure to
  // [lowest, highest], true for such a field), or a lowest value above the highest. [{key, sides, words}]
  function senseless(filters, bad) {
    var out = [];
    FIGURES.forEach(function (f) {
      var b = has(bad || {}, f.key) ? bad[f.key] : [false, false], p = has(filters.ranges, f.key) ? filters.ranges[f.key] : [null, null];
      var why = b[0] && b[1] ? "neither value is a number" : (b[0] ? "its lowest value is not a number" : (b[1] ? "its highest value is not a number" : ""));
      var sides = [b[0], b[1]];
      if (!why && p[0] !== null && p[1] !== null && p[0] > p[1]) { why = "its lowest value is above its highest"; sides = [true, true]; }
      if (why) { out.push({ key: f.key, sides: sides, words: f.label + " is not used: " + why + "." }); }
    });
    return out;
  }

  // the filters without the senseless ones
  function usable(filters, bad) {
    var out = cleanFilters(filters, true);
    senseless(filters, bad).forEach(function (s) { delete out.ranges[s.key]; });
    return out;
  }

  function defaultSort(local) { return { key: local === true ? "value" : "weight", down: true }; }

  function sortable(key, local) {
    if (typeof key !== "string") { return false; }
    if (has(BY_KEY, key)) { return local === true || !BY_KEY[key].local; }
    return has(TEXTS, key);
  }

  // the direction of a first tap on a heading: numbers from the largest, texts and dates from the first
  function firstDown(key) { return has(BY_KEY, key); }

  // A new list sorted by one column. Names without the figure come last whichever way it is sorted, and equal
  // figures stand in the order of their tickers. Texts go by the words the table shows, whatever their capitals.
  function sortRows(rows, sort) {
    if (has(BY_KEY, sort.key)) { return rows.slice().sort(byNumber(sort.key, sort.down)); }
    function words(row) { return typeof row[sort.key] === "string" && row[sort.key] ? cellText(sort.key, row).toLowerCase() : ""; }
    return rows.slice().sort(function (a, b) {
      var x = words(a), y = words(b);
      if (x === y) { return byTicker(a, b); }
      if (!x || !y) { return x ? -1 : 1; }
      return (x < y ? -1 : 1) * (sort.down ? -1 : 1);
    });
  }

  // the columns after ticker and name: the usual ones, then every other field that has a filter or sorts the table
  function columns(filters, sort) {
    var want = BASE_COLUMNS.slice();
    function add(key) { if (!oneOf(want, key) && key !== "ticker" && key !== "name") { want.push(key); } }
    filtersOn(filters).forEach(function (f) {
      if (has(BY_KEY, f.key) || f.key === "group" || f.key === "trend") { add(f.key); }
      if (f.key === "fv") { add("fv_conf"); }
      if (f.key === "fv_range") { add("fv_range"); }
      if (f.key === "outside") { add("z"); }
      if (f.key === "soon") { add("earnings"); }
    });
    add(sort.key);
    var order = ["group"].concat(FIGURES.map(function (f) { return f.key; }), ["trend", "earnings"]);
    order.splice(order.indexOf("fv") + 1, 0, "fv_range", "fv_conf");
    return order.filter(function (key) { return oneOf(want, key); });
  }

  function columnLabel(key) { return has(BY_KEY, key) ? BY_KEY[key].label : (has(TEXTS, key) ? TEXTS[key] : key); }

  function cellText(key, row) {
    if (has(BY_KEY, key)) { return text(key, row[key]); }
    if (key === "group") { return shortGroup(row.group); }
    return typeof row[key] === "string" && row[key] ? row[key] : NA;
  }

  function presetFilters(i) { return cleanFilters(PRESETS[i][1], false); }

  function sameFilters(a, b) { return JSON.stringify(cleanFilters(a, true)) === JSON.stringify(cleanFilters(b, true)); }

  // the choices of the two views read back from storage: anything unknown takes its default
  function cleanChoices(raw, local) {
    var r = isObj(raw) ? raw : {}, sort = defaultSort(local);
    if (isObj(r.sort) && sortable(r.sort.key, local) && typeof r.sort.down === "boolean") {
      sort = { key: r.sort.key, down: r.sort.down };
    }
    return { period: has(STEPS, String(r.period)) ? String(r.period) : "d1", filters: cleanFilters(r.filters, local), sort: sort };
  }

  window.MarketData = {
    PERIODS: PERIODS, STEPS: STEPS, SECTORS: SECTORS, FUND_GROUPS: FUND_GROUPS, FUND_TILES: FUND_TILES, FIGURES: FIGURES,
    CONDITIONS: CONDITIONS, MODEL_RANGES: MODEL_RANGES, TRENDS: TRENDS, PRESETS: PRESETS, NA: NA,
    shown: shown, text: text, signClass: signClass, step: step, dateWords: dateWords, shortDate: shortDate, addDays: addDays,
    shortGroup: shortGroup, read: read, find: find, breadth: breadth, sectorRows: sectorRows, biggest: biggest,
    mapGroups: mapGroups, squarify: squarify, wideMap: wideMap, stackedMap: stackedMap, tileText: tileText, legend: legend,
    emptyFilters: emptyFilters, filterKeys: filterKeys, cleanFilters: cleanFilters, filtersOn: filtersOn, filterWords: filterWords, screen: screen,
    readBound: readBound, senseless: senseless, usable: usable, defaultSort: defaultSort, firstDown: firstDown, sortRows: sortRows, columns: columns,
    columnLabel: columnLabel, cellText: cellText, presetFilters: presetFilters, sameFilters: sameFilters,
    cleanChoices: cleanChoices
  };
})();
