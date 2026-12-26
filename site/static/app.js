(function () {
  "use strict";

  var STORE_KEY = "stockdash:v1";
  var MAX_TICKERS = 8;
  var DEFAULT_TICKERS = ["SPY", "QQQ"];
  var LOCAL_PATTERN = /^[A-Z0-9.\-]{1,10}$/;
  var FAILED_TEXT = "This panel could not be drawn.";
  var CHART_FAILED_TEXT = "The chart could not be drawn.";
  var NO_BRACKETS_TEXT = "Past forecasts appear once logged monthly ranges reach their outcome dates.";
  var RADAR_ID = "radar";
  // The panels that existed before the saved value began to list the panels it had seen: with no such list
  // a panel outside this set is one the saved value cannot have known, so it starts switched on.
  var EARLIER_PANELS = ["compare", "fair_value", "trend", "risk", "bands", "scorecard", "dates", "positioning"];
  var RANGE_IDS = ["1M", "3M", "6M", "1Y", "3Y", "5Y"];
  var DEFAULT_RANGE = "1Y";
  var MARKERS = [
    ["EARNINGS", "Earnings"], ["EX_DIVIDEND", "Ex-dividend"], ["SPLIT", "Splits"],
    ["FOMC", "Fed decisions"], ["CPI", "CPI"], ["NFP", "Jobs report"]
  ];

  var panelFns = Object.create(null);   // each panel id mapped to its drawing function
  var index = null;                     // data/index.json, plus .scorecard, .calendar and .radar
  var known = Object.create(null);      // each ticker mapped to its index entry
  var isLocal = false;
  var THEME_CHOICES = [["dark", "Dark"], ["light", "Light"]];
  var DEFAULT_THEME = "dark";
  var state = { tickers: [], panels: [], focus: null, range: DEFAULT_RANGE, compare: false, markers: [], brackets: true, tab: null, theme: DEFAULT_THEME };
  var itemCache = Object.create(null);  // each ticker mapped to the promise of its ticker file, per page load; a failed file is not kept
  var failedItems = Object.create(null); // each ticker whose last file failed mapped to what is drawn for it until a good file comes
  var drawCount = 0;
  var drawn = false;                    // true once a draw has finished, so there are ticker files to draw again
  var chartItems = [];                  // the ticker files of the last draw, kept for chart redraws
  var rangeButtons = [];                // [{id, node}] of the range row, to move the pressed mark
  var themeChoice = null;               // "dark", "light" or null: only what the user picked, kept apart from state
  var stateReady = false;               // true once initState has read the saved value into state
  var chipNodes = [];                 // [{ticker, item, button}] of the chips row, to move the pressed mark
  var themeButtons = [];                // [{id, node}] of the theme switch, to move the pressed mark
  var tabNodes = [];                    // [{id, node}] of the panel tabs, to move the selected mark
  var FIRST_VIEW = "tickers";
  var view = FIRST_VIEW;                // "tickers", "market" or "screener"
  var startView = FIRST_VIEW;           // the view of an address that names none
  var viewButtons = [];                 // [{id, node}] of the view switch, to move the pressed mark
  var viewScroll = Object.create(null); // each view mapped to where it was scrolled to when it was left
  var drawLater = false;                // true when My tickers has files to draw and is not on the page
  var marketChoices = null;             // the saved choices of the Market and Screener views, kept as they are

  window.registerPanel = function (id, fn) { panelFns[id] = fn; };

  function byId(id) { return document.getElementById(id); }

  function clearNode(node) {
    while (node.firstChild) { node.removeChild(node.firstChild); }
  }

  function say(text) {
    var box = byId("message");
    if (box) { box.textContent = text; }
  }

  function fetchJson(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) {
        var problem = new Error("request failed");
        problem.status = r.status;
        throw problem;
      }
      return r.json();
    });
  }

  // ---- saved choices

  function readSaved() {
    try {
      var raw = window.localStorage.getItem(STORE_KEY);
      if (!raw) { return null; }
      var value = JSON.parse(raw);
      return value && typeof value === "object" ? value : null;
    } catch (e) {
      return null;
    }
  }

  // the ids of every panel the index lists, in its order
  function panelIds() {
    return index && Array.isArray(index.panels) ? index.panels.map(function (p) { return p.id; }) : [];
  }

  // The view and the choices of the two other views are written only when they are not the first view and
  // were touched. `known` is every panel this page has listed, so a later page can tell a panel switched off on purpose
  // from one that did not exist yet. The theme is written only when the user chose one: a theme taken
  // from the device is not a choice.
  function save() {
    try {
      var value = {
        tickers: state.tickers, panels: state.panels, focus: state.focus, range: state.range,
        compare: state.compare, markers: state.markers, brackets: state.brackets, tab: state.tab,
        known: panelIds()
      };
      if (themeChoice) { value.theme = themeChoice; }
      if (view !== FIRST_VIEW) { value.view = view; }        // the first view is what no saved view means
      if (marketChoices) { value.market = marketChoices; }
      window.localStorage.setItem(STORE_KEY, JSON.stringify(value));
    } catch (e) {
      /* storage can be blocked: the page works without it */
    }
  }

  // A choice made before the saved value has been read into state: add the theme to what is saved and
  // write nothing else, so the saved tickers and panels survive.
  function saveThemeOnly() {
    try {
      var value = readSaved();
      if (!value || Array.isArray(value)) { value = {}; }
      value.theme = themeChoice;
      window.localStorage.setItem(STORE_KEY, JSON.stringify(value));
    } catch (e) {
      /* storage can be blocked: the page works without it */
    }
  }

  function validTheme(name) {
    return THEME_CHOICES.some(function (choice) { return choice[0] === name; });
  }

  // ---- theme

  // The device's preference as true or false, or undefined when the browser cannot say.
  function devicePrefersDark() {
    try {
      if (typeof window.matchMedia === "function") {
        return window.matchMedia("(prefers-color-scheme: dark)").matches;
      }
    } catch (e) {
      /* the preference cannot be read: the default theme applies */
    }
    return undefined;
  }

  // The theme to apply: the user's choice, else the device's preference. The layout script is looked up
  // each time; without it the choice applies, and with no choice the default theme.
  function pickTheme(choice) {
    var fallback = choice ? choice : DEFAULT_THEME;
    var lib = window.Layout;
    if (!lib || typeof lib.themeFor !== "function") { return fallback; }
    try {
      return lib.themeFor(choice, devicePrefersDark());
    } catch (e) {
      return fallback;
    }
  }

  function applyTheme(theme) {
    state.theme = theme;
    try {
      document.documentElement.setAttribute("data-theme", theme);
    } catch (e) {
      /* no root element to mark: nothing to restyle */
    }
  }

  // ---- the three views

  function pageHash() {
    return typeof location !== "undefined" && location && typeof location.hash === "string" ? location.hash : "";
  }

  // The view an address and a saved value ask for. The layout script is looked up each time; without it,
  // or when it fails, the page is My tickers.
  function pickView(hash, saved) {
    var lib = window.Layout;
    if (!lib || typeof lib.viewFor !== "function") { return FIRST_VIEW; }
    try {
      return lib.viewFor(hash, saved);
    } catch (e) {
      return FIRST_VIEW;
    }
  }

  // The stylesheet shows and hides by this one mark on the root element, so the page never shows the parts
  // of another view while it loads.
  function markView(name) {
    view = name;
    try {
      document.documentElement.setAttribute("data-view", name);
    } catch (e) {
      /* no root element to mark: the page shows My tickers */
    }
    viewButtons.forEach(function (b) { b.node.setAttribute("aria-pressed", b.id === view ? "true" : "false"); });
  }

  // tells the script of the two other views which of them is shown (null for My tickers); a page without that
  // script says so in the message line
  function tellMarket() {
    var lib = window.Market;
    if (lib && typeof lib.show === "function") {
      try { lib.show(view === FIRST_VIEW ? null : view); return; } catch (e) { /* the line below */ }
    }
    if (view !== FIRST_VIEW) { say("This view could not be drawn."); }
  }

  function scrollPage(top) {
    try {
      if (typeof window.scrollTo === "function") { window.scrollTo(0, top); }
    } catch (e) { /* a page that cannot scroll still shows the view */ }
  }

  function showView(name) {
    if (name === view) { return; }
    markView(name);
    if (!stateReady) { return; }        // setup() tells the scripts once the index is there
    save();
    say("");
    tellMarket();
    if (view === FIRST_VIEW) {
      if (drawLater) { drawLater = false; draw(chartItems); }
      scrollActiveTab();                // the row could not be measured while it was hidden
    }
  }

  // a view button, or a control that leads to another view: the address takes the view's name, so the
  // browser's Back button returns to the view before it
  function goTo(name, top) {
    if (name === view) { return; }
    if (typeof window.pageYOffset === "number") { viewScroll[view] = window.pageYOffset; }
    showView(name);
    try {
      if (typeof location !== "undefined" && location) { location.hash = name; }
    } catch (e) { /* an address that cannot be changed: the view is shown all the same */ }
    scrollPage(typeof top === "number" ? top : (viewScroll[name] || 0));
  }

  function wireAddress() {
    if (typeof window.addEventListener !== "function") { return; }
    window.addEventListener("hashchange", function () {
      var name = pickView(pageHash(), startView);
      if (name === view) { return; }    // goTo has shown it already
      showView(name);
      scrollPage(viewScroll[name] || 0);
    });
  }

  function renderViewSwitch() {
    var box = byId("view-switch");
    var lib = window.Layout;
    if (!box || !lib || !Array.isArray(lib.VIEWS)) { return; }
    clearNode(box);
    viewButtons = [];
    lib.VIEWS.forEach(function (v) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.id = "view-button-" + v[0];
      btn.textContent = v[1];
      btn.addEventListener("click", function () { goTo(v[0]); });
      box.appendChild(btn);
      viewButtons.push({ id: v[0], node: btn });
    });
    markView(view);
  }

  // opens a ticker of the other views in My tickers, chosen and in focus; false when eight others are chosen
  function openTicker(ticker) {
    if (!allowed(ticker)) { return false; }
    var fresh = state.tickers.indexOf(ticker) < 0;
    if (fresh && state.tickers.length >= MAX_TICKERS) { return false; }
    if (fresh) {
      state.tickers.push(ticker);
      drawLater = false;                // the files of the new list are drawn once, when they are here
    }
    var changed = state.focus !== ticker;
    state.focus = ticker;
    if (changed && !fresh && drawn) { drawLater = true; }   // before the first draw, that draw uses the focus
    renderChosen();
    goTo(FIRST_VIEW, 0);
    if (fresh) { refresh(); }
    return true;
  }

  function startMarket() {
    var lib = window.Market;
    if (!lib || typeof lib.start !== "function") { return; }
    try {
      lib.start({
        local: isLocal, tickers: index.tickers, asOf: index.as_of, saved: marketChoices,
        load: function () { return fetchJson("data/market.json"); },
        changed: function (choices) { marketChoices = choices; save(); },
        go: function (name) { goTo(name, 0); },
        open: openTicker
      });
    } catch (e) { /* the views say that they could not be drawn */ }
  }

  // one spelling per ticker, as the build and the server write it: a dot is a dash ("BRK.B" is "BRK-B")
  function normalize(text) { return String(text).trim().toUpperCase().replace(/\./g, "-"); }

  function allowed(ticker) {
    return isLocal ? LOCAL_PATTERN.test(ticker) : ticker in known;
  }

  function markerIds() { return MARKERS.map(function (m) { return m[0]; }); }

  // The active panel: the wanted one when it is enabled, else the first enabled one, else null. The layout
  // script is looked up each time; without it, or when it fails, the first enabled panel is the active one.
  function pickTab(wanted, enabled) {
    var fallback = enabled.length > 0 ? enabled[0] : null;
    var lib = window.Layout;
    if (!lib || typeof lib.activeTab !== "function") { return fallback; }
    try {
      return lib.activeTab(wanted, enabled);
    } catch (e) {
      return fallback;
    }
  }

  function initState() {
    var saved = readSaved();
    var ids = index.panels.map(function (p) { return p.id; });
    var tickers;
    if (saved && Array.isArray(saved.tickers)) {
      tickers = [];
      saved.tickers.forEach(function (t) {
        if (typeof t !== "string") { return; }
        t = normalize(t);
        if (allowed(t) && tickers.indexOf(t) < 0 && tickers.length < MAX_TICKERS) { tickers.push(t); }
      });
    } else {
      tickers = DEFAULT_TICKERS.filter(function (t) { return t in known; });
    }
    var panels = ids.slice();
    if (saved && Array.isArray(saved.panels)) {
      // a panel the saved value has never seen starts on: it is not in `known` when that list exists,
      // else it is not one of the panels that existed before the list was kept
      var seen = Array.isArray(saved.known) ? saved.known : null;
      panels = ids.filter(function (id) {
        if (saved.panels.indexOf(id) >= 0) { return true; }
        return seen ? seen.indexOf(id) < 0 : EARLIER_PANELS.indexOf(id) < 0;
      });
    }
    var wanted = saved && typeof saved.focus === "string" ? normalize(saved.focus) : null;
    var focus = tickers.indexOf(wanted) >= 0 ? wanted : (tickers.length > 0 ? tickers[0] : null);
    var range = saved && typeof saved.range === "string" && RANGE_IDS.indexOf(saved.range) >= 0 ? saved.range : DEFAULT_RANGE;
    var markers = markerIds();
    if (saved && Array.isArray(saved.markers)) {
      markers = markers.filter(function (id) { return saved.markers.indexOf(id) >= 0; });
    }
    state = {
      tickers: tickers, panels: panels, focus: focus, range: range,
      compare: saved && typeof saved.compare === "boolean" ? saved.compare : false,
      markers: markers,
      brackets: saved && typeof saved.brackets === "boolean" ? saved.brackets : true,
      tab: pickTab(saved ? saved.tab : null, panels),
      theme: state.theme                // already applied while the page loaded
    };
    stateReady = true;
  }

  // ---- ticker files and drawing

  function failedItem(ticker) {
    return { ticker: ticker, name: ticker, ok: false, panels: {} };
  }

  // A good file is kept. A failed one is not: the next change to the tickers or panels asks for it again. The page
  // does not wait for that second answer; it draws the failed file and draws once more when a good one comes.
  function loadTicker(ticker) {
    if (!(ticker in itemCache)) {
      itemCache[ticker] = fetchJson("data/tickers/" + encodeURIComponent(ticker) + ".json").then(
        function (item) {
          return item && item.ticker === ticker && item.mode === index.mode ? item : failedItem(ticker);
        },
        function () { return failedItem(ticker); }).then(function (item) {
          if (item.ok !== true) {
            delete itemCache[ticker];
            failedItems[ticker] = item;
          } else if (ticker in failedItems) {
            delete failedItems[ticker];
            if (state.tickers.indexOf(ticker) >= 0) { drawFiles(); }
          }
          return item;
        });
    }
  }

  function emptyBox(body) {
    if (window.SD && typeof window.SD.clear === "function") {
      try { window.SD.clear(body); } catch (e) { clearNode(body); }
    } else {
      clearNode(body);
    }
  }

  function failureLine(body, text) {
    emptyBox(body);
    var p = document.createElement("p");
    p.className = "panel-failed";
    p.textContent = text;
    body.appendChild(p);
  }

  function showFailure(section) {
    failureLine(section.querySelector(".panel-body") || section, FAILED_TEXT);
  }

  // ---- the chart of the focused ticker

  function focusItem() {
    for (var i = 0; i < chartItems.length; i++) {
      if (chartItems[i] && chartItems[i].ticker === state.focus) { return chartItems[i]; }
    }
    return null;
  }

  function returnsCount(item) {
    return item && Array.isArray(item.returns) ? item.returns.length : 0;
  }

  function hasBrackets(item) {
    return !!(item && item.chart && Array.isArray(item.chart.brackets) && item.chart.brackets.length > 0);
  }

  // The chart script is looked up each time: the page works, panels and all, when it is missing.
  function chartLib(name) {
    var lib = window.FocusChart;
    if (!lib || typeof lib[name] !== "function") { throw new Error("chart script missing"); }
    return lib;
  }

  function chartView(item) {
    var others = [];
    if (state.compare) {
      chartItems.forEach(function (other) {
        if (other && other.ok === true && other.ticker !== item.ticker) { others.push(other); }
      });
    }
    return {
      item: item, others: others, range: state.range, markers: state.markers.slice(), brackets: state.brackets,
      calendar: index.calendar || null, siteAsOf: index.as_of, local: isLocal
    };
  }

  function drawChart() {
    var lib = chartLib("draw");
    var box = byId("focus-body");
    var item = focusItem();
    if (!box) { return; }
    if (!item) { emptyBox(box); return; }
    lib.draw(box, chartView(item));
  }

  function showChartFailure() {
    var box = byId("focus-body");
    if (box) { failureLine(box, CHART_FAILED_TEXT); }
  }

  // redraws the chart only, never the panels and never a ticker file; `before` can move a mark first
  function redrawChart(before) {
    try {
      if (before) { before(); }
      drawChart();
    } catch (e) {
      showChartFailure();
    }
  }

  function markRange() {
    var lib = chartLib("effectiveRange");
    var shown = lib.effectiveRange(returnsCount(focusItem()), state.range);
    rangeButtons.forEach(function (r) { r.node.setAttribute("aria-pressed", r.id === shown ? "true" : "false"); });
  }

  // ---- the header of the focused ticker and its key figures

  // The layout script is looked up each time: the page works, chart and panels, when it is missing.
  function layoutLib(name) {
    var lib = window.Layout;
    if (!lib || typeof lib[name] !== "function") { throw new Error("layout script missing"); }
    return lib;
  }

  function setText(id, text) {
    var node = byId(id);
    if (node) { node.textContent = text; }
  }

  // shows `text` in the node, or hides the node when there is none
  function showText(id, text) {
    var node = byId(id);
    if (!node) { return; }
    node.textContent = text ? text : "";
    node.hidden = !text;
  }

  // the focused ticker's file, or null while there is no focus or its file has not been drawn yet
  function shownItem() {
    return state.focus ? focusItem() : null;
  }

  function renderHeader() {
    var box = byId("ticker-head");
    if (!box) { return; }
    try {
      var item = shownItem();
      if (!item) { box.hidden = true; return; }
      var view = layoutLib("headerView").headerView(item, known[state.focus], isLocal);
      setText("head-symbol", view.symbol);
      setText("head-name", view.name);
      setText("head-kind", view.kind);
      var change = byId("head-change");
      change.textContent = view.change;
      change.className = view.changeClass ? "chg " + view.changeClass : "chg";
      showText("head-price", view.price);
      setText("head-asof", view.asOf);
      showText("head-note", view.note);
      box.hidden = false;
    } catch (e) {
      box.hidden = true;
    }
  }

  function renderFigures() {
    var box = byId("key-figures");
    if (!box) { return; }
    try {
      var item = shownItem();
      if (!item) { box.hidden = true; return; }
      var cells = layoutLib("keyFigures").keyFigures(item);
      clearNode(box);
      cells.forEach(function (cell) {
        var card = document.createElement("div");
        card.className = "card kcard";
        var label = document.createElement("div");
        label.className = "l";
        label.textContent = cell.label;
        var value = document.createElement("div");
        value.className = cell.cls ? "v " + cell.cls : "v";
        value.textContent = cell.text;
        card.appendChild(label);
        card.appendChild(value);
        box.appendChild(card);
      });
      box.hidden = false;
    } catch (e) {
      box.hidden = true;
    }
  }

  function addSwitch(box, key, text, checked, disabled, apply) {
    var label = document.createElement("label");
    label.className = "toggle";
    var check = document.createElement("input");
    check.type = "checkbox";
    check.id = "sw-" + key;
    check.checked = checked;
    check.disabled = disabled;
    check.setAttribute("data-switch", key);
    check.addEventListener("change", function () {
      if (check.disabled) { return; }
      apply(check.checked);
      save();
      redrawChart();
    });
    label.setAttribute("for", check.id);
    var span = document.createElement("span");
    span.textContent = text;
    label.appendChild(check);
    label.appendChild(span);
    box.appendChild(label);
  }

  function renderSwitches() {
    var box = byId("chart-switches");
    if (!box) { return; }
    clearNode(box);
    var item = focusItem();
    addSwitch(box, "compare", "Compare", state.compare, chartItems.length < 2, function (on) { state.compare = on; });
    MARKERS.forEach(function (m) {
      var key = m[0];
      if (key === "EARNINGS" && item && item.kind === "etf") { return; }
      addSwitch(box, key, m[1], state.markers.indexOf(key) >= 0, false, function (on) {
        state.markers = markerIds().filter(function (id) { return id === key ? on : state.markers.indexOf(id) >= 0; });
      });
    });
    var has = hasBrackets(item);
    addSwitch(box, "brackets", "Past forecasts", state.brackets, !has, function (on) { state.brackets = on; });
    if (!has) {
      var note = document.createElement("p");
      note.className = "caption";
      note.textContent = NO_BRACKETS_TEXT;
      box.appendChild(note);
    }
  }

  function renderRanges() {
    var box = byId("range-buttons");
    if (!box) { return; }
    var lib = chartLib("rangeEnabled");
    var n = returnsCount(focusItem());
    clearNode(box);
    rangeButtons = [];
    RANGE_IDS.forEach(function (id) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.id = "range-" + id;
      btn.textContent = id;
      btn.disabled = !lib.rangeEnabled(n, id);
      btn.addEventListener("click", function () {
        if (btn.disabled) { return; }
        state.range = id;
        save();
        redrawChart(markRange);
      });
      box.appendChild(btn);
      rangeButtons.push({ id: id, node: btn });
    });
    markRange();
  }

  function renderChartControls() {
    renderSwitches();
    renderRanges();
  }

  function renderChart() {
    try {
      renderChartControls();
      drawChart();
    } catch (e) {
      showChartFailure();
    }
  }

  // each part has its own guard: a failing header or figures never stops the chart or the panels
  function drawFocus(items) {
    chartItems = items;
    renderHeader();
    renderFigures();
    renderChart();
  }

  // Shows the active panel's section as the tab panel and hides every other; returns the shown section, or
  // null when no panel is enabled.
  function showPanels() {
    var sections = document.querySelectorAll("[data-panel]");
    var shown = null;
    for (var i = 0; i < sections.length; i++) {
      var section = sections[i];
      var on = section.getAttribute("data-panel") === state.tab;
      section.hidden = !on;
      if (on) {
        section.setAttribute("role", "tabpanel");
        shown = section;
      } else {
        section.removeAttribute("role");
      }
    }
    return shown;
  }

  // only the active panel is drawn: the others wait until their tab is chosen
  function drawActivePanel(items) {
    var section = showPanels();
    if (!section) { return; }
    try {
      if (typeof panelFns[state.tab] !== "function") { throw new Error("panel not registered"); }
      panelFns[state.tab](section, items, index, { focus: state.focus || null });
    } catch (e) {
      showFailure(section);
    }
  }

  // while another view is shown only the bell follows the files; the rest is drawn when My tickers is back,
  // because a chart made in a hidden box has no size
  function draw(items) {
    drawn = true;
    if (view !== FIRST_VIEW) {
      chartItems = items;
      drawLater = true;
      renderBell(items);
      return;
    }
    drawFocus(items);
    drawActivePanel(items);
    renderBell(items);
  }

  // draws the chosen tickers from the files already asked for
  function drawFiles() {
    drawCount += 1;
    var mine = drawCount;
    Promise.all(state.tickers.map(function (t) { return failedItems[t] || itemCache[t]; })).then(function (items) {
      if (mine === drawCount) { draw(items); }
    });
  }

  function refresh() {
    save();
    state.tickers.forEach(loadTicker);
    drawFiles();
  }

  // ---- controls

  // the focused chip is marked in its class and in aria-pressed
  function markChips() {
    chipNodes.forEach(function (chip) {
      var on = chip.ticker === state.focus;
      chip.item.className = on ? "chip on" : "chip";
      chip.button.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  // a chip's symbol button: focus that ticker and redraw what follows the focus, from the files already loaded
  function focusChip(ticker, button) {
    if (state.tickers.indexOf(ticker) < 0) { return; }   // a stale chip: its ticker was removed and the row has been rebuilt
    var changed = state.focus !== ticker;
    state.focus = ticker;
    save();
    markChips();
    renderHeader();
    renderFigures();
    renderChart();
    // the active panel follows the focus too (the Compare bars take the focused ticker's colour); before the
    // first draw there are no files to draw from, and the draw that follows the loading uses the focus
    if (changed && drawn) { drawActivePanel(chartItems); }
    if (button && typeof button.focus === "function") { button.focus(); }   // keep the keyboard on this chip
  }

  function renderChosen() {
    var list = byId("chosen");
    clearNode(list);
    chipNodes = [];
    state.tickers.forEach(function (t) {
      var li = document.createElement("li");
      var symbol = document.createElement("button");
      symbol.type = "button";
      symbol.className = "sym";
      symbol.textContent = t;
      if (known[t] && known[t].name && known[t].name !== t) { symbol.setAttribute("title", known[t].name); }
      symbol.addEventListener("click", function () { focusChip(t, symbol); });
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "rm";
      remove.textContent = "x";
      remove.setAttribute("aria-label", "Remove " + t);
      remove.addEventListener("click", function () { removeTicker(t); });
      li.appendChild(symbol);
      li.appendChild(remove);
      list.appendChild(li);
      chipNodes.push({ ticker: t, item: li, button: symbol });
    });
    markChips();
  }

  function removeTicker(ticker) {
    state.tickers = state.tickers.filter(function (t) { return t !== ticker; });
    if (state.focus === ticker) { state.focus = state.tickers.length > 0 ? state.tickers[0] : null; }
    say("");
    renderChosen();
    refresh();
  }

  function addTicker(raw) {
    var t = normalize(raw);
    if (!t) { return; }
    if (state.tickers.indexOf(t) >= 0) { goTo(FIRST_VIEW); say(t + " is already chosen."); return; }
    if (state.tickers.length >= MAX_TICKERS) { say("You can compare at most eight tickers."); return; }
    if (!allowed(t)) {
      say(isLocal ? t + " is not a valid ticker." : t + " is not in this site's list.");
      return;
    }
    state.tickers.push(t);
    if (!state.focus) { state.focus = t; }
    byId("ticker-input").value = "";
    say("");
    renderChosen();
    goTo(FIRST_VIEW);                   // a ticker is added to My tickers, whatever view it was typed in
    refresh();
  }

  function renderPicker() {
    var list = byId("ticker-list");
    clearNode(list);
    index.tickers.forEach(function (t) {
      var option = document.createElement("option");
      option.value = t.ticker;
      option.textContent = t.name || t.ticker;
      list.appendChild(option);
    });
    var input = byId("ticker-input");
    byId("add-ticker").addEventListener("click", function () { addTicker(input.value); });
    input.addEventListener("keydown", function (e) {
      if (e && e.key === "Enter") {
        if (e.preventDefault) { e.preventDefault(); }
        addTicker(input.value);
      }
    });
    renderChosen();
  }

  // ---- the panel tabs

  // the active tab is marked in aria-selected
  function markTabs() {
    tabNodes.forEach(function (t) { t.node.setAttribute("aria-selected", t.id === state.tab ? "true" : "false"); });
  }

  // Brings the active tab into view in the tab row by moving the row's own scrollLeft (never the page): the
  // numbers are read here and the layout script decides. A row or tab that cannot be measured, or a layout
  // script that is missing or fails, leaves the row where it is.
  function scrollActiveTab() {
    try {
      var row = byId("panel-tabs");
      var tab = null;
      tabNodes.forEach(function (t) { if (t.id === state.tab) { tab = t.node; } });
      if (!row || !tab) { return; }
      var left = tab.offsetLeft;
      // offsetLeft counts from the tab's offset parent: when that is not the row, take the row's own offset off
      if (tab.offsetParent && tab.offsetParent !== row && typeof row.offsetLeft === "number") { left -= row.offsetLeft; }
      var next = layoutLib("tabScroll").tabScroll(left, tab.offsetWidth, row.clientWidth, row.scrollWidth, row.scrollLeft);
      if (typeof next === "number" && isFinite(next) && next !== row.scrollLeft) { row.scrollLeft = next; }
    } catch (e) {
      /* a row that cannot be scrolled still shows its tabs */
    }
  }

  // a tab's click: show that panel, and draw it from the files already loaded (no fetch); before the first
  // draw only the choice is kept, and the draw that follows the loading uses it
  function chooseTab(id, button) {
    if (state.panels.indexOf(id) < 0) { return; }   // a stale tab: its panel was switched off and the row has been rebuilt
    if (button && typeof button.focus === "function") { button.focus(); }   // keep the keyboard on this tab
    if (id === state.tab) { scrollActiveTab(); return; }
    state.tab = id;
    save();
    markTabs();
    scrollActiveTab();
    if (drawn) { drawActivePanel(chartItems); } else { showPanels(); }
  }

  // one tab per enabled panel, in the index's order; with none enabled the row is empty and hidden
  function renderTabs() {
    var row = byId("panel-tabs");
    if (!row) { return; }
    clearNode(row);
    tabNodes = [];
    index.panels.forEach(function (p) {
      if (state.panels.indexOf(p.id) < 0) { return; }
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tab";
      btn.id = "tab-" + p.id;
      btn.setAttribute("role", "tab");
      btn.textContent = p.title;
      btn.addEventListener("click", function () { chooseTab(p.id, btn); });
      row.appendChild(btn);
      tabNodes.push({ id: p.id, node: btn });
    });
    row.hidden = tabNodes.length === 0;
    markTabs();
    scrollActiveTab();
  }

  function renderToggles() {
    var box = byId("panel-toggles");
    clearNode(box);
    index.panels.forEach(function (p) {
      var label = document.createElement("label");
      label.className = "toggle";
      var check = document.createElement("input");
      check.type = "checkbox";
      check.checked = state.panels.indexOf(p.id) >= 0;
      check.addEventListener("change", function () {
        var on = state.panels.filter(function (id) { return id !== p.id; });
        if (check.checked) { on.push(p.id); }
        state.panels = index.panels.map(function (q) { return q.id; }).filter(function (id) { return on.indexOf(id) >= 0; });
        state.tab = pickTab(state.tab, state.panels);
        renderTabs();
        showPanels();
        refresh();
      });
      var text = document.createElement("span");
      text.textContent = p.title;
      label.appendChild(check);
      label.appendChild(text);
      box.appendChild(label);
    });
  }

  // ---- the radar bell

  function hasRadar() {
    return !!index && index.panels.some(function (p) { return p.id === RADAR_ID; });
  }

  // The bell is shown only when the index lists the Radar panel and the layout script can count; its badge
  // holds the number of Radar lines for the loaded tickers whose last session is the page's date (a ticker
  // with an older one counts nothing) and is hidden at zero. A count that cannot be
  // made hides the bell, and never stops the page.
  function renderBell(items) {
    var bell = byId("radar-bell");
    var badge = byId("radar-count");
    if (!bell) { return; }
    try {
      if (!hasRadar()) { bell.hidden = true; return; }
      var n = layoutLib("radarCount").radarCount(items, index.as_of);
      if (typeof n !== "number" || !isFinite(n) || n < 0) { throw new Error("bad count"); }
      bell.setAttribute("aria-label", n > 0 ? "Radar: " + n + " for your tickers" : "Radar");
      if (badge) {
        badge.textContent = n > 0 ? String(n) : "";
        badge.hidden = n <= 0;
      }
      bell.hidden = false;
    } catch (e) {
      bell.hidden = true;
      if (badge) { badge.hidden = true; }
    }
  }

  // Scroll the window so the tab row sits 8 px below the sticky top bar (never above the top of the page).
  // Returns false, having done nothing, when the window cannot scroll or the tab row or the bar cannot be measured.
  function scrollBelowTopBar() {
    if (typeof window.scrollTo !== "function" || typeof document.querySelector !== "function") { return false; }
    var tabs = byId("panel-tabs");
    var bar = document.querySelector(".topbar");
    if (!tabs || !bar || typeof tabs.getBoundingClientRect !== "function" || typeof bar.getBoundingClientRect !== "function") {
      return false;
    }
    var top = tabs.getBoundingClientRect().top;
    var height = bar.getBoundingClientRect().height;
    var offset = typeof window.pageYOffset === "number" && isFinite(window.pageYOffset) ? window.pageYOffset : 0;
    if (typeof top !== "number" || typeof height !== "number" || !isFinite(top) || !isFinite(height)) { return false; }
    window.scrollTo({ top: Math.max(0, top + offset - height - 8) });
    return true;
  }

  // The tab row goes below the top bar when that can be measured; otherwise the panel's section is brought into
  // view. Neither asks for smooth movement, so the browser's own setting (reduced motion) decides.
  function scrollToPanel(id) {
    try {
      if (scrollBelowTopBar()) { return; }
      var sections = document.querySelectorAll("[data-panel]");
      for (var i = 0; i < sections.length; i++) {
        var section = sections[i];
        if (section.getAttribute("data-panel") === id && typeof section.scrollIntoView === "function") {
          section.scrollIntoView({ block: "start" });
          return;
        }
      }
    } catch (e) {
      /* a page that cannot scroll still shows the panel */
    }
  }

  // The bell's click: switch Radar on when it is off (the panels keep the index's order), make it the open
  // tab, and bring it into view. Nothing is fetched: it is drawn from the ticker files already loaded.
  function openRadar() {
    if (!stateReady || !hasRadar()) { return; }
    goTo(FIRST_VIEW);
    if (state.panels.indexOf(RADAR_ID) < 0) {
      var on = state.panels.concat([RADAR_ID]);
      state.panels = panelIds().filter(function (id) { return on.indexOf(id) >= 0; });
      renderToggles();
      renderTabs();
    }
    chooseTab(RADAR_ID);
    scrollToPanel(RADAR_ID);
  }

  function wireBell() {
    var bell = byId("radar-bell");
    if (bell) { bell.addEventListener("click", function () { openRadar(); }); }
  }

  function renderStatus() {
    byId("status").textContent = "As of " + index.as_of + ". Built " + index.built_at + ". Mode: " + index.mode + ".";
    var banner = byId("mode-banner");
    banner.textContent = isLocal ? "Local mode: price levels are shown on this machine only." : "";
    var warnings = byId("warnings");
    clearNode(warnings);
    (Array.isArray(index.warnings) ? index.warnings : []).forEach(function (w) {
      var li = document.createElement("li");
      li.textContent = String(w);
      warnings.appendChild(li);
    });
  }

  function markTheme() {
    themeButtons.forEach(function (b) { b.node.setAttribute("aria-pressed", b.id === state.theme ? "true" : "false"); });
  }

  // a click: restyle, remember, and draw the chart and panels again from the files already loaded
  // (chart text takes its colour from the page when each chart is made)
  function setTheme(theme) {
    themeChoice = theme;
    applyTheme(theme);
    markTheme();
    if (stateReady) { save(); } else { saveThemeOnly(); }
    if (drawn) { draw(chartItems); }
  }

  function renderThemeSwitch() {
    var box = byId("theme-switch");
    if (!box) { return; }
    clearNode(box);
    themeButtons = [];
    THEME_CHOICES.forEach(function (choice) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.id = "theme-" + choice[0];
      btn.textContent = choice[1];
      btn.addEventListener("click", function () { setTheme(choice[0]); });
      box.appendChild(btn);
      themeButtons.push({ id: choice[0], node: btn });
    });
    markTheme();
  }

  // the Panels button shows and hides the choice of panels
  function wireSettings() {
    var button = byId("settings-button");
    var box = byId("settings");
    if (!button || !box) { return; }
    box.hidden = true;
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("click", function () {
      box.hidden = !box.hidden;
      button.setAttribute("aria-expanded", box.hidden ? "false" : "true");
    });
  }

  // ---- start

  function setup() {
    isLocal = index.mode === "local";
    index.tickers.forEach(function (t) { known[t.ticker] = t; });
    initState();
    renderStatus();
    renderPicker();
    renderToggles();
    renderTabs();
    showPanels();
    renderBell([]);
    wireBell();
    startMarket();
    if (view !== FIRST_VIEW) { tellMarket(); }
    refresh();
  }

  // true when the page was opened from this machine: a worker left behind by a preview of the
  // built site would later answer for whatever else is served on that port. An address that
  // cannot be read as text counts as not loopback.
  function onLoopback() {
    if (typeof location === "undefined" || !location || typeof location.hostname !== "string") { return false; }
    var host = location.hostname.toLowerCase();
    var tail = ".localhost";
    return host === "localhost" || host === "127.0.0.1" || host === "[::1]" ||
           (host.length > tail.length && host.slice(host.length - tail.length) === tail);
  }

  // the public page asks the browser for its service worker (sw.js, beside index.html); the local
  // page never does, a page opened from this machine never does, and a browser that refuses
  // leaves the page as it is
  function registerWorker() {
    var body = document.body;
    if (!body || body.getAttribute("data-mode") !== "public") { return; }
    if (onLoopback()) { return; }
    if (typeof navigator === "undefined" || !navigator.serviceWorker) { return; }
    try {
      var done = navigator.serviceWorker.register("sw.js");
      if (done && done.catch) { done.catch(function () {}); }
    } catch (err) { /* nothing to do: the page works without a worker */ }
  }

  // when the data cannot be loaded the empty cards go: the header, the chart card, the key figures,
  // the tabs and every panel section. The top bar (with the theme switch) and the message stay.
  function hideEmptyCards() {
    markView(FIRST_VIEW);               // the other views have nothing to show either
    try {
      ["view-switch", "ticker-head", "focus-card", "key-figures", "panel-tabs"].forEach(function (id) {
        var node = byId(id);
        if (node) { node.hidden = true; }
      });
      var sections = document.querySelectorAll("[data-panel]");
      for (var i = 0; i < sections.length; i++) { sections[i].hidden = true; }
    } catch (e) { /* the message is already shown: nothing more to do */ }
  }

  function boot() {
    registerWorker();
    renderThemeSwitch();
    renderViewSwitch();
    wireAddress();
    wireSettings();
    fetchJson("data/index.json").then(function (idx) {
      if (!idx || !Array.isArray(idx.tickers) || !Array.isArray(idx.panels)) { throw new Error("bad index"); }
      // A stale tab can load a different build after switching between public and local mode.
      var mode = document.body.getAttribute("data-mode");
      if ((mode !== "local" && mode !== "public") || idx.mode !== mode) { throw new Error("wrong mode"); }
      index = idx;
      var orNull = function () { return null; };
      return Promise.all([fetchJson("data/scorecard.json").catch(orNull), fetchJson("data/calendar.json").catch(orNull),
                          fetchJson("data/radar.json").catch(orNull)]);
    }).then(function (extra) {
      index.scorecard = extra[0];
      index.calendar = extra[1];
      index.radar = extra[2];
      setup();
    }).catch(function () {
      say("The data could not be loaded. Try again later.");
      hideEmptyCards();
    });
  }

  // the theme is set while the script loads, before the page is drawn
  var savedAtLoad = readSaved();
  themeChoice = savedAtLoad && validTheme(savedAtLoad.theme) ? savedAtLoad.theme : null;
  applyTheme(pickTheme(themeChoice));
  // and so is the view: the one the address names, else the saved one
  startView = pickView("", savedAtLoad ? savedAtLoad.view : null);
  marketChoices = savedAtLoad && savedAtLoad.market && typeof savedAtLoad.market === "object" ? savedAtLoad.market : null;
  markView(pickView(pageHash(), startView));

  document.addEventListener("DOMContentLoaded", boot);
})();
