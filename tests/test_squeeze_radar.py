"""Tests for squeeze_radar. Synthetic text only; no network."""

from datetime import date

import pytest

from core.metrics import squeeze_radar as sr

COLS = ["accountingYearMonthNumber", "symbolCode", "issueName",
        "issuerServicesGroupExchangeCode", "marketClassCode",
        "currentShortPositionQuantity", "previousShortPositionQuantity",
        "stockSplitFlag", "averageDailyVolumeQuantity", "daysToCoverQuantity",
        "revisionFlag", "changePercent", "changePreviousNumber",
        "settlementDate"]


def make_row(sym, market="NYSE", cur=2_000_000, adv=2_000_000, dtc=1.0,
             chg=0.0, name="Some Co", settle="2026-11-13"):
    return ["202611", sym, name, "A", market, str(cur), "0", "", str(adv),
            str(dtc), "", str(chg), "0", settle]


def make_text(rows, quoted=True):
    def wrap(v):
        return f'"{v}"' if quoted else v
    lines = ["|".join(wrap(c) for c in COLS)]
    for r in rows:
        lines.append("|".join(wrap(c) for c in r))
    return "\n".join(lines) + "\n"


def parsed(rows):
    out, _, _ = sr.parse_short_interest(make_text(rows))
    return out


# ---- parsing

def test_quoted_and_unquoted_headers_parse_the_same():
    rows = [make_row("AAA", dtc=3.5, chg=12.5), make_row("BBB", dtc=1.2)]
    a = sr.parse_short_interest(make_text(rows, quoted=True))
    b = sr.parse_short_interest(make_text(rows, quoted=False))
    assert a == b
    assert len(a[0]) == 2 and a[0][0]["dtc"] == 3.5 and a[0][0]["change"] == 12.5


def test_unparseable_rows_counted_not_fatal():
    good = make_row("AAA")
    bad_dtc = make_row("BBB", dtc="n/a")
    bad_adv = make_row("CCC", adv="")
    short_row = ["202611", "DDD"]
    text = make_text([good, bad_dtc, bad_adv, short_row])
    rows, skipped, total = sr.parse_short_interest(text)
    assert [r["symbol"] for r in rows] == ["AAA"]
    assert skipped == 3
    assert total == 4


def test_missing_columns_raises():
    with pytest.raises(ValueError):
        sr.parse_short_interest("a|b\n1|2\n")


# ---- universe filter

def test_universe_min_adv_boundary():
    rows = parsed([make_row("AT", adv=1_000_000), make_row("BELOW", adv=999_999)])
    u = sr.filter_universe(rows, 1_000_000, 1_000_000)
    assert [r["symbol"] for r in u] == ["AT"]


def test_universe_min_short_boundary():
    rows = parsed([make_row("AT", cur=1_000_000), make_row("BELOW", cur=999_999)])
    u = sr.filter_universe(rows, 1_000_000, 1_000_000)
    assert [r["symbol"] for r in u] == ["AT"]


def test_arca_bzx_only_with_include_funds():
    rows = parsed([make_row("ETF1", market="ARCA"), make_row("ETF2", market="BZX"),
                   make_row("STK", market="NNM")])
    assert [r["symbol"] for r in sr.filter_universe(rows, 1, 1)] == ["STK"]
    got = sr.filter_universe(rows, 1, 1, include_funds=True)
    assert sorted(r["symbol"] for r in got) == ["ETF1", "ETF2", "STK"]


def test_otc_never_in_universe():
    rows = parsed([make_row("O1", market="OTC"), make_row("O2", market="OTCBB")])
    assert sr.filter_universe(rows, 1, 1, include_funds=True) == []


def test_all_exchange_markets_pass():
    rows = parsed([make_row(m, market=m) for m in ("NYSE", "NNM", "SC", "AMEX", "IEX")])
    assert len(sr.filter_universe(rows, 1, 1)) == 5


# ---- rankings and percentile

def test_rank_by_dtc_order_and_ties_by_symbol():
    rows = parsed([make_row("ZZZ", dtc=5), make_row("AAA", dtc=5),
                   make_row("MMM", dtc=9), make_row("LOW", dtc=1)])
    got = [r["symbol"] for r in sr.rank_by_dtc(rows, 3)]
    assert got == ["MMM", "AAA", "ZZZ"]


def test_rank_by_change_order_ties_and_missing():
    rows = parsed([make_row("B", chg=10), make_row("A", chg=10),
                   make_row("C", chg=50), make_row("D", chg=-5),
                   make_row("E", chg="")])
    got = [r["symbol"] for r in sr.rank_by_change(rows, 10)]
    assert got == ["C", "A", "B", "D"]  # E has no change and is left out


def test_percentile_strictly_lower():
    vals = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert sr.percentile(10, vals) == 90.0
    assert sr.percentile(5, vals) == 40.0
    assert sr.percentile(1, vals) == 0.0
    assert sr.percentile(5, [5, 5, 5, 5]) == 0.0
    assert sr.percentile(1, []) == 0.0


# ---- dates

def test_candidates_when_15th_is_sunday():
    # 15 Nov 2026 is a Sunday: mid-month settlement is Friday the 13th.
    assert date(2026, 11, 15).weekday() == 6
    got = sr.settlement_dates_for_month(2026, 11)
    assert got == [date(2026, 11, 13), date(2026, 11, 30)]


def test_candidates_when_15th_is_saturday_and_month_ends_saturday():
    assert date(2026, 8, 15).weekday() == 5
    assert sr.settlement_dates_for_month(2026, 8)[0] == date(2026, 8, 14)
    # 31 Jan 2026 is a Saturday: month-end settlement is Friday the 30th.
    assert date(2026, 1, 31).weekday() == 5
    assert sr.settlement_dates_for_month(2026, 1) == [date(2026, 1, 15),
                                                      date(2026, 1, 30)]


def test_seventh_business_day_across_weekend():
    # Fri 13 Nov 2026 -> Mon 16 is day 1 ... Tue 24 Nov is day 7.
    assert sr.public_date(date(2026, 11, 13)) == date(2026, 11, 24)
    assert sr.add_business_days(date(2026, 11, 14), 1) == date(2026, 11, 16)
    assert sr.add_business_days(date(2026, 11, 13), 7) == date(2026, 11, 24)


def test_not_yet_published_candidate_skipped():
    # Sunday 6 Dec 2026: 30 Nov settles but is public only on 9 Dec.
    got = sr.settlement_candidates(date(2026, 12, 6))
    assert date(2026, 11, 30) not in got
    assert got[0] == date(2026, 11, 13)
    assert got == sorted(got, reverse=True)
    assert len(got) == 6
    # on 9 Dec it is public
    assert sr.settlement_candidates(date(2026, 12, 9))[0] == date(2026, 11, 30)


# ---- fetch, host check, cache

def test_host_assertion_refuses_other_host():
    with pytest.raises(ValueError):
        sr.check_url("https://example.com/equity/otcmarket/biweekly/shrt20261113.csv")
    with pytest.raises(ValueError):
        sr.check_url("http://cdn.finra.org/x.csv")
    with pytest.raises(ValueError):
        sr.check_url("https://cdn.finra.org.evil.com/x.csv")
    sr.check_url(sr.file_url(date(2026, 11, 13)))  # allowed


def test_real_fetch_refuses_other_host_before_network():
    with pytest.raises(ValueError):
        sr.real_fetch("https://example.com/x.csv")


def test_cached_file_reused_without_fetch(tmp_path):
    d = date(2026, 11, 13)
    target = sr.cache_path(tmp_path, d)
    target.write_text(make_text([make_row("AAA")]), encoding="utf-8")

    def boom(url):
        raise AssertionError("fetch must not be called")

    assert sr.get_file_for_date(d, tmp_path, boom) == target


def test_download_saves_to_cache_and_403_returns_none(tmp_path):
    d = date(2026, 11, 13)
    calls = []

    def fake(url):
        calls.append(url)
        return b"hello"

    p = sr.get_file_for_date(d, tmp_path, fake)
    assert p.read_bytes() == b"hello" and calls == [sr.file_url(d)]
    assert sr.get_file_for_date(date(2026, 10, 30), tmp_path, lambda u: None) is None


def test_find_latest_walks_back_on_403_with_sleep(tmp_path):
    today = date(2026, 12, 6)
    cands = sr.settlement_candidates(today)
    good = sr.file_url(cands[2])
    seen, naps = [], []

    def fake(url):
        seen.append(url)
        return b"x" if url == good else None

    path, tried = sr.find_latest_file(today, tmp_path, fake, naps.append)
    assert path is not None and tried == cands[:3]
    assert len(seen) == 3 and naps == [1, 1]


def test_find_latest_gives_up_after_six(tmp_path):
    seen = []
    path, tried = sr.find_latest_file(date(2026, 12, 6), tmp_path,
                                      lambda u: seen.append(u), lambda s: None)
    assert path is None and len(tried) == 6 and len(seen) == 6


# ---- end to end through main with a local file

def test_main_file_output_and_exit_codes(tmp_path, capsys):
    f = tmp_path / "shrt20261113.csv"
    f.write_text(make_text([make_row("AAA", dtc=9, chg=40),
                            make_row("BBB", dtc=2, chg=80),
                            make_row("OTCX", market="OTC", dtc=50)]),
                 encoding="utf-8")
    assert sr.main(["--file", str(f), "--top", "5"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(sr.HEADER_LINES[0])
    assert "NBER working paper 21166" in out and "Nothing here predicts a squeeze." in out
    assert "Rows read: 3; rows in the universe: 2; rows skipped: 0." in out
    assert "first public 2026-11-24" in out
    assert out.index("AAA") < out.index("BBB")  # Table A order
    assert "OTCX" not in out
    assert sr.main(["--file", str(tmp_path / "missing.csv")]) == 64
    assert sr.main(["--date", "notadate"]) == 64
    assert sr.main(["--top", "0", "--file", str(f)]) == 64


def test_main_no_file_downloaded_exit_3(tmp_path, capsys):
    rc = sr.main(["--date", "20261113", "--cache", str(tmp_path)],
                 fetch=lambda u: None)
    assert rc == 3
    assert "20261113" in capsys.readouterr().err


# ---- which rows count as stocks, and the base a rise is measured from

def _row(symbol="AAA", name="Alpha Inc. Common Stock", market="NYSE", short=2_000_000.0, adv=2_000_000.0,
         dtc=1.0, change=10.0):
    return {"symbol": symbol, "name": name, "market": market, "short": short, "adv": adv, "dtc": dtc, "change": change}


def test_funds_warrants_rights_and_units_are_left_out_by_name():
    from core.metrics import squeeze_radar as r
    for name in ("iShares Semiconductor ETF", "PIMCO Dynamic Income Fund", "Skydance Corporation Warrant",
                 "Vanguard Mortgage-Backed Securities", "Acme Acquisition Corp Units", "Beta Corp Rights"):
        assert not r.in_universe(_row(name=name), 1e6, 1e6, False), name
        assert r.in_universe(_row(name=name), 1e6, 1e6, True), name
    for name in ("United Airlines Holdings", "Rightmove Inc", "Fundamental Global Inc", "T. Rowe Price Group, Inc."):
        assert r.in_universe(_row(name=name), 1e6, 1e6, False), name


def test_table_b_needs_a_base_to_rise_from():
    from core.metrics import squeeze_radar as r
    tiny = _row(symbol="TINY", short=3_300_000.0, change=6000.0)      # rose from about 54,000 shares
    real = _row(symbol="REAL", short=3_000_000.0, change=100.0)       # rose from 1,500,000
    edge = _row(symbol="EDGE", short=1_000_000.0, change=100.0)       # rose from exactly 500,000
    gone = _row(symbol="GONE", short=1_000_000.0, change=None)
    assert [x["symbol"] for x in r.rank_by_change([tiny, real, edge, gone], 10)] == ["EDGE", "REAL"]
    assert abs(r.previous_short(real) - 1_500_000.0) < 1e-6
    assert r.previous_short(_row(change=-100.0)) is None
