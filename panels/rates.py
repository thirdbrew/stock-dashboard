"""Rates panel: how a ticker's daily returns moved together with a Treasury fund's, in the past.

The block holds the fit of core.metrics.rates.rate_sensitivity (derived numbers only, no price
level) and the role the ticker plays: the rates proxy itself, the benchmark (one factor: it is not
regressed on itself), or any other ticker (two factors: the proxy and the benchmark).
"""

import json

from panels import (REASON_THIN, RATES_PROXY, Panel, TickerContext,  # noqa: F401
                    finish, page_template, sensitivity_block)

ID, TITLE = "rates", "Rates"

REASON_PROXY = "this fund is the rates measure itself"
REASON_UNAVAILABLE = "rates measure unavailable"


def compute(ctx: TickerContext) -> dict | None:
    return finish(sensitivity_block(ctx, RATES_PROXY, ctx.rates_closes, REASON_PROXY,
                                    REASON_UNAVAILABLE))


# The sentences the panel shows that are fixed. Tests and documents quote them; the script below
# carries each of them verbatim (placed where the markers __NOTE__ and so on stand).
NOTE = ("How each ticker moved together with Treasury prices over the last year, and how large its "
        "moves were on past Fed decision days. A description of the past: it does not say what a "
        "ticker does when rates change.")
BETA_TEXT = ("Rates beta: the ticker's average move, in percent, on a day the 7-10 year Treasury "
             "fund (IEF) rose 1%, with the market's move held fixed (the benchmark's own row has "
             "no market term: the fund alone). Ordinary least squares on daily log returns over "
             "the last 252 sessions the series share; the t-statistic uses standard errors "
             "robust to changing volatility. The fund's price rises when yields fall, so a "
             "positive rates beta means that, for the same move of the market, the ticker tended "
             "to do better on days yields fell; it is not the ticker's plain direction on those "
             "days. With about 250 sessions a t-statistic smaller than about 2 in size is not "
             "distinguishable from no relation, and among eight unrelated rows one such size "
             "turns up by chance about one time in three.")
FED_TEXT = ("Fed decision days are those of the calendar file within each ticker's loaded history "
            "(up to five years); a move is the absolute daily return.")
NO_FED = "No Fed decision day falls inside the history loaded for the chosen tickers."
NO_CALENDAR = "The calendar of Fed decision days could not be read."

# The calendar's Fed days reach the script in two lists of rows with a date (ISO text) and a kind,
# "FOMC" for a Fed decision: index.calendar.past ends the day before the build, and
# index.calendar.events starts on the day of the build (core/events/calendar.py). A build on the
# evening of a decision holds that day's return, so the script reads both. A day still to come
# matches no return.
_SCRIPT = r"""
  var NOTE = __NOTE__;
  var BETA_TEXT = __BETA_TEXT__;
  var FED_TEXT = __FED_TEXT__;
  var NO_FED = __NO_FED__;
  var NO_CALENDAR = __NO_CALENDAR__;
  var HEADS = ["Ticker", "Rates beta", "t-statistic", "Market beta", "R squared", "Sessions"];

  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function isDate(x) { return typeof x === "string" && /^\d{4}-\d{2}-\d{2}$/.test(x); }
  function median(values) {
    var s = values.slice().sort(function (a, b) { return a - b; }), h = Math.floor(s.length / 2);
    return s.length % 2 ? s[h] : (s[h - 1] + s[h]) / 2;
  }
  // true when the page's calendar is an object whose past rows are an array
  function calendarReadable() {
    var c = index && index.calendar;
    return !!c && typeof c === "object" && !Array.isArray(c) && Array.isArray(c.past);
  }
  // the Fed decision days of the page's calendar, past and listed ahead, as a set of ISO dates
  function fedDays() {
    var cal = calendarReadable() ? index.calendar : { past: [] };
    var days = {}, count = 0;
    cal.past.concat(Array.isArray(cal.events) ? cal.events : []).forEach(function (e) {
      if (e && typeof e === "object" && e.kind === "FOMC" && isDate(e.date) &&
          !Object.prototype.hasOwnProperty.call(days, e.date)) {
        days[e.date] = true;
        count += 1;
      }
    });
    return count ? days : null;
  }
  // one ticker's line, or null when its file holds no returns
  function fedLine(it, days) {
    var rets = Array.isArray(it.returns) ? it.returns : [];
    var dates = Array.isArray(it.return_dates) ? it.return_dates : [];
    var all = [], fed = [], i;
    for (i = 0; i < rets.length; i += 1) {
      if (!isNum(rets[i])) { continue; }
      all.push(Math.abs(rets[i]) * 100);
      if (i < dates.length && Object.prototype.hasOwnProperty.call(days, dates[i])) {
        fed.push(Math.abs(rets[i]) * 100);
      }
    }
    var t = SD.text(it.ticker);
    if (!all.length) { return null; }
    if (!fed.length) { return t + ": no Fed decision day in its history."; }
    return t + ": median move on " + fed.length + " Fed decision " + (fed.length === 1 ? "day " : "days ") +
           SD.num(median(fed), 2) +
           "%; on all " + all.length + " days " + SD.num(median(all), 2) + "%.";
  }

  var body = SD.body(el);
  if (SD.none(body, items)) { return; }
  body.appendChild(SD.el("p", NOTE, "caption"));
  // a row of two cells (no fit): its reason spans the five columns after the ticker
  SD.fitTable(body, items, "rates", HEADS);
  body.appendChild(SD.el("p", BETA_TEXT, "caption"));

  body.appendChild(SD.el("h3", "Fed decision days"));
  if (!calendarReadable()) {
    body.appendChild(SD.el("p", NO_CALENDAR));
  } else {
    var days = fedDays(), lines = [];
    if (days) {
      items.forEach(function (it) {
        var s = fedLine(it, days);
        if (s) { lines.push(s); }
      });
    }
    if (lines.length) { lines.forEach(function (s) { body.appendChild(SD.el("p", s)); }); }
    else { body.appendChild(SD.el("p", NO_FED)); }
  }
  body.appendChild(SD.el("p", FED_TEXT, "caption"));
"""

SCRIPT = (_SCRIPT.replace("__NOTE__", json.dumps(NOTE))
          .replace("__BETA_TEXT__", json.dumps(BETA_TEXT))
          .replace("__FED_TEXT__", json.dumps(FED_TEXT))
          .replace("__NO_FED__", json.dumps(NO_FED))
          .replace("__NO_CALENDAR__", json.dumps(NO_CALENDAR)))

template = page_template(ID, TITLE, SCRIPT)

PANEL = Panel(id=ID, title=TITLE, order=45, needs=("closes", "spy", "rates"), compute=compute,
              template=template)
