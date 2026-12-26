"""Tests for a ticker whose file could not be loaded: the page keeps a good file for as long as it
is open, and asks again for one that failed.

Offline: the real app.js on the fake page of tests/test_build.py, run under node, with the answers
of the local server of tests/test_local.py (fake fetchers, a clock the test can advance).
"""

import json
import shutil
import subprocess

import pytest

import test_build as tb
import test_local as tl

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

# the fake page of test_build without its scenarios, then one of our own: add a ticker, take it off
# and add it again. The request for its file gets the next of cfg.answers each time; "lost" is a
# request that never arrives.
PAGE = tb.HARNESS.split("(async function () {", 1)[0] + r"""
const cfg = JSON.parse(fs.readFileSync(process.argv[5], "utf8"));
const FILE = "data/tickers/" + cfg.ticker + ".json";
var asked = 0, plainEnv = makeEnv;
makeEnv = function (o) {
  var env = plainEnv(o), plainFetch = env.fetch;
  env.fetch = function (url) {
    if (url !== FILE) { return plainFetch(url); }
    var answer = cfg.answers[Math.min(asked, cfg.answers.length - 1)];
    asked += 1;
    if (answer === "lost") { return Promise.reject(new TypeError("Failed to fetch")); }
    return Promise.resolve({ ok: true, json: function () { return Promise.resolve(JSON.parse(JSON.stringify(answer))); } });
  };
  return env;
};
(async function () {
  var e = await scenario("add twice", { mode: cfg.mode, extra: cfg.mode === "public" ? [cfg.ticker] : [] });
  var shown = [];
  async function add() {
    type(e, cfg.ticker); await settle();
    symBtns(e)[2].fire("click", {}); await settle();
    shown.push(e.ids["head-symbol"].textContent + ": " + e.ids["head-asof"].textContent);
  }
  await add();
  rmBtn(e, 2).fire("click", {}); await settle();
  await add();
  console.log(JSON.stringify({ shown: shown, asked: asked, chosen: chosen(e) }));
})().catch(function (err) { console.error(err && err.stack || err); process.exit(1); });
"""


def add_twice(tmp_path, mode, answers):
    """What the header shows after ZZQQ is added, and after it is taken off and added again."""
    (tmp_path / "answers.json").write_text(
        json.dumps({"mode": mode, "ticker": "ZZQQ", "answers": answers}), encoding="utf-8")
    (tmp_path / "page.js").write_text(PAGE, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "page.js"), str(tb.APP), str(tb.LAYOUT), str(tb.FOCUS),
                        str(tmp_path / "answers.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    got = json.loads(r.stdout)
    assert got["chosen"] == ["SPY", "QQQ", "ZZQQ"]
    return got


def server_answers(tmp_path, fail_first=()):
    """The local server's answers for ZZQQ: at once, and when it is ready to fetch again."""
    clock = tl.Clock()
    e = tl.Env(tmp_path, rec=tl.Rec(fail_first=fail_first), clock=clock)
    first = tl.ticker(e.client, "ZZQQ").json()
    clock.advance(61)                                    # past RETRY_AFTER
    return [first, tl.ticker(e.client, "ZZQQ").json()]


@needs_node
def test_a_good_ticker_file_is_asked_for_once(tmp_path):
    got = add_twice(tmp_path, "local", server_answers(tmp_path))
    assert got["shown"] == ["ZZQQ: as of 2026-12-07"] * 2
    assert got["asked"] == 1


@needs_node
def test_a_ticker_the_server_could_not_fetch_is_asked_for_again(tmp_path):
    answers = server_answers(tmp_path, fail_first={"ZZQQ"})
    assert [a["ok"] for a in answers] == [False, True]
    got = add_twice(tmp_path, "local", answers)
    assert got["shown"] == ["ZZQQ: no data", "ZZQQ: as of 2026-12-07"]
    assert got["asked"] == 2


# With ZZQQ failed beside SPY and QQQ: take SPY off while the second request for ZZQQ hangs, take QQQ
# off too, then let the answer arrive.
HANGS = PAGE.split("(async function () {", 1)[0] + r"""
(async function () {
  var e = await scenario("retry hangs", { mode: "local" }), plain = globalThis.fetch, release = null;
  var gate = new Promise(function (r) { release = r; });
  globalThis.fetch = function (url) {
    if (url !== FILE || asked === 0) { return plain(url); }
    return plain(url).then(function (r) { return gate.then(function () { return r; }); });
  };
  function now() {
    var seen = e.calls.compare[e.calls.compare.length - 1].tickers;
    return { head: e.ids["head-symbol"].textContent, drawn: seen, draws: e.calls.compare.length, asked: asked };
  }
  var out = {};
  type(e, cfg.ticker); await settle(); out.failed = now();
  rmBtn(e, 0).fire("click", {}); await settle(); out.first = now();
  rmBtn(e, 0).fire("click", {}); await settle(); out.second = now();
  out.before = e.ids["head-asof"].textContent;
  release(); await settle(); out.answered = now();
  out.after = e.ids["head-asof"].textContent;
  console.log(JSON.stringify(out));
})().catch(function (err) { console.error(err && err.stack || err); process.exit(1); });
"""


@needs_node
@pytest.mark.parametrize("comes_good", [True, False])
def test_a_failed_ticker_is_asked_for_again_without_holding_up_the_page(tmp_path, comes_good):
    bad, good = server_answers(tmp_path, fail_first={"ZZQQ"})
    (tmp_path / "answers.json").write_text(json.dumps(
        {"mode": "local", "ticker": "ZZQQ", "answers": [bad, good if comes_good else bad]}), encoding="utf-8")
    (tmp_path / "page.js").write_text(HANGS, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "page.js"), str(tb.APP), str(tb.LAYOUT), str(tb.FOCUS),
                        str(tmp_path / "answers.json")],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    got = json.loads(r.stdout)
    assert got["failed"]["drawn"] == ["SPY", "QQQ", "ZZQQ"] and got["failed"]["asked"] == 1
    # the chip is off, so the page is redrawn at once; the request that hangs is not sent a second time
    assert got["first"]["head"] == "QQQ" and got["first"]["drawn"] == ["QQQ", "ZZQQ"]
    assert got["second"]["head"] == "ZZQQ" and got["second"]["drawn"] == ["ZZQQ"]
    assert got["second"]["asked"] == 2 and got["before"] == "no data"
    # a good answer is drawn when it comes; a failed one changes nothing and asks for nothing
    assert got["answered"]["asked"] == 2
    assert got["after"] == ("as of 2026-12-07" if comes_good else "no data")
    assert got["answered"]["draws"] == got["second"]["draws"] + (1 if comes_good else 0)


@needs_node
def test_a_ticker_whose_request_was_lost_is_asked_for_again(tmp_path):
    good = {k: v for k, v in server_answers(tmp_path)[0].items() if k != "price"}
    good["mode"] = "public"
    got = add_twice(tmp_path, "public", ["lost", good])
    assert got["shown"] == ["ZZQQ: no data", "ZZQQ: as of 2026-12-07"]
    assert got["asked"] == 2
