"""Radar panel: what is true of a ticker today, stated against the model's own range.

One small block per ticker: how the last session, the session before it and the last five
sessions compare with the range the volatility model set before them (ratios, never price
levels), whether the last close is a 52-week high or low (a yes or no), the next earnings and
ex-dividend dates, and the named conditions present now. The list-wide file data/radar.json is
gathered from these blocks by the build. Nothing here looks at what prices did after a
condition appeared.
"""

import json
from datetime import date

from core.events.moves import EARNINGS, EX_DIVIDEND, chart_events, typical_earnings_move
from core.metrics.radar import (conditions, extreme_52w, rise_z, session_z, weekdays_until)
from panels import Panel, TickerContext, finish, page_template
from panels.positioning import compute as positioning_compute

ID, TITLE = "radar", "Radar"


def _first_after(events: list[dict], kind: str, as_of: date) -> dict | None:
    """The first event of `kind` dated after as_of, or None (events are sorted by date)."""
    for e in events:
        if e.get("kind") != kind:
            continue
        try:
            d = date.fromisoformat(e["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if d > as_of:
            return e
    return None


def compute(ctx: TickerContext) -> dict | None:
    closes = ctx.closes
    move, prev, rise = session_z(closes), session_z(closes, back=1), rise_z(closes)
    extreme = extreme_52w(closes)

    events = chart_events(ctx.fundamentals, closes, ctx.as_of)
    first = _first_after(events, EARNINGS, ctx.as_of) if ctx.kind != "etf" else None
    earnings = None
    if first is not None:
        earnings = {"date": first["date"],
                    "weekdays": weekdays_until(ctx.as_of, date.fromisoformat(first["date"])),
                    "typical": typical_earnings_move(events)}
    dividend = _first_after(events, EX_DIVIDEND, ctx.as_of)

    shorted = positioning_compute(ctx)
    short_top_tenth = bool(shorted and shorted.get("warning") is True)
    block = {"move": move, "prev": prev, "rise": rise, "extreme": extreme,
             "earnings": earnings,
             "ex_dividend": dividend["date"] if dividend is not None else None,
             "short_top_tenth": short_top_tenth,
             "conditions": conditions(move, prev, rise, extreme,
                                      earnings["weekdays"] if earnings is not None else None,
                                      short_top_tenth)}
    return finish(block)


# The sentences the panel shows that are fixed. Tests and documents quote them; the script below
# carries each of them verbatim (placed where the markers __NOTE__ and so on stand).
NOTE = ("Each line states a condition that is present or a date that is scheduled. None is a "
        "signal, and nothing here says what happens next.")
NO_LIST = "The list-wide parts are not available here; they come with the nightly public build."
EXPECTED = ("A model with exact ranges would put about 32% of tickers outside their 68% range and "
            "about 5% outside their 95% range on an average day. On a day when the whole market "
            "moves, many are outside together.")
POSITIONING_POINTER = "The Positioning tab shows the short-interest figures."
MOVES_HEAD = "Outside their 95% range, largest move first (at most 50 shown)"
STALE_TEXT = "data as of {date}; its conditions are not listed until its prices are refreshed."
LIST_FAILED = "The list-wide parts could not be loaded."

_SCRIPT = r"""
  var NOTE = __NOTE__;
  var NO_LIST = __NO_LIST__;
  var EXPECTED = __EXPECTED__;
  var POINTER = __POINTER__;
  var MOVES_HEAD = __MOVES_HEAD__;
  var STALE_TEXT = __STALE_TEXT__;
  var LIST_FAILED = __LIST_FAILED__;
  var WINDOW_DAYS = 14;
  var NONE_PRESENT = "No listed condition is present for the chosen tickers.";
  var NOTHING_DATED = "Nothing dated in the next 14 days.";
  var RANGE_TEXT = { "0": "inside its 68% range", "68": "outside its 68% range",
                     "95": "outside its 95% range" };
  var KIND_TEXT = [["EARNINGS_SOON", "Earnings within five weekdays"],
                   ["HIGH_52W", "At a 252-session high"],
                   ["LOW_52W", "At a 252-session low"],
                   ["OUTSIDE_TWICE", "Outside the 95% range twice running"],
                   ["CROWDED_SHORT_RISING", "Crowded short and rising"]];

  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function isDate(x) { return typeof x === "string" && /^\d{4}-\d{2}-\d{2}$/.test(x); }
  // an ISO date text n calendar days later, by plain arithmetic on year, month and day
  function addDays(iso, n) {
    var t = Date.UTC(Number(iso.slice(0, 4)), Number(iso.slice(5, 7)) - 1, Number(iso.slice(8, 10)) + n);
    return new Date(t).toISOString().slice(0, 10);
  }
  // a move as a signed percent with one decimal and the class that colours it; "0.0%" has neither
  function signed(ret) {
    if (!isNum(ret)) { return null; }
    var t = (ret * 100).toFixed(1);
    if (Number(t) === 0) { return { text: "0.0%", cls: "" }; }
    return Number(t) > 0 ? { text: "+" + t + "%", cls: "pos" } : { text: t + "%", cls: "neg" };
  }
  function cell(text, cls) { return SD.el("td", SD.text(text), cls); }
  // a table whose cells may carry a class: a cell is a text or { text, cls }
  function table(parent, heads, rows) {
    var t = SD.el("table", null, "wrap-cells"), head = SD.el("thead"), tb = SD.el("tbody"), hr = SD.el("tr");
    heads.forEach(function (h) { hr.appendChild(SD.el("th", h)); });
    head.appendChild(hr);
    rows.forEach(function (row) {
      var tr = SD.el("tr");
      row.forEach(function (c) {
        tr.appendChild(typeof c === "object" && c !== null ? cell(c.text, c.cls) : cell(c));
      });
      tb.appendChild(tr);
    });
    t.appendChild(head);
    t.appendChild(tb);
    // the table scrolls sideways in its own box, so the text around it stays in place
    var box = SD.el("div", null, "table-scroll");
    box.appendChild(t);
    parent.appendChild(box);
  }
  function line(body, text, cls) { body.appendChild(SD.el("p", text, cls)); }

  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  line(body, NOTE, "caption");

  // a ticker is stale when its own last-session date is a text older than the page's date: its prices were
  // not refreshed. A newer one (added to a page opened before the last close, or refreshed on a night the
  // benchmark was not) is not stale; its row only says its date. An item with no date of its own, or a
  // page with none, is neither.
  var pageDate = index && typeof index.as_of === "string" && index.as_of ? index.as_of : null;
  function hasOtherDate(it) {
    return pageDate !== null && typeof it.as_of === "string" && it.as_of !== pageDate;
  }
  function isStale(it) { return hasOtherDate(it) && it.as_of < pageDate; }

  // 1. the chosen tickers' last session against their own range
  body.appendChild(SD.el("h3", "Your tickers"));
  var rows = items.map(function (it) {
    var b = SD.block(it, "radar"), m = b && b.move, s = m ? signed(m.ret) : null;
    var name = SD.text(it.ticker) + (hasOtherDate(it) ? " (as of " + SD.text(it.as_of) + ")" : "");
    if (!s || !isNum(m.z)) { return [name, "n/a", "n/a", "n/a"]; }
    var range = Object.prototype.hasOwnProperty.call(RANGE_TEXT, String(m.outside))
      ? RANGE_TEXT[String(m.outside)] : "n/a";
    return [name, { text: s.text, cls: s.cls },
            SD.num(Math.abs(m.z), 2) + " times its one-day sigma", range];
  });
  table(body, ["Ticker", "Last session", "Size", "Range"], rows);

  // 2. the conditions present, ticker first
  function conditionLine(t, kind, b) {
    var x = b.extreme, e = b.earnings, r = b.rise, s;
    if (kind === "EARNINGS_SOON") {
      if (!e || !isDate(e.date) || !isNum(e.weekdays)) { return null; }
      s = t + ": earnings expected " + e.date + ", in " + e.weekdays + (e.weekdays === 1 ? " weekday." : " weekdays.");
      if (e.typical && isNum(e.typical.median) && isNum(e.typical.count)) {
        s += " Typical two-session move at past reports: " + SD.pct(Math.abs(e.typical.median)) +
             " (median of " + e.typical.count + ").";
      }
      return s;
    }
    if (kind === "HIGH_52W" || kind === "LOW_52W") {
      var high = kind === "HIGH_52W", n = x ? (high ? x.high_sessions : x.low_sessions) : null;
      s = t + ": closed at its " + (high ? "highest" : "lowest") + " adjusted close of the last 252 sessions.";
      if (isNum(n) && x && isNum(x.sessions)) {
        s += " That was so on " + n + " of " + x.sessions + " sessions in the history shown.";
      }
      return s;
    }
    if (kind === "OUTSIDE_TWICE") {
      return t + ": moved outside its own 95% one-day range on each of the last two sessions.";
    }
    if (kind === "CROWDED_SHORT_RISING") {
      if (!r || !isNum(r.ret)) { return null; }
      return t + ": days to cover in the top tenth of the screened stocks in the short-interest file, and up " + SD.pct(r.ret) +
             " over five sessions, outside its own 95% five-session range. " + POINTER;
    }
    return null;
  }
  body.appendChild(SD.el("h3", "Conditions present"));
  var lines = [];
  var anyStale = false;
  items.forEach(function (it) {
    if (isStale(it)) {
      anyStale = true;
      lines.push(SD.text(it.ticker) + ": " + STALE_TEXT.replace("{date}", SD.text(it.as_of)));
      return;
    }
    var b = SD.block(it, "radar");
    if (!b || !Array.isArray(b.conditions)) { return; }
    b.conditions.forEach(function (kind) {
      var s = conditionLine(SD.text(it.ticker), kind, b);
      if (s) { lines.push(s); }
    });
  });
  if (lines.length) { lines.forEach(function (s) { line(body, s); }); }
  if (!lines.length && !anyStale) { line(body, NONE_PRESENT); }

  // 3. dates in the 14 days after the index date, soonest first
  body.appendChild(SD.el("h3", "Coming up (14 days)"));
  var asOf = index && isDate(index.as_of) ? index.as_of : null, coming = [];
  function add(date, text) {
    if (asOf && isDate(date) && date > asOf && date <= addDays(asOf, WINDOW_DAYS)) {
      coming.push({ date: date, text: text, seq: coming.length });
    }
  }
  var events = index && index.calendar && Array.isArray(index.calendar.events) ? index.calendar.events : [];
  events.forEach(function (e) {
    if (e && typeof e === "object" && typeof e.label === "string" && e.label) { add(e.date, e.label); }
  });
  items.forEach(function (it) {
    var b = SD.block(it, "radar");
    if (!b) { return; }
    if (b.earnings) { add(b.earnings.date, SD.text(it.ticker) + " earnings expected"); }
    add(b.ex_dividend, SD.text(it.ticker) + " ex-dividend date");
  });
  coming.sort(function (a, b) { return a.date < b.date ? -1 : (a.date > b.date ? 1 : a.seq - b.seq); });
  if (coming.length) { coming.forEach(function (c) { line(body, c.date + ": " + c.text); }); }
  else { line(body, NOTHING_DATED); }

  // 4. the list-wide parts, when the page has the list
  var r = index && index.radar;
  if (!(r && typeof r === "object" && isNum(r.tickers) && r.tickers > 0)) {
    line(body, index && index.mode === "local" ? NO_LIST : LIST_FAILED, "muted");
    return;
  }
  body.appendChild(SD.el("h3", "Across the list (as of " + SD.text(r.as_of) + ")"));
  line(body, SD.text(r.outside68) + " of " + SD.text(r.tickers) + " tickers moved outside their own 68% " +
             "one-day range and " + SD.text(r.outside95) + " outside their 95% range.");
  line(body, EXPECTED);
  var moves = [];
  (Array.isArray(r.moves) ? r.moves : []).forEach(function (m) {
    var s = m && typeof m === "object" ? signed(m.ret) : null;
    if (s && isNum(m.z)) {
      moves.push([SD.text(m.ticker), { text: s.text, cls: s.cls }, SD.num(Math.abs(m.z), 2) + " times"]);
    }
  });
  if (moves.length) {
    body.appendChild(SD.el("h3", MOVES_HEAD));
    table(body, ["Ticker", "Last session", "Size"], moves);
  }

  var found = Array.isArray(r.conditions) ? r.conditions : [], kinds = [];
  KIND_TEXT.forEach(function (k) {
    var names = [];
    found.forEach(function (c) {
      if (c && typeof c === "object" && c.kind === k[0] && typeof c.ticker === "string") { names.push(c.ticker); }
    });
    if (names.length) { kinds.push(k[1] + ": " + names.join(", ")); }
  });
  if (kinds.length) {
    body.appendChild(SD.el("h3", "Conditions across the list"));
    kinds.forEach(function (s) { line(body, s); });
  }

  var reports = [], byDate = {}, order = [];
  (Array.isArray(r.earnings) ? r.earnings : []).forEach(function (e) {
    if (e && typeof e === "object" && isDate(e.date) && typeof e.ticker === "string") {
      if (!Object.prototype.hasOwnProperty.call(byDate, e.date)) { byDate[e.date] = []; order.push(e.date); }
      byDate[e.date].push(e.ticker);
    }
  });
  order.sort();
  order.forEach(function (d) { reports.push(d + ": " + byDate[d].join(", ")); });
  if (reports.length) {
    body.appendChild(SD.el("h3", "Earnings expected in the next 14 days"));
    reports.forEach(function (s) { line(body, s); });
  }

  // the list's ex-dividend dates: dates ascending, the tickers of a date in alphabetical order, at most 40
  // tickers in all and then a last line that counts the rest
  var EX_CAP = 40, exRows = [];
  (Array.isArray(r.ex_dividends) ? r.ex_dividends : []).forEach(function (x) {
    if (x && typeof x === "object" && isDate(x.date) && typeof x.ticker === "string" && x.ticker) {
      exRows.push({ date: x.date, ticker: x.ticker });
    }
  });
  exRows.sort(function (a, b) {
    if (a.date !== b.date) { return a.date < b.date ? -1 : 1; }
    return a.ticker < b.ticker ? -1 : (a.ticker > b.ticker ? 1 : 0);
  });
  if (exRows.length) {
    body.appendChild(SD.el("h3", "Ex-dividend dates in the next 14 days"));
    var exLines = [], exGroup = null;
    exRows.slice(0, EX_CAP).forEach(function (x) {
      if (!exGroup || exGroup.date !== x.date) { exGroup = { date: x.date, tickers: [] }; exLines.push(exGroup); }
      exGroup.tickers.push(x.ticker);
    });
    exLines.forEach(function (g) { line(body, g.date + ": " + g.tickers.join(", ")); });
    if (exRows.length > EX_CAP) { line(body, "and " + (exRows.length - EX_CAP) + " more"); }
  }
"""

SCRIPT = (_SCRIPT.replace("__NOTE__", json.dumps(NOTE))
          .replace("__NO_LIST__", json.dumps(NO_LIST))
          .replace("__EXPECTED__", json.dumps(EXPECTED))
          .replace("__POINTER__", json.dumps(POSITIONING_POINTER))
          .replace("__MOVES_HEAD__", json.dumps(MOVES_HEAD))
          .replace("__STALE_TEXT__", json.dumps(STALE_TEXT))
          .replace("__LIST_FAILED__", json.dumps(LIST_FAILED)))

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=15,
              needs=("closes", "forecast", "fundamentals", "short_interest"), compute=compute,
              template=template)
