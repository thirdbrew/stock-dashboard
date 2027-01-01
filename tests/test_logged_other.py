"""A second run for a session whose ranges are logged already. The log keeps the first run's range
and that one is graded, so the page says so when it shows another one. Offline, made-up data.
"""

import json
import subprocess
from datetime import date, datetime

import pandas as pd
import pytest

import build as build_mod
from core.forecast.bands import make_forecast
from core.forecast.log import forecast_rows, read_log
from panels import COMMON_JS
from test_build import (NODE, NY, WED, Fake, SeqClock, go, load, log_row,
                        needs_node, world)

EVENING = datetime(2026, 11, 25, 22, 15, tzinfo=NY)
HOLIDAY_NIGHT = datetime(2026, 11, 26, 22, 15, tzinfo=NY)
BOUNDS = ("lo68", "hi68", "lo95", "hi95")


def late_split():
    """AAA splits 2-for-1 on Wednesday and the source has not yet halved the older closes."""
    data = world(end=WED)
    data["AAA"].loc[data["AAA"].index < pd.Timestamp(WED)] *= 2.0
    return data


def two_runs(base, first, second, when=HOLIDAY_NIGHT):
    """The data folder after the first and after the second of two public builds, and the log."""
    code, out, root, _ = go(base, clock=SeqClock(EVENING), fake=Fake(first))
    assert code == 0
    before = {p.name: load(p) for p in (out / "data" / "tickers").glob("*.json")}
    code, out, root, _ = go(base, clock=SeqClock(when), fake=Fake(second), root=root,
                            cache=base / "cache", out=out)
    assert code == 0
    return before, {p.name: load(p) for p in (out / "data" / "tickers").glob("*.json")}, read_log(root)


def other(item):
    return item["panels"]["bands"].get("logged_other")


# ---- the page says which range is graded

def test_a_second_run_with_other_closes_says_that_another_range_is_graded(tmp_path):
    first, second, log = two_runs(tmp_path, late_split(), world(end=WED))
    item = second["AAA.json"]
    row = log[(log["ticker"] == "AAA") & (log["horizon"] == 5)].iloc[0]
    assert item["as_of"] == WED.isoformat() and len(log[log["ticker"] == "AAA"]) == 2
    assert row["lo68"] < 5 * item["panels"]["bands"]["5"]["lo68"]       # -25.7% logged, -2.2% shown
    assert other(item) == ["5", "21"]
    assert all(other(v) is None for v in first.values())                # nothing was logged before
    assert [k for k, v in second.items() if other(v)] == ["AAA.json"]


# ---- as before

def test_the_range_shown_is_the_one_of_this_run(tmp_path):
    """Also after a split the source corrected late: the logged range is the one from wrong closes."""
    _first, second, _log = two_runs(tmp_path, late_split(), world(end=WED))
    own = make_forecast(world(end=WED)["AAA"])
    for h in (5, 21):
        for k in BOUNDS:
            assert second["AAA.json"]["panels"]["bands"][str(h)][k] == own[h][k], (h, k)
    lows = [c["lo95"] for c in second["AAA.json"]["chart"]["cone"]]
    assert lows == sorted(lows, reverse=True)                           # the shaded range never narrows


def test_a_second_run_on_the_same_closes_changes_nothing(tmp_path):
    first, second, _log = two_runs(tmp_path, world(end=WED), world(end=WED))
    assert first == second and all(other(v) is None for v in second.values())


def test_the_next_session_has_its_own_range_and_no_note(tmp_path):
    nxt = date(2026, 11, 27)
    _first, second, log = two_runs(tmp_path, late_split(), world(end=nxt),
                                   datetime(2026, 11, 27, 22, 15, tzinfo=NY))
    assert second["AAA.json"]["as_of"] == nxt.isoformat()
    assert all(other(v) is None for v in second.values()) and len(log[log["ticker"] == "AAA"]) == 4


# ---- which horizons, and how far apart

def fc(**change):
    rec = {"sigma": 0.05, "lo68": -0.05, "hi68": 0.05, "lo95": -0.1, "hi95": 0.1, "base_sigma": 0.05,
           "base_lo68": -0.05, "base_hi68": 0.05, "base_lo95": -0.1, "base_hi95": 0.1, "fallback": 0}
    return {5: dict(rec), 21: dict(rec, **change)}


def log_of(*rows):
    return pd.DataFrame(list(rows)).astype({"horizon": int, **{k: float for k in BOUNDS}})


@pytest.mark.parametrize("bound", BOUNDS)
@pytest.mark.parametrize("by, want", [(0.0, ()), (0.000499, ()), (0.0005, (21,)), (-0.0005, (21,)),
                                      (0.2, (21,))])
def test_a_bound_counts_from_five_hundredths_of_a_point(bound, by, want):
    day = WED.isoformat()
    log = log_of(log_row(day, horizon=5), log_row(day, horizon=21))
    shown = fc(**{bound: fc()[21][bound] + by})
    assert build_mod.logged_other("AAA", WED, shown, log) == want


def test_only_the_tickers_own_first_row_for_the_session_counts():
    day, far = WED.isoformat(), dict(lo68=-0.3, hi68=0.3)
    look = lambda *rows: build_mod.logged_other("AAA", WED, fc(), log_of(*rows))
    assert look(log_row(day, ticker="BBB", **far)) == ()
    assert look(log_row("2026-11-24", **far)) == ()
    assert look(log_row(day, horizon=5, **far)) == (5,)                 # a log that lacks the other horizon
    assert look(log_row(day), log_row(day, **far)) == ()                # the grader takes the first row
    assert look(log_row(day, **far), log_row(day)) == (21,)
    assert build_mod.logged_other("AAA", WED, None, log_of(log_row(day, **far))) == ()
    assert build_mod.logged_other("AAA", WED, fc(), pd.DataFrame()) == ()


def test_the_rows_a_run_writes_are_never_another_range():
    for name, closes in world().items():
        mine = make_forecast(closes)
        log = log_of(*forecast_rows(WED, name, mine))
        assert build_mod.logged_other(name, WED, mine, log) == (), name


# ---- the table of ranges

RUN = r"""
"use strict";
const fs = require("fs"), vm = require("vm");
const made = [];
function node(tag) { const n = { tag: tag, kids: [], appendChild: function (k) { n.kids.push(k); return k; } }; return n; }
global.window = {};
const [common, script, items] = JSON.parse(fs.readFileSync(0, "utf8"));
global.document = { createElement: node, getElementById: function () { return null; } };
vm.runInThisContext(common);
const SD = window.SD;
SD.body = function () { return node("div"); };
SD.el = function (tag, text) { const n = node(tag); if (tag === "p") { made.push(text); } return n; };
SD.chart = function () {}; SD.chartBox = function () { return node("div"); }; SD.table = function () {};
new Function("SD", "el", "items", script)(SD, node("div"), items);
console.log(JSON.stringify(made));
"""


@needs_node
def test_the_table_names_the_ticker_and_the_horizon():
    import panels.bands as bands
    rec = {"sigma": 0.02, "lo68": -0.02, "hi68": 0.02, "lo95": -0.05, "hi95": 0.06, "fallback": 0}

    def item(t, **more):
        return {"ticker": t, "ok": True, "panels": {"bands": {"5": rec, "21": rec, "note": "n", **more}}}

    def said(*items):
        r = subprocess.run([NODE, "-e", RUN], input=json.dumps([COMMON_JS, bands.SCRIPT, items]),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    text = (": an earlier run logged a different range for this session. The logged range is the one "
            "that is graded, not the one shown here.")
    assert said(item("AAA"), item("BBB")) == ["n"]
    assert said(item("AAA", logged_other=["21"]), item("BBB")) == ["AAA" + text, "n"]
    assert said(item("AAA", logged_other=["5", "21"]), item("BBB", logged_other=["21"])) == [
        "AAA" + text, "AAA, BBB" + text, "n"]
