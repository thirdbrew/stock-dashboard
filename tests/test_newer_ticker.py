"""Tests for a ticker whose last session is newer than the page's date: the Radar tab, the bell and
the Market view must not say that its prices were not refreshed.

The page reads its index once and a ticker's file when the ticker is added, so a page opened before a
close can hold a ticker from after it. On a night when the benchmark's prices alone fail, the page's
date stays behind every other ticker. Each case runs the real build or the local server, then the
page's own scripts on a small fake page. Offline; made-up prices only. The tests need `node` on PATH.
"""

import json
import re
import shutil
import subprocess
from datetime import date, datetime

import pytest

import test_build as tb
import test_local as tl
from panels import COMMON_JS, load_panels

STATIC = tb.REPO / "site" / "static"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

MONDAY = date(2026, 12, 7)                             # the session after tb.FRI
MONDAY_NIGHT = datetime(2026, 12, 7, 22, 15, tzinfo=tb.NY)
AT_HIGH = "AAA: closed at its highest adjusted close of the last 252 sessions."

# the fake elements of tests/test_build.py, then a page whose requests are answered from a built site
PAGE = tb.HARNESS.split("function makeEnv(o) {", 1)[0] + r"""
const path = require("path");
const cfg = JSON.parse(fs.readFileSync(process.argv[5], "utf8"));
var site = cfg.opened, ids = {};
function make(tag) { var e = new El(tag); e.style = {}; e.clientWidth = 1100; return e; }
cfg.ids.forEach(function (id) { ids[id] = make("div"); });
var sections = cfg.panels.map(function (p) {
  var s = make("section"), b = make("div");
  s.attrs["data-panel"] = p; b.className = "panel-body"; s.appendChild(b); return s;
});
var doc = { listeners: {}, documentElement: make("html"), body: make("body"), createElement: make,
  getElementById: function (id) { return ids[id] || null; },
  querySelectorAll: function () { return sections; },
  addEventListener: function (t, fn) { (doc.listeners[t] = doc.listeners[t] || []).push(fn); } };
doc.body.attrs["data-mode"] = cfg.mode;
globalThis.window = globalThis;
globalThis.document = doc;
globalThis.location = { hash: "" };
globalThis.localStorage = { data: JSON.stringify(cfg.saved), getItem: function () { return this.data; },
                            setItem: function (k, v) { this.data = v; } };
globalThis.fetch = function (url) {
  var file = path.join(site, url);
  if (!fs.existsSync(file)) { return Promise.resolve({ ok: false, status: 404 }); }
  var text = fs.readFileSync(file, "utf8");
  return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve(JSON.parse(text)); } });
};
cfg.scripts.forEach(function (f) { vm.runInThisContext(fs.readFileSync(f, "utf8"), { filename: path.basename(f) }); });
function texts(node) {
  return node.children.reduce(function (out, c) {
    return out.concat(c.children.length ? texts(c) : (c.textContent ? [c.textContent] : []));
  }, []);
}
(async function () {
  doc.listeners.DOMContentLoaded.forEach(function (fn) { fn({}); });
  await settle();
  site = cfg.now;                                          // the page keeps the index it was opened with
  if (cfg.add) {
    ids["ticker-input"].value = cfg.add;
    ids["add-ticker"].fire("click", {});
    await settle();
  }
  var out = { status: ids.status.textContent, bell: ids["radar-count"].textContent,
              radar: texts(sections[cfg.panels.indexOf("radar")]) };
  ids["view-switch"].children[1].fire("click", {});        // the Market view
  await settle();
  out.market = texts(ids["view-market"]);
  console.log(JSON.stringify(out));
})().catch(function (e) { console.error(e && e.stack || e); process.exit(1); });
"""


def read_page(tmp_path, opened, now, tickers, add=None, mode="public"):
    """What the page shows: opened on the site `opened`, then served from the site `now`, where the
    ticker `add` is added."""
    panels = load_panels()
    scripts = [tmp_path / "common.js", tb.LAYOUT, tb.FOCUS, tb.APP]
    scripts[0].write_text(COMMON_JS, encoding="utf-8")
    for p in panels:
        scripts.append(tmp_path / f"panel_{p.id}.js")
        scripts[-1].write_text(re.search(r"<script>(.*)</script>", p.template, re.S).group(1), encoding="utf-8")
    scripts += [STATIC / "market_data.js", STATIC / "market.js"]
    names = [p.id for p in panels]
    html = (opened / "index.html").read_text(encoding="utf-8")
    cfg = {"opened": str(opened), "now": str(now), "add": add, "mode": mode, "panels": names,
           "scripts": [str(s) for s in scripts], "ids": sorted(set(re.findall(r'\bid="([\w-]+)"', html))),
           "saved": {"tickers": tickers, "panels": names, "known": names, "tab": "radar"}}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    (tmp_path / "page.js").write_text(PAGE, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "page.js"), str(tb.APP), str(tb.LAYOUT), str(tb.FOCUS),
                        str(tmp_path / "cfg.json")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


def jump(closes):
    """The same closes with the last one 20% above every close before it."""
    out = closes.copy()
    out.iloc[-1] = float(out.iloc[:-1].max()) * 1.2
    return out


def two_nights(tmp_path, fail=()):
    """The sites of Friday's and of Monday's build. On the Monday AAA jumps to its highest close of the
    year, and the price source fails for the names in `fail`."""
    code, friday, root, _ = tb.go(tmp_path, out=tmp_path / "friday")
    assert code == 0
    data = tb.world(end=MONDAY)
    data["AAA"] = jump(data["AAA"])
    code, monday, _, _ = tb.go(tmp_path, clock=tb.SeqClock(MONDAY_NIGHT), fake=tb.Fake(data, fail=fail), root=root,
                               cache=tmp_path / "cache", out=tmp_path / "monday")
    assert code == 0
    return friday, monday


def local_site(env, folder):
    """What the local server answers now, as files."""
    for name in ["index.html", "data/index.json", "data/scorecard.json", "data/calendar.json", "data/radar.json",
                 "data/crypto.json", "data/market.json", "data/tickers/QQQ.json", "data/tickers/AAA.json"]:
        got = env.client.get("/" if name == "index.html" else "/" + name)
        assert got.status_code == 200, name
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(got.text, encoding="utf-8")
    return folder


def conditions(got):
    """The lines of the Radar tab's part "Conditions present"."""
    lines = got["radar"]
    return lines[lines.index("Conditions present") + 1: lines.index("Coming up (14 days)")]


def left_out(got):
    """The Market view's line about the names that are not in its table, or None."""
    return next((t for t in got["market"] if t.startswith("Left out, ")), None)


def lists_the_jump(got):
    """AAA's high is listed, and the bell counts it and the move outside the 95% range."""
    lines = conditions(got)
    assert len(lines) == 1 and lines[0].startswith(AT_HIGH), lines
    assert got["bell"] == "2"


# ---- a page opened before the newest close ------------------------------------------------

@pytest.mark.parametrize("opened", ["after the build", "before the build"])
def test_a_ticker_added_after_a_build_lists_its_conditions(tmp_path, opened):
    friday, monday = two_nights(tmp_path)
    before = opened == "before the build"
    got = read_page(tmp_path, friday if before else monday, monday, ["QQQ"], add="AAA")
    assert got["status"].startswith("As of " + ("2026-12-04" if before else "2026-12-07"))
    # the row says which session it shows when that is not the page's
    assert ("AAA (as of 2026-12-07)" if before else "AAA") in got["radar"]
    lists_the_jump(got)


@pytest.mark.parametrize("opened", ["after the close", "before the close"])
def test_a_ticker_added_after_the_close_lists_its_conditions_in_local_mode(tmp_path, opened):
    world = dict(tl.WORLD, AAA=jump(tl.WORLD["AAA"]))      # the last close is Tuesday's, 2026-12-08
    clock = tl.Clock(datetime(2026, 12, 8, 16, 0, tzinfo=tb.NY))
    env = tl.Env(tmp_path, rec=tl.Rec(world=world), clock=clock)
    at_1600 = local_site(env, tmp_path / "at_1600")
    clock.advance(35 * 60)
    at_1635 = local_site(env, tmp_path / "at_1635")
    before = opened == "before the close"
    got = read_page(tmp_path, at_1600 if before else at_1635, at_1635, ["QQQ"], add="AAA", mode="local")
    assert got["status"].startswith("As of " + ("2026-12-07" if before else "2026-12-08"))
    lists_the_jump(got)


# ---- a night when some prices fail --------------------------------------------------------

def test_a_night_without_the_benchmark_lists_the_conditions_of_a_refreshed_ticker(tmp_path):
    _, monday = two_nights(tmp_path, fail={"SPY"})
    got = read_page(tmp_path, monday, monday, ["AAA"])
    assert got["status"].startswith("As of 2026-12-04")   # the benchmark's last session
    lists_the_jump(got)


def test_a_night_without_the_benchmark_gives_the_true_reason_in_the_market_view(tmp_path):
    _, monday = two_nights(tmp_path, fail={"SPY"})
    # the prices of these four were refreshed; they are of the session after the one shown
    assert left_out(read_page(tmp_path, monday, monday, ["AAA"])) == (
        "Left out, because their latest prices are not from this session: QQQ, AAA, BBB, ETF1.")


def test_a_night_with_every_price_leaves_nothing_out(tmp_path):
    _, monday = two_nights(tmp_path)
    got = read_page(tmp_path, monday, monday, ["AAA"])
    assert left_out(got) is None
    lists_the_jump(got)


def test_a_ticker_older_than_the_page_still_lists_no_conditions(tmp_path):
    _, monday = two_nights(tmp_path, fail={"AAA"})
    got = read_page(tmp_path, monday, monday, ["AAA"])
    assert got["status"].startswith("As of 2026-12-07")
    assert "AAA (as of 2026-12-04)" in got["radar"]
    assert conditions(got) == [
        "AAA: data as of 2026-12-04; its conditions are not listed until its prices are refreshed."]
    assert got["bell"] == ""
