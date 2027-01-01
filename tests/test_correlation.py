"""The Risk tab's correlation when one ticker has dates that the other lacks: a lost bar, or a coin's
weekend. Offline; made-up prices. The tab itself is drawn in node, from returns as the build writes them.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from build import Shared, ticker_payload
from core.forecast.grader import GRADE_COLUMNS
from js_harness import FAKE_DOM_JS, write_common
from panels import risk

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

DRAW = r"""
var fs = require("fs"), vm = require("vm"), panels = {};
globalThis.registerPanel = function (id, fn) { panels[id] = fn; };
vm.runInThisContext(fs.readFileSync(process.argv[2], "utf8"));
vm.runInThisContext(fs.readFileSync(process.argv[3], "utf8"));
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, "utf8")).map(function (items) {
  var el = new Node("section"), body = new Node("div");
  body.className = "panel-body"; el.appendChild(body);
  panels.risk(el, items, {});
  var table = collect(el, function (x) { return x.className === "corr"; }, [])[0];
  var rows = collect(table, function (x) { return x.tagName === "tr"; }, []);
  return [rows[1].children[2].textContent, rows[2].children[1].textContent];
})));
"""


def item(name, closes):
    """The ticker file the build writes for these closes."""
    shared = Shared(mode="public", as_of=closes.index[-1].date(), sessions=[], spy_closes=closes,
                    short_interest=None, grades=pd.DataFrame(columns=GRADE_COLUMNS), scorecard={},
                    first_date=None, cache_dir=Path("no-such-folder"), fetchers=None, blocked=set(),
                    started=None, closes={name: closes}, forecasts={name: None})
    return ticker_payload({"ticker": name, "name": name, "kind": "stock"}, shared, [risk.PANEL])[0]


def shown(tmp_path, pairs, template=risk.template):
    """What the matrix prints for each (closes, closes), asked once in each order."""
    script = tmp_path / "risk.js"
    script.write_text(re.search(r"<script>(.*)</script>", template, re.S).group(1), encoding="utf-8")
    (tmp_path / "draw.js").write_text(FAKE_DOM_JS + DRAW, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "draw.js"), str(write_common(tmp_path)), str(script)],
                       input=json.dumps([[item("AAA", a), item("BBB", b)] for a, b in pairs]),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert all(ab == ba for ab, ba in got), "the matrix is not symmetric"
    return [ab for ab, _ba in got]


def on_common_dates(a, b):
    """The correlation of the returns between the dates both have, from the unrounded prices."""
    both = a.index.intersection(b.index)
    x, y = (s[both].pct_change().dropna().iloc[-252:] for s in (a, b))
    return float(np.corrcoef(x, y)[0, 1])


def series(values, days):
    return pd.Series(np.asarray(values, dtype=float), index=pd.DatetimeIndex(days))


def walk(seed, n, sd=0.01):
    return 100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, sd, n)))


# ---- both returns of a pair cover the same days

def test_twins_stay_twins_when_one_of_them_lost_a_day(tmp_path):
    days = pd.bdate_range("2026-01-05", periods=60)
    a = series(walk(1, 60), days)
    a.iloc[30:] *= 1.08                                     # a large move on the day that is lost
    assert shown(tmp_path, [(a, a.drop(days[30])), (a, a.drop(days[[10, 30, 31]]))]) == ["1.00", "1.00"]


def test_a_coins_weekend_belongs_to_the_funds_monday(tmp_path):
    days = pd.date_range("2025-01-06", periods=500)
    coin = series(walk(2, 500, 0.03), days)
    fund = coin[coin.index.weekday < 5]
    assert shown(tmp_path, [(coin, fund)]) == ["1.00"]


def test_a_lost_day_leaves_the_correlation_of_the_common_dates(tmp_path):
    days = pd.bdate_range("2025-01-06", periods=300)
    a = walk(3, 300)
    b = a ** 0.6 * walk(4, 300, 0.006)
    a[200:] *= 1.1
    b[200:] *= 1.1
    a, b = series(a, days), series(b, days).drop(days[200])
    assert shown(tmp_path, [(a, b)]) == [f"{on_common_dates(a, b):.2f}"]


@pytest.mark.parametrize("lost", [1, 2])
def test_a_day_lost_at_the_start_of_a_short_history(tmp_path, lost):
    # the first return of one file covers two days; the file says from which day on
    days = pd.bdate_range("2026-01-05", periods=40)
    a = series(walk(7, 40), days)
    a.iloc[lost:] *= 1.2
    assert shown(tmp_path, [(a, a.drop(days[lost])), (a, a.iloc[lost - 1:].drop(days[lost]))]) == ["1.00", "1.00"]


def test_a_file_says_from_which_day_its_first_return_is():
    days = pd.bdate_range("2020-01-06", periods=1300)
    full, short = item("AAA", series(walk(8, 1300), days)), item("BBB", series([1, 2, 3], days[:3]))
    assert full["returns_from"] == days[39].date().isoformat() and len(full["returns"]) == 1260
    assert short["returns_from"] == "2020-01-06" and short["return_dates"][0] == "2020-01-07"
    assert item("CCC", series([5], days[:1]))["returns_from"] == "2020-01-06"


# ---- cases that the tab showed right when it paired the returns as published

def test_the_first_common_date_is_paired_as_published(tmp_path):
    # the first has dates 0, 1 and 4 and the second 2, 3 and 4 before they run together
    days = pd.date_range("2026-01-01", periods=25)
    swing = np.cumprod([1.01, 0.99] * 10)
    a = series([100, 100, 100, *(100 * swing)], days[[0, 1, *range(4, 25)]])
    b = series([100, 110, 110, *(110 * swing)], days[2:])
    assert shown(tmp_path, [(a, b)]) == ["1.00"]


def test_a_price_that_only_moves_between_the_common_dates_has_no_correlation(tmp_path):
    def flat_with(extra):
        """21 common closes of 100, with the extra closes between the 11th and the 12th; the other
        ticker rises once, right after them."""
        days = pd.date_range("2026-01-01", periods=21 + len(extra))
        a = series([100] * 11 + extra + [100] * 10, days)
        b = series([100] * 11 + [101] * 10, days[:11].append(days[11 + len(extra):]))
        return a, b
    assert shown(tmp_path, [flat_with([103, 100]), flat_with([107, 100] * 11)]) == ["n/a", "n/a"]


def test_rounding_does_not_turn_the_sign_of_two_nearly_steady_prices(tmp_path):
    steps = [98.71 - 0.01 * i for i in range(21)]
    days = pd.date_range("2026-01-01", periods=22)
    a = series([*steps[:20], 98.52, steps[20]], days)
    b = series(steps, days.delete(20))
    assert shown(tmp_path, [(a, b)]) == ["1.00"]


def test_tickers_without_dates_of_their_own_are_shown_as_before(tmp_path):
    days = pd.bdate_range("2026-01-05", periods=80)
    a, b = series(walk(5, 80), days), series(walk(6, 80), days)
    assert shown(tmp_path, [(a, b), (a, b.iloc[40:])]) == [
        f"{on_common_dates(a, b):.2f}", f"{on_common_dates(a, b.iloc[40:]):.2f}"]
