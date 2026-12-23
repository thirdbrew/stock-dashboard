from core.data import universe
from core.data.universe import ETFS, fetch_sp500, load_universe, refresh_universe

HTML = """<html><body><table id="other"><tr><td>X</td><td>nope</td></tr></table>
<table class="wikitable sortable" id="constituents"><tbody>
<tr><th>Symbol</th><th>Security</th></tr>
<tr><td><a rel="nofollow" class="external text" href="#">MMM</a></td><td><a href="/wiki/3M">3M</a></td><td>Industrials</td></tr>
<tr><td><a href="#">BRK.B</a>
</td><td><a href="/wiki/BH">Berkshire Hathaway</a></td></tr>
<tr><td><a href="#">AAPL</a></td><td>Apple &amp; Co, Inc.</td></tr>
</tbody></table></body></html>"""


class Resp:
    status_code = 200
    text = HTML

    def raise_for_status(self):
        pass


def write(p, rows):
    p.write_text("ticker,name,kind\n" + "".join(r + "\n" for r in rows), encoding="utf-8")


def test_etf_list_has_65_unique():
    assert len(ETFS) == 65 and len({t for t, _ in ETFS}) == 65 and ETFS[0][0] == "SPY"


CRYPTO_ETFS = [("IBIT", "iShares Bitcoin Trust ETF"), ("FBTC", "Fidelity Wise Origin Bitcoin Fund"),
               ("GBTC", "Grayscale Bitcoin Trust ETF"), ("ETHA", "iShares Ethereum Trust ETF"),
               ("ETHE", "Grayscale Ethereum Trust ETF"), ("BSOL", "Bitwise Solana Staking ETF")]


def is_in_order(found, expected):
    """True when `found` is `expected` with some items left out, the rest in the same order."""
    it = iter(expected)
    return all(item in it for item in found)


def test_the_six_crypto_funds_end_the_etf_list_in_order():
    assert ETFS[-6:] == CRYPTO_ETFS
    tickers = [t for t, _ in ETFS]
    for t, _ in CRYPTO_ETFS:
        assert tickers.count(t) == 1


def test_the_universe_file_holds_the_six_crypto_funds_as_etf_rows():
    from pathlib import Path
    rows = load_universe(Path(universe.__file__).parents[2] / "config" / "universe.csv", set())
    etf_rows = [(r["ticker"], r["name"]) for r in rows if r["kind"] == "etf"]
    # a fund on the blocked list has no row: every row that is there is right, in the list's order
    assert is_in_order(etf_rows, list(ETFS))
    present = [c for c in CRYPTO_ETFS if c in etf_rows]
    assert present and etf_rows[len(etf_rows) - len(present):] == present


def test_every_crypto_fund_of_the_panels_is_in_the_etf_list():
    from panels import CRYPTO_FUNDS, CRYPTO_PROXY
    tickers = {t for t, _ in ETFS}
    assert [t for t, _ in CRYPTO_FUNDS] == ["IBIT", "FBTC", "GBTC", "ETHA", "ETHE", "BSOL"]
    assert {t for t, _ in CRYPTO_FUNDS} <= tickers and CRYPTO_PROXY in tickers


def test_blocked_removed(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf", "ZZBLK,Blocked Co,stock"])
    assert [r["ticker"] for r in load_universe(p, {"ZZBLK"})] == ["SPY"]
    assert [r["ticker"] for r in load_universe(p, set())] == ["SPY", "ZZBLK"]


def test_dotted_symbol_canonical(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ['"brk.b","Berkshire Hathaway",stock', "A;B,Junk,stock"])
    rows = load_universe(p, set())
    assert rows == [{"ticker": "BRK-B", "name": "Berkshire Hathaway", "kind": "stock", "sector": ""}]


def test_fetch_sp500_fixture():
    seen = {}

    def get(url, headers=None, timeout=None):
        seen.update(url=url, headers=headers)
        return Resp()

    # the third cell is the sector; a row that ends before it has none
    assert fetch_sp500(get) == [("MMM", "3M", "Industrials"), ("BRK-B", "Berkshire Hathaway", ""),
                                ("AAPL", "Apple & Co, Inc.", "")]
    assert seen["headers"]["User-Agent"] == "stock-dashboard/1.0"


def test_refresh_refuses_short_list(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf", "OLD,Old Co,stock"])
    before = p.read_bytes()
    assert refresh_universe(p, fetch=lambda: [("A", "A Co")] * 3) is False
    assert p.read_bytes() == before

    def down():
        raise RuntimeError("down")

    assert refresh_universe(p, fetch=down, min_rows=1) is False
    assert p.read_bytes() == before

    new = [("AAA", "Aaa, Inc."), ("BBB", "Bbb")]
    assert refresh_universe(p, fetch=lambda: new, min_rows=2) is True
    rows = load_universe(p, set())
    assert [(r["ticker"], r["kind"]) for r in rows] == [("SPY", "etf"), ("AAA", "stock"), ("BBB", "stock")]
    assert rows[1]["name"] == "Aaa, Inc."


def test_shipped_universe_file():
    from pathlib import Path
    rows = load_universe(Path(universe.__file__).parents[2] / "config" / "universe.csv", set())
    assert is_in_order([r["ticker"] for r in rows if r["kind"] == "etf"], [t for t, _ in ETFS])
    assert all(r["name"] for r in rows)


def test_refresh_never_writes_blocked(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf", "ZZBLK,Blocked Co,stock", "OLD,Old Co,stock"])
    fetched = [("AAA", "Aaa"), ("ZZBLK", "Blocked Co"), ("BBB", "Bbb"), ("BRK-B", "Berk")]
    # min_rows counts the fetched list before blocked rows go, so 4 rows pass min_rows=4
    assert refresh_universe(p, fetch=lambda: fetched, min_rows=4, blocked=["zzblk", " brk.b "]) is True
    raw = p.read_text(encoding="utf-8")
    assert "ZZBLK" not in raw and "BRK-B" not in raw and "Blocked Co" not in raw
    assert [r["ticker"] for r in load_universe(p, set())] == ["SPY", "AAA", "BBB"]


def test_refresh_removes_blocked_etf_row(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf", "QQQ,Invesco QQQ Trust,etf"])
    assert refresh_universe(p, fetch=lambda: [("AAA", "Aaa")], min_rows=1, blocked={"QQQ"}) is True
    assert "QQQ" not in p.read_text(encoding="utf-8")
    assert [r["ticker"] for r in load_universe(p, set())] == ["SPY", "AAA"]


# ---- the sector column -------------------------------------------------------------------

def test_refresh_writes_the_sector_column_and_load_returns_it(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf", "OLD,Old Co,stock"])      # a file without the column
    assert [r["sector"] for r in load_universe(p, set())] == ["", ""]
    fetched = [("AAA", "Aaa, Inc.", "Energy"), ("BBB", "Bbb", "")]
    assert refresh_universe(p, fetch=lambda: fetched, min_rows=2) is True
    assert p.read_text(encoding="utf-8").splitlines() == [
        "ticker,name,kind,sector", "SPY,SPDR S&P 500 ETF Trust,etf,", 'AAA,"Aaa, Inc.",stock,Energy',
        "BBB,Bbb,stock,"]
    assert [(r["ticker"], r["sector"]) for r in load_universe(p, set())] == [
        ("SPY", ""), ("AAA", "Energy"), ("BBB", "")]


def test_a_stock_without_a_fetched_sector_keeps_the_one_the_file_has(tmp_path):
    p = tmp_path / "u.csv"
    write(p, ["SPY,SPDR S&P 500 ETF Trust,etf"])
    assert refresh_universe(p, fetch=lambda: [("AAA", "Aaa", "Energy"), ("BBB", "Bbb", "Utilities")], min_rows=2)
    # the table's columns moved: the third cell is no sector, so nothing of it is written
    moved = [("AAA", "Aaa", "Houston, Texas"), ("BBB", "Bbb", "Materials"), ("CCC", "Ccc", "1999")]
    assert refresh_universe(p, fetch=lambda: moved, min_rows=3)
    assert [r["sector"] for r in load_universe(p, set())] == ["", "Energy", "Materials", ""]
    assert "Texas" not in p.read_text(encoding="utf-8") and "1999" not in p.read_text(encoding="utf-8")


def test_a_short_table_leaves_the_file_with_its_sectors(tmp_path):
    p = tmp_path / "u.csv"
    p.write_text("ticker,name,kind,sector\nAAA,Aaa,stock,Energy\n", encoding="utf-8")
    before = p.read_bytes()
    assert refresh_universe(p, fetch=lambda: [("AAA", "Aaa", "Utilities")] * 3) is False
    assert p.read_bytes() == before


def test_fetch_reads_a_sector_only_when_it_is_one():
    page = HTML.replace("<td>Industrials</td>", "<td>Conglomerates</td>")

    class R(Resp):
        text = page

    assert [row[2] for row in fetch_sp500(lambda url, **kw: R())] == ["", "", ""]


def test_every_fund_has_a_group_and_no_shipped_stock_an_unknown_sector():
    from pathlib import Path
    assert set(universe.ETF_GROUPS) == {t for t, _ in ETFS}
    assert len(set(universe.ETF_GROUPS.values())) == 8
    assert len(universe.SECTORS) == 11 and not set(universe.SECTORS) & set(universe.ETF_GROUPS.values())
    rows = load_universe(Path(universe.__file__).parents[2] / "config" / "universe.csv", set())
    # "" is allowed: a stock that joins the index while the table's columns have moved has no sector yet
    assert {r["sector"] for r in rows if r["kind"] == "stock"} <= set(universe.SECTORS) | {""}
    assert {r["sector"] for r in rows if r["kind"] == "etf"} == {""}


def test_the_committed_list_has_no_other_company_with_two_classes():
    import re
    from pathlib import Path
    rows = load_universe(Path(universe.__file__).parents[2] / "config" / "universe.csv", set())
    companies = {}
    for r in rows:
        if r["kind"] == "stock":
            plain = re.sub(r"\(.*?\)|\b(?:class|series) [a-z]\b|\b(?:inc|corp|corporation|company|co|plc|ltd)\b|[^a-z0-9 ]", " ",
                           r["name"].lower())
            companies.setdefault(" ".join(plain.split()), []).append(r["ticker"])
    twice = {frozenset(t) for t in companies.values() if len(t) > 1}
    # a pair with one class on the blocked list shows one row only
    assert twice <= {frozenset(p) for p in universe.SHARE_CLASSES}
    # and every name that says which class it is belongs to a pair
    named = {r["ticker"] for r in rows if r["kind"] == "stock" and re.search(r"\b(?:class|series) [a-z]\b", r["name"], re.I)}
    assert named <= {t for p in universe.SHARE_CLASSES for t in p}
