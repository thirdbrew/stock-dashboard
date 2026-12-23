"""Tests for data/market.json: the list-wide table, the company sizes behind it, and the guard on
the file. Offline; made-up names only (the built site comes from tests/test_build.py).
"""

import json
from datetime import date

import pytest

import build as build_mod
import test_build as tb
from build import MARKET_FIELDS, check_public_output, company_sizes, market_payload
from core.data.cache import write_json

AS_OF = date(2026, 12, 4)
FIELDS = ["ticker", "kind", "group", "weight", "d1", "d5", "m1", "m3", "m12", "z", "outside", "vol",
          "beta", "fall", "yield", "vs200", "trend", "fv", "fv_conf", "fv_range", "high", "low", "earnings", "dtc"]


def stock(ticker, sector="Energy"):
    return {"ticker": ticker, "name": ticker + " Co", "kind": "stock", "sector": sector}


def fund(ticker="SPY"):
    return {"ticker": ticker, "name": ticker + " Fund", "kind": "etf", "sector": ""}


def ticker_file(as_of="2026-12-04", ok=True, **over):
    panels = {
        "radar": {"move": {"ret": 0.0123456789, "z": 2.0512, "outside": 95}, "prev": None,
                  "rise": {"ret": -0.02, "z": -0.7, "outside": 0},
                  "extreme": {"high": True, "low": False, "high_sessions": 9, "low_sessions": 0, "sessions": 800},
                  "earnings": {"date": "2026-12-10", "weekdays": 4, "typical": None},
                  "ex_dividend": None, "short_top_tenth": False, "conditions": []},
        "compare": {"ret_1m": 0.01, "ret_3m": 0.02, "ret_12m": -0.3, "vol_1y": 0.25, "beta": 1.1,
                    "max_drawdown": -0.4, "yield": 0.031, "expense_ratio_pct": None, "total_assets": None},
        "trend": {"vs_200d": 0.05, "mom_12_1": 0.1, "trend_r2": 0.5, "state": "rising"},
        "fair_value": {"vs_base": -20.0, "confidence": "high", "verdict": "UNDERVALUED"},
        "positioning": {"status": "ok", "dtc": 3.5, "percentile": 42.5},
    }
    panels.update(over)
    return {"ok": ok, "as_of": as_of, "panels": panels}


def rows_of(market):
    return {r[0]: dict(zip(market["fields"], r)) for r in market["rows"]}


SIZES = {"AAA": {"price": 10.0, "value": 3e9}, "BBB": {"price": 20.0, "value": 1e9},
         "CCC": {"price": 30.0, "value": None}, "SPY": {"price": 700.0, "value": None}}


# ---- the payload -------------------------------------------------------------------------

def test_every_figure_is_the_one_of_its_block():
    market = market_payload(AS_OF, [stock("AAA")], {"AAA": ticker_file()}, SIZES, "public")
    assert list(market) == ["as_of", "left_out", "fields", "rows"]
    assert market["fields"] == FIELDS == list(MARKET_FIELDS) and market["as_of"] == "2026-12-04"
    assert rows_of(market)["AAA"] == {
        "ticker": "AAA", "kind": "stock", "group": "Energy", "weight": 100.0, "d1": 0.0123456789, "d5": -0.02,
        "m1": 0.01, "m3": 0.02, "m12": -0.3, "z": 2.0512, "outside": 95, "vol": 0.25, "beta": 1.1,
        "fall": -0.4, "yield": 0.031, "vs200": 0.05, "trend": "rising", "fv": -0.2, "fv_conf": "high", "fv_range": "below",
        "high": True, "low": False, "earnings": "2026-12-10", "dtc": 42.5}


def test_weight_is_the_share_of_the_stocks_summed_value_and_funds_have_none():
    files = {t: ticker_file() for t in ("AAA", "BBB", "CCC", "SPY")}
    files["SPY"]["panels"]["compare"]["total_assets"] = 7.5e11
    market = market_payload(AS_OF, [fund(), stock("AAA"), stock("BBB"), stock("CCC")], files, SIZES, "public")
    got = rows_of(market)
    assert [r[0] for r in market["rows"]] == ["SPY", "AAA", "BBB", "CCC"]       # the order of the list
    assert {t: r["weight"] for t, r in got.items()} == {"SPY": None, "AAA": 75.0, "BBB": 25.0, "CCC": None}
    assert got["SPY"]["group"] == "Broad US funds" and got["SPY"]["kind"] == "etf"


def test_names_that_failed_lag_or_have_no_file_are_left_out_and_named():
    files = {"AAA": ticker_file(), "BBB": ticker_file(as_of="2026-12-03"), "CCC": ticker_file(ok=False)}
    market = market_payload(AS_OF, [stock(t) for t in ("AAA", "BBB", "CCC", "DDD")], files, SIZES, "public")
    assert [r[0] for r in market["rows"]] == ["AAA"] and market["left_out"] == ["BBB", "CCC", "DDD"]
    assert rows_of(market)["AAA"]["weight"] == 100.0            # of the names listed, not of those left out


def test_dollar_figures_exist_in_local_mode_only_and_only_under_local():
    files = {t: ticker_file() for t in ("AAA", "CCC", "SPY")}
    files["SPY"]["panels"]["compare"]["total_assets"] = 7.5e11
    rows = [fund(), stock("CCC"), stock("AAA")]
    public = market_payload(AS_OF, rows, files, SIZES, "public")
    local = market_payload(AS_OF, rows, files, SIZES, "local")
    assert "local" not in public and "price" not in json.dumps(public)
    assert local.pop("local") == {"price": [700.0, 30.0, 10.0], "value": [7.5e11, None, 3e9]}
    assert local == public


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "x", True])
def test_a_missing_or_non_finite_value_is_null(bad):
    over = {"radar": {"move": {"ret": bad, "z": bad, "outside": 7}, "rise": {"ret": bad}, "extreme": None, "earnings": None},
            "compare": {k: bad for k in ("ret_1m", "ret_3m", "ret_12m", "vol_1y", "beta", "max_drawdown", "yield")},
            "trend": {"vs_200d": bad, "state": "n/a"}, "fair_value": {"vs_base": bad, "confidence": "low"},
            "positioning": {"percentile": bad}}
    row = rows_of(market_payload(AS_OF, [stock("AAA", "")], {"AAA": ticker_file(**over)}, {}, "public"))["AAA"]
    assert {k for k, v in row.items() if v is not None} == {"ticker", "kind"}
    json.dumps(row, allow_nan=False)


@pytest.mark.parametrize("bad", [None, "x", 5, []])
def test_a_block_that_is_missing_or_malformed_gives_nulls(bad):
    names = ("radar", "compare", "trend", "fair_value", "positioning")
    for payload in (ticker_file(**{n: bad for n in names}), {"ok": True, "as_of": "2026-12-04", "panels": bad}):
        row = rows_of(market_payload(AS_OF, [stock("AAA")], {"AAA": payload}, {}, "local"))["AAA"]
        assert {k for k, v in row.items() if v is not None} == {"ticker", "kind", "group"}


def test_with_too_short_a_history_high_and_low_are_unknown_not_no():
    short = {"high": False, "low": False, "high_sessions": 0, "low_sessions": 0, "sessions": 0}
    payload = ticker_file()
    payload["panels"]["radar"]["extreme"] = short
    row = rows_of(market_payload(AS_OF, [stock("AAA")], {"AAA": payload}, {}, "public"))["AAA"]
    assert row["high"] is None and row["low"] is None


def test_the_model_range_is_the_fair_value_tabs_own_answer():
    from core.metrics import fair_value as fv
    answers = {fv.V_UNDER: "below", fv.V_INSIDE: "inside", fv.V_OVER: "above", fv.V_NEGATIVE: None, fv.V_NO_DATA: None,
               fv.V_NOT_APPLICABLE: None, fv.V_NA: None, None: None, 5: None}
    for verdict, want in answers.items():
        payload = ticker_file(fair_value={"vs_base": -20.0, "confidence": "high", "verdict": verdict})
        row = rows_of(market_payload(AS_OF, [stock("AAA")], {"AAA": payload}, {}, "public"))["AAA"]
        assert row["fv_range"] == want, verdict


def test_an_earnings_date_that_is_not_after_the_as_of_is_null():
    for day, want in (("2026-12-04", None), ("2026-12-05", "2026-12-05"), ("soon", None), (5, None)):
        payload = ticker_file()
        payload["panels"]["radar"]["earnings"] = {"date": day}
        row = rows_of(market_payload(AS_OF, [stock("AAA")], {"AAA": payload}, {}, "public"))["AAA"]
        assert row["earnings"] == want, day


def test_without_an_as_of_or_names_it_is_the_empty_shape():
    empty = {"as_of": None, "left_out": [], "fields": FIELDS, "rows": []}
    assert market_payload(None, [stock("AAA")], {"AAA": ticker_file()}, SIZES, "public") == empty
    assert market_payload(AS_OF, [], {}, {}, "local") == {
        **empty, "as_of": "2026-12-04", "local": {"price": [], "value": []}}


def test_a_minus_zero_is_a_zero():
    payload = ticker_file()
    payload["panels"]["compare"]["ret_1m"] = -0.0
    text = json.dumps(market_payload(AS_OF, [stock("AAA")], {"AAA": payload}, {}, "public"))
    assert "-0.0," not in text


# ---- the company sizes -------------------------------------------------------------------

def size(tmp_path, record, price=10.0, row=None):
    if record is not None:
        write_json(tmp_path / "fundamentals" / "AAA.json", {"ticker": "AAA", **record})
    row = row or stock("AAA")
    return company_sizes([row], {"AAA": price} if price is not None else {}, tmp_path)["AAA"]


def test_the_share_count_is_that_of_all_classes_then_the_next_best(tmp_path):
    base = {"shares": 5.0}
    assert size(tmp_path, {"extra": {"shares": 7.0, "shares_all": 9.0}, "base": base})["value"] == 90.0
    assert size(tmp_path, {"extra": {"shares": 7.0, "shares_all": None}, "base": base})["value"] == 70.0
    assert size(tmp_path, {"extra": {"shares": 7.0}, "base": base}) == {"price": 10.0, "value": 70.0}
    assert size(tmp_path, {"extra": {"shares": None}, "base": base})["value"] == 50.0
    assert size(tmp_path, {"extra": {}, "base": base, "fund_ticker": "AAA"})["value"] == 50.0
    assert size(tmp_path, {"extra": {}, "base": "negative_fcf"})["value"] is None
    # a base made from another listing's page counts that listing's shares
    assert size(tmp_path, {"extra": {}, "base": base, "fund_ticker": "AAA.XX"})["value"] is None
    assert size(tmp_path, {"extra": {"shares": 0}, "base": {"shares": -1}})["value"] is None


def pair_values(tmp_path, tickers, **over):
    for t, own in (("GOOGL", 6.0), ("GOOG", 5.0)):
        record = {"ticker": t, "extra": {"shares": own, "shares_all": 12.0},
                  "base": {"shares": 12.0, "shares_source": "info_all"}}
        record.update({k: v[t] for k, v in over.items()})
        write_json(tmp_path / "fundamentals" / f"{t}.json", record)
    got = company_sizes([stock(t) for t in tickers], {"GOOGL": 10.0, "GOOG": 20.0}, tmp_path)
    return {t: v["value"] for t, v in got.items()}


def test_two_listed_classes_of_one_company_carry_their_own_shares(tmp_path):
    assert pair_values(tmp_path, ["GOOGL", "GOOG"]) == {"GOOGL": 60.0, "GOOG": 100.0}
    # with one of the two on the list, that one stands for the whole company
    assert pair_values(tmp_path, ["GOOGL"]) == {"GOOGL": 120.0} and pair_values(tmp_path, ["GOOG"]) == {"GOOG": 240.0}


def test_a_class_of_two_never_falls_back_to_the_count_of_all_classes(tmp_path):
    bare = {"GOOGL": {}, "GOOG": {}}
    every = {t: {"shares": 12.0, "shares_source": "info_all"} for t in bare}
    old = {"GOOGL": {"shares": 6.0, "shares_source": "info"}, "GOOG": {"shares": 5.0, "shares_source": "info"}}
    assert pair_values(tmp_path, ["GOOGL", "GOOG"], extra=bare, base=every) == {"GOOGL": None, "GOOG": None}
    assert pair_values(tmp_path, ["GOOGL", "GOOG"], extra=bare, base=old) == {"GOOGL": 60.0, "GOOG": 100.0}


def test_no_price_no_record_and_a_fund_have_no_value(tmp_path):
    assert size(tmp_path, None) == {"price": 10.0, "value": None}
    assert size(tmp_path, {"extra": {"shares": 7.0}}, price=None) == {"price": None, "value": None}
    assert size(tmp_path, {"extra": {"shares": 7.0}}, row=fund("AAA")) == {"price": 10.0, "value": None}


# ---- the file of a build -----------------------------------------------------------------

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("market")
    code, out, root, _ = tb.go(base)
    assert code == 0
    return out, root


def test_a_public_build_writes_the_table_of_its_ticker_files(built):
    out, _root = built
    market = tb.load(out / "data" / "market.json")
    assert list(market) == ["as_of", "left_out", "fields", "rows"]
    index = tb.load(out / "data" / "index.json")
    assert [r[0] for r in market["rows"]] == [t["ticker"] for t in index["tickers"]]
    got = rows_of(market)
    for t, row in got.items():
        panels = tb.load(out / "data" / "tickers" / f"{t}.json")["panels"]
        assert row["d1"] == panels["radar"]["move"]["ret"], t
        for name, block, key in (("vol", "compare", "vol_1y"), ("fall", "compare", "max_drawdown"), ("m12", "compare", "ret_12m"),
                                 ("beta", "compare", "beta"), ("yield", "compare", "yield"), ("vs200", "trend", "vs_200d"),
                                 ("dtc", "positioning", "percentile")):
            assert row[name] == panels[block][key], (t, name)                # the very same number
    assert got["AAA"]["weight"] == 100.0 and got["BBB"]["weight"] is None      # only AAA has a share count
    assert "ZZBLK" not in json.dumps(market)
    raw = (out / "data" / "market.json").read_text(encoding="utf-8")
    assert "NaN" not in raw and "\n" not in raw


def test_a_local_build_adds_the_dollar_figures(tmp_path):
    code, out, _, _ = tb.go(tmp_path, mode="local")
    assert code == 0
    market = tb.load(out / "data" / "market.json")
    at = [r[0] for r in market["rows"]].index("AAA")
    last = tb.load(out / "data" / "tickers" / "AAA.json")["price"]
    assert market["local"]["price"][at] == pytest.approx(last)
    assert market["local"]["value"][at] == pytest.approx(10.0 * last)          # dval() has ten shares


def test_a_lagging_name_is_left_out_of_the_table(tmp_path):
    data = tb.world()
    data["AAA"] = data["AAA"].iloc[:-1]
    code, out, _, _ = tb.go(tmp_path, fake=tb.Fake(data))
    assert code == 0
    market = tb.load(out / "data" / "market.json")
    assert market["left_out"] == ["AAA"] and "AAA" not in rows_of(market)


# ---- the guard ----------------------------------------------------------------------------

LEVELS = {"AAA": [123.456789], "BBB": [7.25]}


def public_dir(tmp_path, market):
    out = tmp_path / "out"
    write_json(out / "data" / "market.json", market)
    return check_public_output(out, tmp_path, {"ZZBLK"}, LEVELS)


def table(**over):
    files = {"AAA": ticker_file(), "BBB": ticker_file()}
    market = market_payload(AS_OF, [stock("AAA"), stock("BBB")], files, SIZES, "public")
    market.update(over)
    return market


def test_a_clean_table_passes(tmp_path):
    assert public_dir(tmp_path, table()) == []


def test_the_dollar_block_never_passes(tmp_path):
    local = market_payload(AS_OF, [stock("AAA")], {"AAA": ticker_file()}, SIZES, "local")
    got = public_dir(tmp_path, local)
    assert "data/market.json: has other keys than as_of, left_out, fields and rows" in got
    assert "data/market.json: has the key 'local', which public files never have" in got
    assert "data/market.json: has the key 'price', which public files never have" in got
    assert "data/market.json: has a number as large as a company value" in got


@pytest.mark.parametrize("value", [123.456789, 123.4568, 123.46])
def test_a_price_level_in_its_own_tickers_row_is_found_in_every_rounding(tmp_path, value):
    market = table()
    market["rows"][0][FIELDS.index("beta")] = value
    assert public_dir(tmp_path, market) == ["data/market.json: has a number equal to a price level"]
    market = table()
    market["rows"][1][FIELDS.index("beta")] = value              # another ticker's row: a coincidence
    assert public_dir(tmp_path, market) == []


def test_a_company_value_is_found_wherever_it_stands(tmp_path):
    want = ["data/market.json: has a number as large as a company value"]
    for value in (3000000000, 4.0e12, -2.5e6):
        market = table()
        market["rows"][1][FIELDS.index("weight")] = value
        assert public_dir(tmp_path, market) == want
    assert want[0] in public_dir(tmp_path, table(note={"total": 4.0e12}))


def test_rows_that_cannot_be_read_by_ticker_are_refused(tmp_path):
    want = ["data/market.json: has rows that cannot be checked by ticker"]
    good = table()
    for over in ({"fields": FIELDS[1:]}, {"fields": None}, {"fields": FIELDS + ["price"]}, {"fields": FIELDS[::-1]},
                 {"rows": {"AAA": 1.0}}, {"rows": [good["rows"][0][:-1]]}, {"rows": ["AAA"]}, {"rows": None}):
        assert public_dir(tmp_path, table(**over)) == want, over
    assert want[0] in public_dir(tmp_path, [1.5])


def test_the_public_table_has_exactly_its_four_keys(tmp_path):
    want = ["data/market.json: has other keys than as_of, left_out, fields and rows"]
    assert public_dir(tmp_path, table(note="made up")) == want
    for key in ("as_of", "left_out"):
        market = table()
        del market[key]
        assert public_dir(tmp_path, market)[0] == want[0], key


@pytest.mark.parametrize("name, bad", [
    ("ticker", None), ("ticker", 5), ("ticker", ""), ("kind", None), ("kind", "bond"), ("group", 7), ("weight", "8%"), ("d1", True),
    ("m12", "0.1"), ("z", [1.5]), ("outside", 95.0), ("outside", True), ("outside", 50), ("vol", {"a": 1}), ("trend", "n/a"),
    ("fv_conf", "sure"), ("fv_range", "UNDERVALUED"), ("high", 1), ("low", "no"), ("earnings", "soon"), ("earnings", "2026-02-30"), ("earnings", "20261210"), ("dtc", False)])
def test_a_value_of_another_type_than_its_place_has_is_refused(tmp_path, name, bad):
    market = table()
    market["rows"][1][FIELDS.index(name)] = bad
    assert public_dir(tmp_path, market) == ["data/market.json: has a value of a type its place never has"]


def test_null_may_stand_everywhere_but_for_the_ticker_and_the_kind(tmp_path):
    market = table()
    market["rows"][1][2:] = [None] * (len(FIELDS) - 2)
    assert public_dir(tmp_path, market) == []


@pytest.mark.parametrize("over", [{"as_of": None}, {"as_of": "today"}, {"left_out": None}, {"left_out": [5]}, {"left_out": "AAA"}])
def test_the_date_and_the_names_left_out_have_their_types(tmp_path, over):
    assert public_dir(tmp_path, table(**over)) == ["data/market.json: has a value of a type its place never has"]


def test_the_words_and_the_blocked_names_are_looked_for_here_too(tmp_path):
    assert public_dir(tmp_path, table(left_out=["ZZBLK"])) == ["a file names a blocked ticker"]
    assert "data/market.json: has a word the site never uses (buy, sell or price target)" in public_dir(
        tmp_path, table(note="Sell now"))


def test_a_public_build_with_dollar_figures_in_the_table_is_refused(tmp_path, monkeypatch, capsys):
    real = build_mod.market_payload
    monkeypatch.setattr(build_mod, "market_payload", lambda a, r, p, s, mode: real(a, r, p, s, "local"))
    code, out, _, _ = tb.go(tmp_path)
    assert code == 1 and not out.exists()
    assert "data/market.json: has the key 'local'" in capsys.readouterr().out
