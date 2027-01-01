"""The Screener's "Share of all company value": from the company values, through data/market.json, to
the digits the page prints. Offline; made-up companies. The node tests run when `node` is on PATH.
"""

import json
import random
import shutil
import subprocess
from datetime import date
from decimal import ROUND_HALF_DOWN, ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from build import market_payload

DATA = Path(__file__).resolve().parent.parent / "site" / "static" / "market_data.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

PRINT = r"""
globalThis.window = globalThis;
require("vm").runInThisContext(require("fs").readFileSync(process.argv[2], "utf8"));
var shares = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(shares.map(function (x) { return window.MarketData.text("weight", x); })));
"""


def stored(values, prices=None):
    """{ticker: share} of data/market.json for company values of whole dollars."""
    rows = [{"ticker": t, "name": t, "kind": "stock", "sector": "Energy"} for t in values]
    files = {t: {"ok": True, "as_of": "2026-12-04", "panels": {}} for t in values}
    sizes = {t: {"price": (prices or {}).get(t), "value": float(v)} for t, v in values.items()}
    market = market_payload(date(2026, 12, 4), rows, files, sizes, "public")
    at = market["fields"].index("weight")
    return {r[0]: r[at] for r in market["rows"]}


def printed(shares, tmp_path):
    script = tmp_path / "print.js"
    script.write_text(PRINT, encoding="utf-8")
    r = subprocess.run([NODE, str(script), str(DATA)], input=json.dumps(list(shares.values())),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return dict(zip(shares, json.loads(r.stdout)))


def right(text, value, total):
    """Whether the text is the exact share, rounded once to the digits that the text has."""
    share, digits = 100 * Fraction(value) / Fraction(total), len(text[:-1].partition(".")[2])
    exact = Decimal(share.numerator) / Decimal(share.denominator)
    step = Decimal(1).scaleb(-digits)
    return text in {f"{exact.quantize(step, rounding=way)}%" for way in (ROUND_HALF_UP, ROUND_HALF_DOWN)}


@needs_node
def test_a_share_just_under_a_border_is_not_pushed_over_it(tmp_path):
    values = {"AAA": 246, "REST": 1_000_000 - 246}          # 0.0246 percent
    text = printed(stored(values), tmp_path)["AAA"]
    assert right(text, 246, 1_000_000), text


@needs_node
def test_every_printed_share_is_rounded_once(tmp_path):
    rng = random.Random(3)
    values = {f"T{i}": int(10 ** rng.uniform(9, 12.6)) for i in range(500)}
    total, texts = sum(values.values()), printed(stored(values), tmp_path)
    assert [t for t, text in texts.items() if not right(text, values[t], total)] == []


@needs_node
def test_a_share_on_a_border_and_one_a_hair_below_it(tmp_path):
    for value, total in ((80_400_000, 321_600_000_000), (149_999_995, 10 ** 12)):   # 0.025 and 0.0149999995
        text = printed(stored({"AAA": value, "REST": total - value}), tmp_path)["AAA"]
        assert right(text, value, total), text


def test_the_stored_shares_keep_the_order_of_the_companies_and_of_the_sectors():
    total = 10 ** 12
    got = stored({"AAA": 141_000_000, "ZZZ": 149_000_000, "REST": total - 290_000_000})
    assert got["AAA"] < got["ZZZ"]
    got = stored({"A1": 148_000_000, "A2": 148_000_000, "B1": 290_000_000, "REST": total - 586_000_000})
    assert got["A1"] + got["A2"] > got["B1"]
    got = stored({"AAA": 12_340_000, "BBB": 12_334_000, "REST": 999_500_000 - 24_674_000})
    assert got["AAA"] > got["BBB"]


def test_a_stored_share_is_not_moved_onto_the_price():
    # the public-output check refuses a share that equals the stock's own last close
    got = stored({"AAA": 12_340_000, "REST": 999_500_000 - 12_340_000}, {"AAA": 1.234})
    assert got["AAA"] == 1.235
