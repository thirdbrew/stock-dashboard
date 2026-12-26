"""Tests for the Market and Screener views: the pure script (market_data.js), the drawing script
(market.js) with app.js against the fake page of tests/test_build.py, and the map's colours.

Offline; made-up names and random tables only. The node tests run when `node` is on PATH.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import test_build as tb
from build import MARKET_FIELDS
from core.data.universe import ETF_GROUPS, ETFS, SECTORS
from panels import radar

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "site" / "static"
DATA, VIEW = STATIC / "market_data.js", STATIC / "market.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

PAIRS = ["=" + ">", "-" + ">", "<" + "-"]          # built piecewise: this file never holds them
# words no text of the page shows, besides the ones the output check refuses
REFUSED = re.compile(r"\b(?:buy|sell|buying|selling|price target|signals?|opportunit\w+|winners?|losers?|cheap\w*|"
                     r"expensive|should)\b", re.I)


# ---- the scripts as text -----------------------------------------------------------------

@pytest.mark.parametrize("path", [DATA, VIEW], ids=lambda p: p.name)
def test_static_text_rules(path):
    raw = path.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("ascii")
    for token in PAIRS + ["http", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("]:
        assert token not in text, token
    assert not re.search(r"""["'`]/""", text), "a string starts with a slash"
    assert not REFUSED.search(text), REFUSED.search(text)
    assert not re.search(r"\\u2(?:19|b0|b1|5b|5c)", text, re.I), "an escaped arrow"


def test_the_pure_script_reads_no_page_and_no_storage():
    text = DATA.read_text(encoding="ascii")
    assert not re.search(r"\bdocument\b|\blocalStorage\b|\bfetch\b|addEventListener", text)


@needs_node
@pytest.mark.parametrize("path", [DATA, VIEW], ids=lambda p: p.name)
def test_syntax(path):
    r = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_the_template_has_the_views_and_loads_the_scripts():
    page = tb.render_page(tb.load_panels(), "public")
    for pid in ("view-switch", "view-tickers", "view-market", "view-screener", "market-detail", "market-tip"):
        assert page.count(f'id="{pid}"') == 1, pid
    assert page.index('src="static/market_data.js"') < page.index('src="static/market.js"') < page.index("<header")
    # everything of My tickers stands inside its own box, and the shared lines outside it
    start, end = page.index('id="view-tickers"'), page.index('id="view-market"')
    for part in ('id="ticker-head"', 'id="focus-card"', 'id="key-figures"', 'id="panel-tabs"'):
        assert start < page.index(part) < end, part
    assert start < page.rindex("data-panel=") < end
    for part in ('id="view-switch"', 'id="mode-banner"', 'id="warnings"'):
        assert page.index(part) < start, part
    assert page.index('id="status"') > end


def test_the_stylesheet_shows_one_view_at_a_time():
    css = tb.STYLE.read_text(encoding="utf-8")
    assert "#view-market, #view-screener { display: none; }" in css
    for name in ("market", "screener"):
        assert f':root[data-view="{name}"] :is(#view-tickers, #chosen, #settings-button, #settings)' in css
        assert f':root[data-view="{name}"] #view-{name}' in css
    assert ':root[data-view="tickers"] :is(#market-detail, #market-tip) { display: none; }' in css
    # a number field under 16 px makes the iPhone zoom; only the wide layout may go lower
    assert "font-size: 16px" in tb._css_rule(css, ".sc-input")
    phone = css[css.index("@media (max-width: 760px)"):]
    assert ".sc-input" not in phone and "env(safe-area-inset-bottom" in phone


def test_nothing_is_cut_off_on_a_narrow_screen_or_with_large_text():
    css = tb.STYLE.read_text(encoding="utf-8")
    assert "flex-wrap: wrap" in tb._css_rule(css, ".seg.fill") and "min-width: max-content" in tb._css_rule(css, ".seg.fill button")
    assert "text-size-adjust: 100%" in tb._css_rule(css, ".mk-box .hm")
    assert "overflow-wrap: anywhere" in tb._css_rule(css, ".md-who > *")
    narrow = css[css.index("@media (max-width: 1000px) {\n  /* four in a line"):]
    assert ".mk-funds { display: flex; flex-wrap: wrap;" in narrow


def test_no_number_field_sets_an_inputmode():
    text = VIEW.read_text(encoding="utf-8")
    assert 'input.type = "number"' in text and "inputmode" not in text.lower()


# ---- the map's colours -------------------------------------------------------------------

STEPS = ["d3", "d2", "d1", "0", "u1", "u2", "u3"]


def colours(theme):
    css = tb.STYLE.read_text(encoding="utf-8")
    values = tb._declared(tb._css_rule(css, ":root" if theme == "light" else ':root[data-theme="dark"]'))
    return {k[5:]: v for k, v in values.items() if k.startswith("--hm-")}


def linear(colour):
    out = []
    for i in (1, 3, 5):
        c = int(colour[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return out


def contrast(a, b):
    la, lb = (0.2126 * r + 0.7152 * g + 0.0722 * b_ for r, g, b_ in (linear(a), linear(b)))
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


# Machado, Oliveira and Fernandes (2009), severity 1: how the two red-green blindnesses see a colour
BLIND = {"protan": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
         "deutan": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881))}


def oklab(rgb):
    r, g, b = rgb
    p, m, s = (max(0.0, x) ** (1 / 3) for x in (
        0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b, 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
        0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b))
    return (0.2104542553 * p + 0.7936177850 * m - 0.0040720468 * s, 1.9779984951 * p - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * p + 0.7827717662 * m - 0.8086757660 * s)


def apart(a, b, kind=None):
    """The distance of two colours in OKLab times 100, as seen with the given red-green blindness."""
    def seen(colour):
        rgb = linear(colour)
        if kind:
            rgb = [min(1.0, max(0.0, sum(k * c for k, c in zip(row, rgb)))) for row in BLIND[kind]]
        return oklab(rgb)
    return 100 * sum((x - y) ** 2 for x, y in zip(seen(a), seen(b))) ** 0.5


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_on_every_step_has_a_contrast_of_4_5(theme):
    c = colours(theme)
    css = tb.STYLE.read_text(encoding="utf-8")
    assert "color: var(--hm-ink);" in tb._css_rule(css, ".hm")
    for step in STEPS:
        strong = step in ("d3", "u3")
        if step != "0":
            rule = tb._css_rule(css, f".hm-{step}")
            assert f"background: var(--hm-{step})" in rule and ("var(--hm-ink3)" in rule) == strong
        assert contrast(c["ink3" if strong else "ink"], c[step]) >= 4.5, step


def test_a_tile_without_a_figure_has_an_outline_and_a_hatch():
    css = tb.STYLE.read_text(encoding="utf-8")
    rule = tb._css_rule(css, ".hm-na")
    assert "repeating-linear-gradient" in rule and "box-shadow: inset" in rule and "color: var(--text)" in rule
    for block in (":root", ':root[data-theme="dark"]'):
        c = tb._declared(tb._css_rule(css, block))
        assert contrast(c["--text"], c["--card"]) >= 4.5 and contrast(c["--text"], c["--border"]) >= 4.5
        assert contrast(c["--muted"], c["--card"]) >= 3                    # the outline can be seen


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_red_green_blind_reader_can_tell_every_fall_from_every_rise(theme):
    c = colours(theme)
    for fall in ("d1", "d2", "d3"):
        for rise in ("u1", "u2", "u3"):
            for kind in BLIND:
                assert apart(c[fall], c[rise], kind) >= 8, (fall, rise, kind)
            assert apart(c[fall], c[rise]) >= 15, (fall, rise)
    # inside an arm the lightness runs one way, and no two neighbours look the same
    for arm in (("d1", "d2", "d3"), ("u1", "u2", "u3")):
        light = [oklab(linear(c[s]))[0] for s in arm]
        steps = [b - a for a, b in zip(light, light[1:])]
        assert all(s > 0.05 for s in steps) if theme == "dark" else all(s < -0.05 for s in steps)
        assert apart(c["0"], c[arm[0]]) >= 7


# ---- the pure script -----------------------------------------------------------------------

PURE = (Path(__file__).resolve().parent / "market_pure.js").read_text(encoding="utf-8")
VIEWS = (Path(__file__).resolve().parent / "market_views.js").read_text(encoding="utf-8")


SORTED = r"""
"use strict";
globalThis.window = globalThis;
require("vm").runInThisContext(require("fs").readFileSync(process.argv[2], "utf8"));
var M = window.MarketData, key = process.argv[3], rows = JSON.parse(process.argv[4]);
console.log(JSON.stringify([false, true].map(function (down) {
  return M.sortRows(rows, { key: key, down: down }).map(function (r) { return M.cellText(key, r); });
})));
"""


def column(tmp_path, key, values):
    """One text column of the Screener's table as the page writes it, sorted A to Z and Z to A."""
    (tmp_path / "sorted.js").write_text(SORTED, encoding="utf-8")
    rows = [{"ticker": f"T{i}", "kind": "stock", key: v} for i, v in enumerate(values)]
    r = subprocess.run([NODE, str(tmp_path / "sorted.js"), str(DATA), key, json.dumps(rows)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@needs_node
@pytest.mark.parametrize("key, values, last", [
    ("name", ["Zebra Works", None, "Orchard Co", "Alpha Co", "Inlet Fund"], "n/a"),
    ("group", ["Utilities", "Energy", None, "Materials", "World funds", "Financials"], "Sector not known"),
])
def test_a_text_column_is_sorted_with_the_empty_ones_last(tmp_path, key, values, last):
    words = sorted(v for v in values if v)
    assert column(tmp_path, key, values) == [words + [last], words[::-1] + [last]]


@needs_node
def test_names_are_sorted_a_to_z_whatever_their_capitals(tmp_path):
    words = ["Alpha Co", "iShelf Bond Fund", "iShelf Gold Fund", "Orchard Co", "Quill Co", "QVX Labs", "Zebra Works"]
    assert column(tmp_path, "name", sorted(words)) == [words, words[::-1]]


@needs_node
def test_sectors_are_sorted_by_the_short_names_the_table_shows(tmp_path):
    words = ["Energy", "Industrials", "Materials", "Real estate", "Technology", "Utilities"]
    stored = ["Energy", "Industrials", "Information Technology", "Materials", "Real Estate", "Utilities"]
    assert column(tmp_path, "group", stored) == [words, words[::-1]]


@needs_node
def test_the_pure_script(tmp_path):
    (tmp_path / "pure.js").write_text(PURE, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "pure.js"), str(DATA), json.dumps(list(MARKET_FIELDS)),
                        json.dumps(sorted(SECTORS)), json.dumps(sorted(set(ETF_GROUPS.values()))),
                        json.dumps([t for t, _ in ETFS]), str(tb.LAYOUT)],
                       capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr + r.stdout
    for name in ("figures", "steps", "treemap", "map", "read", "market", "screen", "sort", "presets", "saved"):
        assert f"OK {name}" in r.stdout, name
    assert "DONE" in r.stdout


# ---- the views on the fake page of test_build -------------------------------------------------

@needs_node
def test_the_views_against_a_fake_page(tmp_path):
    page = tb.HARNESS.split("(async function () {", 1)[0]          # the fake page, without its own scenarios
    assert "async function scenario(" in page
    (tmp_path / "views.js").write_text(page + VIEWS, encoding="utf-8")
    lines = {"local": radar.NO_LIST, "none": radar.LIST_FAILED}
    r = subprocess.run([NODE, str(tmp_path / "views.js"), str(tb.APP), str(tb.LAYOUT), str(tb.FOCUS), str(DATA), str(VIEW),
                        json.dumps(list(MARKET_FIELDS)), json.dumps(lines)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=tmp_path)
    assert r.returncode == 0, r.stderr[-3000:] + r.stdout[-500:]
    for name in ("switch", "address", "lead", "failing", "market", "detail", "screener"):
        assert f"OK {name}" in r.stdout, name
    assert "DONE" in r.stdout
    shown = json.loads(re.search(r"^WORDS (.*)$", r.stdout, re.M).group(1))
    text = "\n".join(shown)
    assert len(text) > 5000 and not REFUSED.search(text), REFUSED.search(text)
    assert not re.search("[\u2190-\u21ff\u2b00-\u2b11\u25b2-\u25bf]", text)


LAYOUT_VIEWS = r"""
"use strict";
globalThis.window = {};
require("vm").runInThisContext(require("fs").readFileSync(process.argv[2], "utf8"));
var f = window.Layout.viewFor, out = [["#market", null], ["#screener", "market"], ["#tickers", "market"], ["", "market"], ["#", "screener"], ["#nope", "market"],
  ["#nope", "nope"], [null, null], [undefined, 5], [7, "market"], ["#Market", null], ["#constructor", "toString"]].map(function (c) { return f(c[0], c[1]); });
console.log(JSON.stringify([out, window.Layout.VIEWS]));
"""


@needs_node
def test_the_view_an_address_and_a_saved_value_ask_for(tmp_path):
    (tmp_path / "views.js").write_text(LAYOUT_VIEWS, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "views.js"), str(tb.LAYOUT)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out, views = json.loads(r.stdout)
    assert out == ["market", "screener", "tickers", "market", "screener", "market", "tickers", "tickers", "tickers",
                   "market", "tickers", "tickers"]
    assert views == [["tickers", "My tickers"], ["market", "Market"], ["screener", "Screener"]]
