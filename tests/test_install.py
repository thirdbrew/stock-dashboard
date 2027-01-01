"""Tests for the installable public site: the manifest, the three icons and the script that draws
them, and the service worker (checked as text and run against a fake worker scope under node).

Offline: made-up tickers and fake fetchers only (the built site comes from tests/test_build.py).
"""

import importlib.util
import json
import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

import test_build as tb

REPO = Path(__file__).resolve().parent.parent
ROOT_DIR = REPO / "site" / "root"
ICON_DIR = REPO / "site" / "static" / "icons"
MANIFEST = ROOT_DIR / "manifest.webmanifest"
WORKER = ROOT_DIR / "sw.js"
SCRIPT = REPO / "scripts" / "make_icons.py"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

SIGNATURE = b"\x89PNG\r\n\x1a\n"
ICONS = {"icon-192.png": 192, "icon-512.png": 512, "apple-touch-icon.png": 180}
SHELL = ["./", "index.html", "static/style.css", "static/layout.js", "static/app.js",
         "static/focus_chart.js", "static/market_data.js", "static/market.js", "static/motion.js",
         "manifest.webmanifest", "static/icons/icon-192.png",
         "static/icons/icon-512.png"]


def load_script():
    spec = importlib.util.spec_from_file_location("make_icons_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def chunks(data: bytes):
    """The chunks of a PNG as (type, data), each CRC checked."""
    assert data[:8] == SIGNATURE
    pos, out = 8, []
    while pos < len(data):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]
        crc = struct.unpack(">I", data[pos + 8 + size:pos + 12 + size])[0]
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, kind
        out.append((kind, body))
        pos += 12 + size
    assert pos == len(data)
    return out


# ---- the manifest ----------------------------------------------------------------------

def test_manifest_has_exactly_the_expected_fields():
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert list(m) == ["name", "short_name", "start_url", "scope", "display", "background_color",
                       "theme_color", "icons"]
    assert m["name"] == "Stock dashboard" and m["short_name"] == "Stocks"
    assert m["start_url"] == "." and m["scope"] == "." and m["display"] == "standalone"
    assert m["background_color"] == "#0f1217" and m["theme_color"] == "#0f1217"
    assert m["icons"] == [
        {"src": "static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": "static/icons/icon-512.png", "sizes": "512x512", "type": "image/png",
         "purpose": "maskable"}]


# ---- the icons -------------------------------------------------------------------------

@pytest.mark.parametrize("name,side", sorted(ICONS.items()))
def test_each_icon_is_a_small_rgba_png_of_its_size(name, side):
    data = (ICON_DIR / name).read_bytes()
    assert data.startswith(SIGNATURE) and len(data) < 60000
    parts = chunks(data)
    assert [k for k, _ in parts] == [b"IHDR", b"IDAT", b"IEND"]       # no time stamp, no text
    width, height, depth, colour, comp, filt, interlace = struct.unpack(">IIBBBBB", parts[0][1])
    assert (width, height, depth, colour, comp, filt, interlace) == (side, side, 8, 6, 0, 0, 0)
    raw = zlib.decompress(parts[1][1])
    assert len(raw) == side * (1 + 4 * side)
    assert all(raw[row * (1 + 4 * side)] == 0 for row in range(side))      # filter type 0 on every row


@pytest.mark.parametrize("name,side", sorted(ICONS.items()))
def test_each_icon_keeps_to_the_middle_eighty_percent(name, side):
    """Outside the middle 80% every pixel is the plain background: nothing a phone may crop."""
    raw = zlib.decompress(chunks((ICON_DIR / name).read_bytes())[1][1])
    stride = 1 + 4 * side
    edge = round(side * 0.1)
    for y in range(side):
        row = raw[y * stride + 1:(y + 1) * stride]
        for x in range(side):
            if edge <= x < side - edge and edge <= y < side - edge:
                continue
            assert row[4 * x:4 * x + 4] == bytes([15, 18, 23, 255]), (name, x, y)


def header_and_pixels(data: bytes):
    """The 13 bytes of IHDR and the decompressed pixel data of a PNG. Not the file bytes: another
    machine's zlib may compress the same pixels to different bytes."""
    parts = chunks(data)
    return parts[0][1], zlib.decompress(b"".join(body for kind, body in parts if kind == b"IDAT"))


def test_the_generator_writes_the_committed_pixels_every_time(tmp_path):
    module = load_script()
    for run in ("one", "two"):
        out = tmp_path / run
        assert module.main(["--out", str(out)]) == 0
        assert sorted(p.name for p in out.iterdir()) == sorted(ICONS)
        for name in ICONS:
            fresh, committed = (out / name).read_bytes(), (ICON_DIR / name).read_bytes()
            assert fresh.startswith(SIGNATURE) and len(fresh) < 60000, (run, name)
            ihdr, pixels = header_and_pixels(fresh)
            assert len(ihdr) == 13
            assert (ihdr, pixels) == header_and_pixels(committed), (run, name)


def test_the_generator_uses_the_standard_library_only():
    text = SCRIPT.read_text(encoding="utf-8")
    imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
    assert imports <= {"argparse", "math", "struct", "sys", "zlib", "pathlib", "__future__"}, imports


# ---- the service worker, as text -------------------------------------------------------

def worker_text() -> str:
    return WORKER.read_text(encoding="utf-8")


def shell_of(text: str) -> list[str]:
    body = re.search(r"var SHELL = \[(.*?)\];", text, re.S).group(1)
    return re.findall(r'"([^"]*)"', body)


@needs_node
def test_worker_syntax():
    r = subprocess.run([NODE, "--check", str(WORKER)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_worker_text_rules():
    text = worker_text()
    text.encode("ascii")
    for pair in ("=" + ">", "-" + ">", "<" + "-"):         # built piecewise: this file never holds them
        assert pair not in text, pair
    assert not re.search(r"""["']/""", text), "no string may start with a slash"
    assert "http" not in text
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(", text)
    assert not re.search(r"\b(buy|sell|buying|selling)\b", text, re.I)
    assert not any(a in text for a in "↑↓▲▼⬆⬇")


def test_worker_names_its_cache_and_its_shell():
    text = worker_text()
    assert 'var CACHE = "stockdash-shell-v3";' in text
    assert shell_of(text) == SHELL


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    code, out, _, _ = tb.go(tmp_path_factory.mktemp("install"))
    assert code == 0
    return out


def test_every_shell_entry_and_manifest_icon_is_a_file_of_a_built_public_site(built):
    for entry in shell_of(worker_text()):
        if entry != "./":
            assert (built / entry).is_file(), entry
    for icon in json.loads(MANIFEST.read_text(encoding="utf-8"))["icons"]:
        assert (built / icon["src"]).is_file(), icon["src"]
    for name in ICONS:
        assert (built / "static" / "icons" / name).read_bytes() == (ICON_DIR / name).read_bytes()


# ---- the service worker, run against a fake worker scope -------------------------------

HARNESS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[2], "utf8");
const SHELL = JSON.parse(process.argv[3]);
const CACHE = process.argv[4];
const SCOPE = "https://example.test/site/";

function eq(a, b, what) {
  if (JSON.stringify(a) !== JSON.stringify(b)) { throw new Error(what + ": got " + JSON.stringify(a) + " wanted " + JSON.stringify(b)); }
}
function settle() {
  var p = Promise.resolve();
  for (var i = 0; i < 12; i++) { p = p.then(function () { return new Promise(function (r) { setImmediate(r); }); }); }
  return p;
}
function absolute(u) { return typeof u === "string" ? new URL(u, SCOPE).href : u.url; }

function Reply(label, ok) { this.label = label; this.ok = ok; this.copyOf = null; }
Reply.prototype.clone = function () { var c = new Reply(this.label, this.ok); c.copyOf = this; return c; };

function makeCaches(start, order, failAdd, failPut) {
  var store = {}, log = { addAll: [], put: [], deleted: [] };
  Object.keys(start || {}).forEach(function (n) { store[n] = Object.assign({}, start[n]); });
  function cacheObject(name) {
    return {
      addAll: function (list) {
        if (failAdd) { return Promise.reject(new Error("addAll failed")); }
        order.push("addAll"); log.addAll.push({ name: name, list: list.slice() }); return Promise.resolve();
      },
      put: function (request, reply) {
        if (failPut) { return Promise.reject(new Error("put failed")); }
        // the write finishes a moment later, so a worker that stops waiting early loses the copy
        return new Promise(function (resolve) {
          setImmediate(function () { log.put.push({ name: name, url: absolute(request), reply: reply }); store[name][absolute(request)] = reply; resolve(); });
        });
      },
      match: function (request) { return Promise.resolve(store[name][absolute(request)]); }
    };
  }
  return {
    store: store, log: log,
    open: function (name) { store[name] = store[name] || {}; return Promise.resolve(cacheObject(name)); },
    keys: function () { return Promise.resolve(Object.keys(store)); },
    delete: function (name) { var had = name in store; delete store[name]; log.deleted.push(name); order.push("delete"); return Promise.resolve(had); },
    match: function (request) {
      var hit;
      Object.keys(store).forEach(function (n) { if (hit === undefined && store[n][absolute(request)] !== undefined) { hit = store[n][absolute(request)]; } });
      return Promise.resolve(hit);
    }
  };
}

function load(o) {
  o = o || {};
  var handlers = {}, registered = [], order = [];
  var caches = makeCaches(o.caches, order, o.failAdd, o.failPut);
  var reply = o.reply || new Reply("network", true);
  var net = { calls: [], reply: reply };
  var self = {
    registration: { scope: SCOPE },
    addEventListener: function (type, fn) { registered.push(type); handlers[type] = fn; },
    skipWaiting: function () { order.push("skipWaiting"); return Promise.resolve(); },
    clients: { claim: function () { order.push("claim"); return Promise.resolve(); } }
  };
  function fetchFn(request) {
    net.calls.push(request);
    return o.offline ? Promise.reject(new TypeError("offline")) : Promise.resolve(reply);
  }
  var context = vm.createContext({ self: self, caches: caches, fetch: fetchFn, console: console });
  vm.runInContext(source, context, { filename: "sw.js" });
  return { handlers: handlers, registered: registered, order: order, caches: caches, net: net };
}

function fetchEvent(method, url, mode) {
  var ev = { request: { method: method, url: url, mode: mode || "no-cors" }, answered: false, answer: null, waits: [] };
  ev.respondWith = function (p) { ev.answered = true; ev.answer = p; };
  ev.waitUntil = function (p) { ev.waits.push(p); };
  return ev;
}
function lifeEvent() {
  var ev = { waits: [] };
  ev.waitUntil = function (p) { ev.waits.push(p); };
  return ev;
}
async function rejects(promise) {
  try { await promise; } catch (err) { return true; }
  return false;
}

(async function () {
  var asset = SCOPE + "static/app.js";

  // the worker listens to install, activate and fetch, once each
  var w = load();
  eq(w.registered.slice().sort(), ["activate", "fetch", "install"], "listeners");
  console.log("OK listeners");

  // what it leaves to the browser: data files, other origins, other methods, other paths
  [["GET", SCOPE + "data/index.json"], ["GET", SCOPE + "data/tickers/AAA.json"], ["GET", SCOPE + "data/index.json?x=1"],
   ["GET", "https://other.test/site/static/app.js"], ["POST", asset], ["GET", "https://example.test/static/app.js"],
   ["GET", "https://example.test/site-other/static/app.js"]].forEach(function (c) {
    var ev = fetchEvent(c[0], c[1]);
    w.handlers.fetch(ev);
    eq(ev.answered, false, "not handled: " + c[0] + " " + c[1]);
  });
  eq(w.net.calls.length, 0, "no network call for what it leaves alone"); eq(w.caches.log.put.length, 0, "and nothing cached");
  console.log("OK not handled");

  // online: the network's own answer, and a copy (a clone) in the cache
  w = load();
  var ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  eq(ev.answered, true, "handled");
  var got = await ev.answer;
  if (got !== w.net.reply) { throw new Error("the page must get the network reply itself"); }
  await settle();
  eq(w.caches.log.put.length, 1, "one copy put"); eq(w.caches.log.put[0].name, CACHE, "in the named cache"); eq(w.caches.log.put[0].url, asset, "under the request's address");
  var copy = w.caches.store[CACHE][asset];
  if (copy === undefined || copy === got || copy.copyOf !== got) { throw new Error("the cached value must be a clone of the network reply"); }
  console.log("OK online");

  // a reply that is not ok is passed on and not cached
  w = load({ reply: new Reply("missing", false) });
  ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  got = await ev.answer; await settle();
  if (got !== w.net.reply) { throw new Error("a not-ok reply is still the reply"); }
  eq(w.caches.log.put.length, 0, "nothing cached for a not-ok reply");
  console.log("OK not ok");

  // network failing: the cached copy
  var cached = new Reply("cached", true), index = new Reply("index", true);
  w = load({ offline: true, caches: { [CACHE]: { [asset]: cached, [SCOPE + "index.html"]: index } } });
  ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  if ((await ev.answer) !== cached) { throw new Error("the cached copy must answer when the network fails"); }
  console.log("OK offline cached");

  // a navigation with nothing cached for it gets the cached index page; one that is cached gets its own
  w = load({ offline: true, caches: { [CACHE]: { [SCOPE + "index.html"]: index } } });
  ev = fetchEvent("GET", SCOPE, "navigate");
  w.handlers.fetch(ev);
  if ((await ev.answer) !== index) { throw new Error("the cached index.html must answer a navigation"); }
  ev = fetchEvent("GET", SCOPE + "?utm=1", "navigate");
  w.handlers.fetch(ev);
  if ((await ev.answer) !== index) { throw new Error("a navigation with a query still gets index.html"); }
  var home = new Reply("home", true);
  w = load({ offline: true, caches: { [CACHE]: { [SCOPE]: home, [SCOPE + "index.html"]: index } } });
  ev = fetchEvent("GET", SCOPE, "navigate");
  w.handlers.fetch(ev);
  if ((await ev.answer) !== home) { throw new Error("a cached navigation target answers as itself"); }
  console.log("OK offline navigation");

  // a plain request with nothing cached is not given the index page
  w = load({ offline: true, caches: { [CACHE]: { [SCOPE + "index.html"]: index } } });
  ev = fetchEvent("GET", SCOPE + "static/other.js");
  w.handlers.fetch(ev);
  eq(await rejects(ev.answer), true, "no cached copy and no network: the request fails");
  console.log("OK offline nothing");

  // install: addAll with the shell, then skipWaiting
  w = load();
  var life = lifeEvent();
  w.handlers.install(life);
  eq(life.waits.length >= 1, true, "install waits");
  await Promise.all(life.waits);
  eq(w.caches.log.addAll, [{ name: CACHE, list: SHELL }], "addAll gets the shell");
  eq(w.order, ["addAll", "skipWaiting"], "then skipWaiting");
  w = load({ failAdd: true });
  life = lifeEvent();
  w.handlers.install(life);
  eq(await rejects(Promise.all(life.waits)), true, "a shell that cannot be cached fails the install");
  eq(w.order, [], "and the worker does not take over");
  console.log("OK install");

  // activate: old shell caches go, the current one and a foreign one stay, then clients.claim
  w = load({ caches: { "stockdash-shell-v0": {}, [CACHE]: {}, other: {} } });
  life = lifeEvent();
  w.handlers.activate(life);
  eq(life.waits.length >= 1, true, "activate waits");
  await Promise.all(life.waits);
  eq(w.caches.log.deleted, ["stockdash-shell-v0"], "only the old shell cache is deleted");
  eq(Object.keys(w.caches.store).sort(), [CACHE, "other"].sort(), "the rest stay");
  eq(w.order, ["delete", "claim"], "then the clients are claimed");
  console.log("OK activate");

  // the copy put into the cache is kept alive with waitUntil
  w = load();
  ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  got = await ev.answer;
  if (got !== w.net.reply) { throw new Error("the page still gets the network reply itself"); }
  eq(ev.waits.length, 1, "waitUntil is called once for an online request");
  eq(w.caches.log.put.length, 0, "the write is still under way when the page has its answer");
  await Promise.all(ev.waits);
  eq(w.caches.log.put.length, 1, "after the promise settles one copy is put"); eq(w.caches.log.put[0].name, CACHE, "in the named cache");
  copy = w.caches.store[CACHE][asset];
  if (copy === undefined || copy === got || copy.copyOf !== got) { throw new Error("the cache holds a clone of the network reply"); }
  w = load({ reply: new Reply("missing", false) });
  ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  got = await ev.answer; await settle();
  eq(ev.waits.length, 0, "nothing is kept alive for a not-ok reply"); eq(w.caches.log.put.length, 0, "and no put");
  if (got !== w.net.reply) { throw new Error("a not-ok reply is still the reply"); }
  w = load({ failPut: true });
  ev = fetchEvent("GET", asset);
  w.handlers.fetch(ev);
  eq(await rejects(ev.answer), false, "a failing put does not reject the answer");
  eq(ev.waits.length, 1, "the write was still kept alive");
  eq(await rejects(Promise.all(ev.waits)), false, "and the kept-alive promise does not reject either");
  if ((await ev.answer) !== w.net.reply) { throw new Error("the page gets the network reply even when the write fails"); }
  console.log("OK keep alive");
  console.log("DONE");
})().catch(function (err) { console.error("FAIL " + (err && err.stack || err)); process.exit(1); });
"""


@needs_node
def test_worker_behaviour_against_a_fake_scope(tmp_path):
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "harness.js"), str(WORKER),
                        json.dumps(shell_of(worker_text())), "stockdash-shell-v3"],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    for name in ("listeners", "not handled", "online", "not ok", "offline cached",
                 "offline navigation", "offline nothing", "install", "activate", "keep alive"):
        assert f"OK {name}" in r.stdout, r.stdout
    assert "DONE" in r.stdout
