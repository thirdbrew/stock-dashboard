import json

import weekly
from core.data.cache import write_json

NO_SLEEP = lambda s: None  # noqa: E731


class Rec:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, t, kind):
        self.calls.append(t)
        if t in self.fail:
            raise RuntimeError("down")
        return {"ticker": t, "kind": kind, "fetched": "2026-12-06", "errors": {},
                "extra": {"dividends_12m": 1.0}}


def universe(tmp_path, tickers=("AAA", "BBB", "ZZBLK")):
    u = tmp_path / "universe.csv"
    u.write_text("ticker,name,kind\n" + "".join(f"{t},{t} Inc,stock\n" for t in tickers),
                 encoding="utf-8")
    return str(u)


def noop_refresh(path, blocked=()):
    return True


def test_weekly_blocked_never_fetched(tmp_path):
    c, u, rec = str(tmp_path / "cache"), universe(tmp_path), Rec()
    rc = weekly.main(["--cache", c, "--universe", u], fetch=rec, refresh=noop_refresh,
                     env={"STOCKDASH_BLOCKED": "zzblk"}, sleep=NO_SLEEP)
    assert rc == 0 and "ZZBLK" not in rec.calls and rec.calls == ["AAA", "BBB"]
    assert not (tmp_path / "cache" / "fundamentals" / "ZZBLK.json").exists()
    assert (tmp_path / "cache" / "fundamentals" / "AAA.json").exists()


def test_weekly_passes_blocked_set_to_refresh(tmp_path):
    seen = {}

    def refresh(path, blocked=()):
        seen["path"], seen["blocked"] = path, set(blocked)
        return True

    weekly.main(["--cache", str(tmp_path / "c"), "--universe", universe(tmp_path)], fetch=Rec(),
                refresh=refresh, env={"STOCKDASH_BLOCKED": "zzblk"}, sleep=NO_SLEEP)
    assert seen["blocked"] == {"ZZBLK"}


def test_weekly_deletes_cache_of_newly_blocked(tmp_path, capsys):
    c = tmp_path / "cache"
    old = c / "fundamentals" / "ZZBLK.json"
    write_json(old, {"ticker": "ZZBLK"})
    keep = c / "fundamentals" / "AAA.json"
    write_json(keep, {"ticker": "AAA", "kind": "stock", "errors": {}, "extra": {}})
    rec = Rec(fail={"AAA"})
    weekly.main(["--cache", str(c), "--universe", universe(tmp_path, ("AAA",))], fetch=rec,
                refresh=noop_refresh, env={"STOCKDASH_BLOCKED": "ZZBLK"}, sleep=NO_SLEEP)
    assert not old.exists() and keep.exists()
    out = capsys.readouterr().out
    assert "ZZBLK" not in out and "blocked" not in out      # nor a count of blocked entries
    assert out.splitlines()[0] == "weekly: 1 tickers, 0 refreshed, 1 kept or missing"


def test_weekly_deletes_every_cached_file_of_a_blocked_ticker(tmp_path):
    c = tmp_path / "cache"
    write_json(c / "fundamentals" / "ZZBLK.json", {"ticker": "ZZBLK"})
    (c / "ZZBLK.csv").write_text("date,close\n2026-12-04,10.0\n", encoding="utf-8")
    (c / "ZZBLK.csv.tmp").write_text("date,close\n", encoding="utf-8")
    (c / "AAA.csv").write_text("date,close\n2026-12-04,10.0\n", encoding="utf-8")
    write_json(c / "short_interest.json", {"rows": [{"symbol": "ZZBLK"}], "settlement": "2026-11-28"})
    weekly.main(["--cache", str(c), "--universe", universe(tmp_path, ("AAA",))], fetch=Rec(),
                refresh=noop_refresh, env={"STOCKDASH_BLOCKED": "zzblk"}, sleep=NO_SLEEP)
    assert sorted(p.name for p in c.rglob("*") if p.is_file()) == [
        "AAA.csv", "AAA.json", "short_interest.json"]


def test_weekly_failed_ticker_keeps_old_file(tmp_path):
    c = tmp_path / "cache"
    old = {"ticker": "AAA", "kind": "stock", "fetched": "2026-11-29", "errors": {},
           "extra": {"dividends_12m": 2.0}}
    p = c / "fundamentals" / "AAA.json"
    write_json(p, old)
    rec = Rec(fail={"AAA"})
    rc = weekly.main(["--cache", str(c), "--universe", universe(tmp_path, ("AAA", "BBB"))],
                     fetch=rec, refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    assert rc == 0 and json.loads(p.read_text(encoding="utf-8")) == old
    assert (c / "fundamentals" / "BBB.json").exists()


def test_weekly_all_failed_exits_1_and_sleeps_between(tmp_path, capsys):
    naps = []
    rc = weekly.main(["--cache", str(tmp_path / "c"), "--universe", universe(tmp_path, ("AAA", "BBB"))],
                     fetch=Rec(fail={"AAA", "BBB"}), refresh=noop_refresh, env={},
                     sleep=naps.append)
    out = capsys.readouterr().out
    assert rc == 1 and naps == [0.3] and out.isascii() and out.count("\n") == 1


def test_weekly_all_error_record_does_not_overwrite_good_file(tmp_path):
    c = tmp_path / "cache"
    good = {"ticker": "AAA", "kind": "stock", "errors": {}, "base": {"x": 1}, "extra": {}}
    write_json(c / "fundamentals" / "AAA.json", good)

    def empty(t, kind):
        return {"ticker": t, "kind": kind, "errors": {"dcf": "x"}, "base": None, "roic": None,
                "piotroski": None, "leverage": None, "extra": {"dividends_12m": None}}

    weekly.main(["--cache", str(c), "--universe", universe(tmp_path, ("AAA",))], fetch=empty,
                refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    assert json.loads((c / "fundamentals" / "AAA.json").read_text(encoding="utf-8")) == good


def test_weekly_tickers_flag_skips_blocked_and_junk(tmp_path):
    rec = Rec()
    weekly.main(["--cache", str(tmp_path / "c"), "--universe", universe(tmp_path),
                 "--tickers", "bbb,zzblk,../x,bbb"], fetch=rec, refresh=noop_refresh,
                env={"STOCKDASH_BLOCKED": "ZZBLK"}, sleep=NO_SLEEP)
    assert rec.calls == ["BBB"]


GOOD = {"ticker": "AAA", "kind": "stock", "fetched": "2026-11-29", "errors": {},
        "base": {"fv": 10.0}, "bull": {"fv": 12.0}, "bear": {"fv": 8.0}, "roic": {"r": 0.1},
        "piotroski": [7, ["a"]], "leverage": {"l": 1.0}, "extra": {"dividends_12m": 1.0}}


def partial(**over):
    """A stock record where info failed (dcf empty) but dividends worked."""
    rec = {"ticker": "AAA", "kind": "stock", "fetched": "2026-12-06", "errors": {"dcf": "x"},
           "base": None, "bull": None, "bear": None, "roic": None, "piotroski": [5, ["b"]],
           "leverage": {"l": 2.0}, "extra": {"dividends_12m": 0.0}}
    rec.update(over)
    return rec


def run_one(tmp_path, record, cached=None):
    c = tmp_path / "cache"
    p = c / "fundamentals" / "AAA.json"
    if cached is not None:
        write_json(p, cached)
    before = p.read_bytes() if p.exists() else None
    rc = weekly.main(["--cache", str(c), "--universe", universe(tmp_path, ("AAA",))],
                     fetch=lambda t, k: record, refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    return rc, p, before


def test_partial_failure_keeps_good_file_bytes(tmp_path, capsys):
    rc, p, before = run_one(tmp_path, partial(), GOOD)
    assert p.read_bytes() == before
    assert rc == 1 and "0 refreshed" in capsys.readouterr().out


def test_partial_failure_without_cache_is_saved(tmp_path):
    rc, p, _ = run_one(tmp_path, partial())
    assert rc == 0 and json.loads(p.read_text(encoding="utf-8"))["fetched"] == "2026-12-06"


def test_piotroski_failure_kept_when_cache_had_score(tmp_path):
    rec = partial(errors={"piotroski": "x"}, base={"fv": 11.0}, roic={"r": 0.2}, piotroski=None)
    _, p, before = run_one(tmp_path, rec, GOOD)
    assert p.read_bytes() == before


def test_piotroski_failure_saved_when_cache_had_null(tmp_path):
    rec = partial(errors={"piotroski": "x"}, base={"fv": 11.0}, roic={"r": 0.2}, piotroski=None)
    rc, p, _ = run_one(tmp_path, rec, dict(GOOD, piotroski=None))
    assert rc == 0 and json.loads(p.read_text(encoding="utf-8"))["fetched"] == "2026-12-06"


def test_negative_fcf_sentinel_is_data_not_failure(tmp_path):
    rec = partial(errors={}, base="negative free cash flow")
    rc, p, _ = run_one(tmp_path, rec, GOOD)
    assert rc == 0 and json.loads(p.read_text(encoding="utf-8"))["base"] == "negative free cash flow"


def test_weekly_refreshes_the_stalest_records_first(tmp_path):
    c = tmp_path / "cache"
    for t, fetched in (("AAA", "2026-12-05"), ("CCC", "2026-11-01"), ("DDD", "2026-11-29")):
        write_json(c / "fundamentals" / f"{t}.json",
                   {"ticker": t, "kind": "stock", "fetched": fetched, "errors": {},
                    "extra": {"dividends_12m": 1.0}})
    # BBB has no record, EEE's record has no readable date: both go before every dated record
    write_json(c / "fundamentals" / "EEE.json", {"ticker": "EEE", "kind": "stock", "errors": {},
                                                 "extra": {"dividends_12m": 1.0}})
    rec = Rec()
    weekly.main(["--cache", str(c),
                 "--universe", universe(tmp_path, ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF"))],
                fetch=rec, refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    assert rec.calls == ["BBB", "EEE", "FFF", "CCC", "DDD", "AAA"]       # ties keep file order


def test_weekly_puts_a_malformed_fetched_stamp_first_not_last(tmp_path):
    c = tmp_path / "cache"
    stamps = {"AAA": "2026-12-05", "CCC": "2026-11-01", "GGG": "n/a", "HHH": 20261201,
              "III": "2026-13-45", "JJJ": "2026-12-5", "KKK": ""}
    for t, fetched in stamps.items():
        write_json(c / "fundamentals" / f"{t}.json",
                   {"ticker": t, "kind": "stock", "fetched": fetched, "errors": {},
                    "extra": {"dividends_12m": 1.0}})
    rec = Rec()
    names = ("AAA", "GGG", "CCC", "HHH", "BBB", "III", "JJJ", "KKK")
    weekly.main(["--cache", str(c), "--universe", universe(tmp_path, names)],
                fetch=rec, refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    # every unreadable stamp (and BBB, with no record) goes before the dated ones, in file order
    assert rec.calls == ["GGG", "HHH", "BBB", "III", "JJJ", "KKK", "CCC", "AAA"]


def test_weekly_resumes_where_a_cut_off_run_stopped(tmp_path):
    c, u = str(tmp_path / "cache"), universe(tmp_path, ("AAA", "BBB", "CCC"))

    class Stops(Rec):
        def __call__(self, t, kind):
            if len(self.calls) == 1:
                raise KeyboardInterrupt            # the runner's time limit ends the process
            return super().__call__(t, kind)

    first = Stops()
    try:
        weekly.main(["--cache", c, "--universe", u], fetch=first, refresh=noop_refresh, env={},
                    sleep=NO_SLEEP)
    except KeyboardInterrupt:
        pass
    assert first.calls == ["AAA"]
    second = Rec()
    weekly.main(["--cache", c, "--universe", u], fetch=second, refresh=noop_refresh, env={},
                sleep=NO_SLEEP)
    assert second.calls[:2] == ["BBB", "CCC"]


HIST_OLD = dict(GOOD, extra={"dividends_12m": 1.0, "ex_dividends": ["2026-06-01"], "splits": [],
                             "earnings_dates": ["2026-10-29"]})


def test_weekly_history_failure_keeps_cached_lists(tmp_path):
    new = dict(GOOD, fetched="2026-12-06", errors={"earnings_dates": "x"},
               extra={"dividends_12m": 1.1, "ex_dividends": ["2026-06-01", "2026-09-01"],
                      "splits": [], "earnings_dates": None})
    rc, p, _ = run_one(tmp_path, new, HIST_OLD)
    got = json.loads(p.read_text(encoding="utf-8"))
    assert rc == 0 and got["fetched"] == "2026-12-06"                    # the rest is refreshed
    assert got["extra"]["earnings_dates"] == ["2026-10-29"]             # cached list kept
    assert got["extra"]["ex_dividends"] == ["2026-06-01", "2026-09-01"]  # fresh list taken
    assert got["errors"] == {"earnings_dates": "x"}


def test_weekly_fresh_lists_replace_cached_ones(tmp_path):
    new = dict(GOOD, fetched="2026-12-06",
               extra={"dividends_12m": 1.1, "ex_dividends": [], "splits": ["2026-11-01"],
                      "earnings_dates": ["2026-12-01"]})
    rc, p, _ = run_one(tmp_path, new, HIST_OLD)
    got = json.loads(p.read_text(encoding="utf-8"))
    assert rc == 0
    assert got["extra"]["ex_dividends"] == []                 # an empty list is a real answer
    assert got["extra"]["splits"] == ["2026-11-01"]
    assert got["extra"]["earnings_dates"] == ["2026-12-01"]


ETF_V1 = ("dividends_12m", "expense_ratio_pct", "total_assets", "next_earnings", "ex_dividend",
          "last_split")
ETF_OLD = {"ticker": "AAA", "kind": "etf", "fetched": "2026-11-29", "errors": {},
           "extra": {"dividends_12m": 1.0, "expense_ratio_pct": 0.1, "total_assets": 5.0,
                     "next_earnings": None, "ex_dividend": None, "last_split": None,
                     "ex_dividends": ["2026-06-01"], "splits": [], "earnings_dates": []}}


def etf_new(**history):
    extra = dict.fromkeys(ETF_V1)
    extra.update(history)
    return {"ticker": "AAA", "kind": "etf", "fetched": "2026-12-06", "errors": {"info": "x"},
            "extra": extra}


def run_etf(tmp_path, record, cached):
    c = tmp_path / "cache"
    p = c / "fundamentals" / "AAA.json"
    write_json(p, cached)
    before = p.read_bytes()
    u = tmp_path / "universe.csv"
    u.write_text("ticker,name,kind\nAAA,AAA Inc,etf\n", encoding="utf-8")
    weekly.main(["--cache", str(c), "--universe", str(u)], fetch=lambda t, k: record,
                refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    return p, before


def test_weekly_etf_with_only_empty_history_lists_is_not_data(tmp_path):
    for hist in ({"earnings_dates": []}, {"ex_dividends": [], "splits": []},
                 {"ex_dividends": [], "splits": [], "earnings_dates": []}):
        p, before = run_etf(tmp_path, etf_new(**hist), ETF_OLD)
        assert p.read_bytes() == before


def test_weekly_etf_with_real_data_and_empty_history_is_accepted(tmp_path):
    new = etf_new(ex_dividends=[], splits=[], earnings_dates=[])
    new["extra"]["dividends_12m"] = 1.2
    p, before = run_etf(tmp_path, new, ETF_OLD)
    assert json.loads(p.read_text(encoding="utf-8"))["fetched"] == "2026-12-06"


def test_weekly_old_cache_without_history_takes_the_new_lists(tmp_path):
    new = dict(GOOD, fetched="2026-12-06",
               extra={"dividends_12m": 1.1, "ex_dividends": ["2026-09-01"], "splits": [],
                      "earnings_dates": ["2026-12-01"]})
    rc, p, _ = run_one(tmp_path, new, GOOD)
    got = json.loads(p.read_text(encoding="utf-8"))
    assert rc == 0 and got["extra"]["ex_dividends"] == ["2026-09-01"]
    assert got["extra"]["splits"] == [] and got["extra"]["earnings_dates"] == ["2026-12-01"]


def test_weekly_counts_stocks_without_an_earnings_history(tmp_path, capsys):
    u = tmp_path / "universe.csv"
    u.write_text("ticker,name,kind\nAAA,AAA Inc,stock\nBBB,BBB Inc,stock\nETF1,ETF1 Fund,etf\n",
                 encoding="utf-8")

    def fetch(t, kind):
        extra = {"dividends_12m": 1.0, "ex_dividends": [], "splits": []}
        if t == "AAA":
            extra["earnings_dates"] = ["2026-10-29"]
        return {"ticker": t, "kind": kind, "fetched": "2026-12-06", "errors": {},
                "extra": extra}

    rc = weekly.main(["--cache", str(tmp_path / "c"), "--universe", str(u)], fetch=fetch,
                     refresh=noop_refresh, env={}, sleep=NO_SLEEP)
    lines = capsys.readouterr().out.splitlines()
    assert rc == 0 and len(lines) == 2
    assert lines[1] == "weekly: earnings history missing for 1 of 2 stocks"


def test_a_record_from_half_way_through_a_split_keeps_the_old_file(tmp_path):
    def rec(fetched, close, shares):
        return {"ticker": "AAA", "kind": "stock", "fetched": fetched, "errors": {},
                "price_marks": {"closes": {"2026-11-27": close}, "splits": {}}, "extra": {"dividends_12m": 1.0, "shares": shares}}

    path = tmp_path / "c" / "fundamentals" / "AAA.json"
    old = rec("2026-11-28", 100.0, 5.0)
    write_json(path, old)
    for new, kept in ((rec("2026-12-05", 10.0, 5.0), old), (rec("2026-12-05", 100.0, 50.0), old),
                      (rec("2026-12-05", 10.0, 50.0), None)):
        weekly.main(["--cache", str(tmp_path / "c"), "--universe", universe(tmp_path, ("AAA",))],
                    fetch=lambda t, kind: new, refresh=noop_refresh, env={}, sleep=NO_SLEEP)
        assert json.loads(path.read_text(encoding="utf-8")) == (kept or new)
