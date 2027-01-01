"""Local mode when a price fetch fails and an older price file is there: the ticker is shown from the
file and asked for again. Offline; the fake fetchers and the clock of tests/test_local.py.
"""

import threading
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

import test_local as tl
from core.data.prices import _write
from test_local import NY, Clock, Env, Gate, Rec, crypto, get_in_thread, ticker

FUNDS = [("ETF1", "bitcoin"), ("QQQ", "ether")]


class Source(Rec):
    """Rec whose failing tickers can be changed between two requests: `down` is a set."""

    def __init__(self, down=(), world=None):
        super().__init__(world=dict(tl.WORLD if world is None else world))
        self.down = set(down)

    def closes(self, t):
        self.closes_calls.append(t)
        if t in self.down or t not in self.world:
            raise RuntimeError("no answer")
        return self.world[t].copy()


def start(tmp_path, rec, old=(), at=None, last="2026-12-04", **more):
    """A server whose price files of the tickers `old` end on `last`, a Friday."""
    clock = Clock(at or tl.TUE)
    e = Env(tmp_path, rec=rec, clock=clock, **more)
    for t in old:
        _write(e.cache / f"{t}.csv", rec.world[t][:last])
    return e, clock


def as_of(e, t="AAA"):
    body = ticker(e.client, t).json()
    assert body["ok"] is True
    return body["as_of"]


# ---- asked for again

def test_a_ticker_shown_from_its_old_file_gets_its_new_prices_after_a_minute(tmp_path):
    rec = Source(down={"AAA"})
    e, clock = start(tmp_path, rec, ["AAA"])
    old = ticker(e.client, "AAA").json()
    assert old["ok"] is True and old["as_of"] == "2026-12-04"
    rec.down.clear()
    clock.advance(59)
    assert as_of(e) == "2026-12-04" and rec.closes_calls.count("AAA") == 1
    clock.advance(1)
    new = ticker(e.client, "AAA").json()
    assert new["as_of"] == "2026-12-07" and new["price"] == float(rec.world["AAA"]["2026-12-07"])
    clock.advance(3600)
    assert ticker(e.client, "AAA").json() == new and rec.closes_calls.count("AAA") == 2
    other, _clock = start(tmp_path / "other", Source())
    assert new == ticker(other.client, "AAA").json()         # the range too: none is left from the old closes


def test_a_source_that_stays_down_is_asked_once_a_minute_and_the_old_prices_stay(tmp_path):
    rec = Source(down={"AAA"})
    e, clock = start(tmp_path, rec, ["AAA"])
    first = ticker(e.client, "AAA").json()
    for _ in range(12):                                     # four minutes
        clock.advance(20)
        assert ticker(e.client, "AAA").json() == first
    assert rec.closes_calls.count("AAA") == 5
    (e.cache / "AAA.csv").unlink()                          # shown once, it stays for the session
    clock.advance(60)
    assert ticker(e.client, "AAA").json() == first


def test_a_coin_is_asked_for_again_when_it_lacks_its_last_whole_day(tmp_path):
    coin = tl._series(40, pd.date_range("2025-01-01", "2026-12-08"))
    rec = Source(down={"BTC-USD"}, world={**tl.WORLD, "BTC-USD": coin})
    sunday = datetime(2026, 12, 6, 11, 0, tzinfo=NY)        # the last session is Friday's, not the coin's
    e, clock = start(tmp_path, rec, ["BTC-USD"], at=sunday, last="2026-12-04")
    assert as_of(e, "BTC-USD") == "2026-12-04"
    rec.down.clear()
    clock.advance(61)
    assert as_of(e, "BTC-USD") == "2026-12-05"


def test_the_funds_table_gets_a_fund_back(tmp_path):
    rec = Source(down={"ETF1"})
    e, clock = start(tmp_path, rec, ["ETF1"], crypto_funds=FUNDS)
    assert [f["ticker"] for f in crypto(e.client).json()["funds"]] == ["QQQ"]
    rec.down.clear()
    clock.advance(61)
    assert [f["ticker"] for f in crypto(e.client).json()["funds"]] == ["ETF1", "QQQ"]
    calls = list(rec.closes_calls)
    clock.advance(61)
    assert len(crypto(e.client).json()["funds"]) == 2 and rec.closes_calls == calls


def test_a_fund_table_built_from_old_prices_meanwhile_is_not_kept(tmp_path, monkeypatch):
    """The funds request has built the old fund and not stored it yet when the fund's own request
    brings the new prices."""
    rec = Source(down={"ETF1"})
    e, clock = start(tmp_path, rec, ["ETF1"], crypto_funds=FUNDS[:1])
    real, done = tl.server.json.loads, []

    def loads(text):
        out = real(text)
        if not done and isinstance(out, dict) and out.get("ticker") == "ETF1":
            done.append(True)
            rec.down.clear()
            clock.advance(61)
            other, box = get_in_thread(e.app, "/data/tickers/ETF1.json")
            other.join(10)
            assert real(box["r"].text)["as_of"] == "2026-12-07"
        return out

    monkeypatch.setattr(tl.server.json, "loads", loads)
    assert crypto(e.client).json()["funds"] == [] and done
    assert [f["ticker"] for f in crypto(e.client).json()["funds"]] == ["ETF1"]


# ---- as before

def test_a_new_session_asks_at_once(tmp_path):
    rec = Source(down={"AAA"})
    e, clock = start(tmp_path, rec, ["AAA"], at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    assert as_of(e) == "2026-12-04"
    rec.down.clear()
    clock.advance(15)
    assert as_of(e) == "2026-12-08"


def test_a_fetch_that_fails_after_its_session_has_ended_does_not_hold_back_the_next(tmp_path):
    rec = Source(down={"AAA"})
    gate = Gate(rec, closes={"AAA"})
    e, clock = start(tmp_path, rec, ["AAA"], at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    e.client.get("/data/index.json")
    slow, box = get_in_thread(e.app, "/data/tickers/AAA.json")
    assert gate.entered.wait(10)
    clock.advance(15)
    e.client.get("/data/index.json")                        # the new session's inputs are there
    gate.open.set()
    slow.join(10)
    assert box["r"].json()["as_of"] == "2026-12-04"
    rec.down.clear()
    assert as_of(e) == "2026-12-08"


def test_a_ticker_without_a_price_file_keeps_its_hold_over_a_new_session(tmp_path):
    rec = Source(down={"AAA"})
    e, clock = start(tmp_path, rec, at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    assert ticker(e.client, "AAA").json()["ok"] is False
    clock.advance(15)
    assert ticker(e.client, "AAA").json()["ok"] is False and rec.closes_calls.count("AAA") == 1
    rec.down.clear()
    clock.advance(46)
    assert as_of(e) == "2026-12-08"


def test_a_failed_fetch_with_an_up_to_date_file_is_not_repeated(tmp_path):
    rec = Source(down={"AAA"})
    e, clock = start(tmp_path, rec, ["AAA"], last="2026-12-07")
    assert as_of(e) == "2026-12-07"
    clock.advance(3600)
    assert as_of(e) == "2026-12-07" and rec.closes_calls.count("AAA") == 1


def test_an_answer_that_lacks_the_last_session_is_not_asked_for_again(tmp_path):
    rec = Source(world={**tl.WORLD, "AAA": tl.WORLD["AAA"][:"2026-12-04"]})
    e, clock = start(tmp_path, rec)
    assert as_of(e) == "2026-12-04"
    clock.advance(3600)
    assert as_of(e) == "2026-12-04" and rec.closes_calls.count("AAA") == 1


def test_a_mark_of_an_ended_session_does_not_reach_a_measure_of_the_next(tmp_path, monkeypatch):
    """The measure could not be prepared in the first session, and its own request found the old file."""
    rec = Source(down={"IBIT"}, world={**tl.WORLD, "IBIT": tl._series(32, tl.WORLD["SPY"].index)})
    real, seen = tl.server.prepare_shared, []

    def prepare(*args, **kwargs):
        shared = real(*args, **kwargs)
        if not seen:
            shared.closes.pop("IBIT")
        seen.append(shared)
        return shared

    monkeypatch.setattr(tl.server, "prepare_shared", prepare)
    e, clock = start(tmp_path, rec, ["IBIT"], at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    assert as_of(e, "IBIT") == "2026-12-04"
    rec.down.clear()
    clock.advance(15)
    assert as_of(e, "IBIT") == "2026-12-08" and len(seen) == 2
    calls = rec.closes_calls.count("IBIT")
    clock.advance(61)
    assert as_of(e, "IBIT") == "2026-12-08" and rec.closes_calls.count("IBIT") == calls


@pytest.mark.parametrize("with_file", [True, False])
@pytest.mark.parametrize("proxy, panel", [("IBIT", "crypto"), ("IEF", "rates")])
def test_a_measure_is_shown_with_the_prices_its_fits_use(tmp_path, proxy, panel, with_file):
    """The measure's own request fails just before the session ends, then a new session that loads it: its closes are not
    fetched a second time, or the page would show other closes than the ones behind the fits."""
    days = tl.WORLD["SPY"].index
    swing = pd.Series(100 * np.cumprod(np.where(np.arange(len(days)) % 2, 1.01, 0.99)), index=days)
    rec = Source(down={proxy}, world={**tl.WORLD, "SPY": swing, proxy: swing.copy()})
    e, clock = start(tmp_path, rec, [proxy] if with_file else [],
                     at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    e.client.get("/data/index.json")
    ticker(e.client, proxy)
    rec.down.clear()
    clock.advance(15)
    e.client.get("/data/index.json")                        # loads SPY and the measure
    calls = rec.closes_calls.count(proxy)
    rec.world[proxy].iloc[-1] *= 1.05                       # the source changes its last close
    clock.advance(62)
    assert ticker(e.client, proxy).json()["price"] == float(swing.iloc[-1])
    assert rec.closes_calls.count(proxy) == calls
    fit = ticker(e.client, "SPY").json()["panels"][panel]["fit"]
    assert round(next(v for k, v in fit.items() if k.startswith("beta_rates")), 6) == 1.0


def test_a_measures_request_that_fails_after_the_new_session_loaded_it(tmp_path):
    rec = Source(down={"IBIT"}, world={**tl.WORLD, "IBIT": tl._series(32, tl.WORLD["SPY"].index)})
    inner, entered, go_on = rec.closes, threading.Event(), threading.Event()

    def closes(t):
        """The second request for the measure waits, and then fails although the source is back."""
        if t == "IBIT" and rec.closes_calls.count("IBIT") == 1:
            rec.closes_calls.append(t)
            entered.set()
            assert go_on.wait(10)
            raise RuntimeError("no answer")
        return inner(t)

    rec.closes = closes
    e, clock = start(tmp_path, rec, at=datetime(2026, 12, 8, 16, 29, 50, tzinfo=NY))
    e.client.get("/data/index.json")                        # the measure is missing in this session
    slow, box = get_in_thread(e.app, "/data/tickers/IBIT.json")
    assert entered.wait(10)
    rec.down.clear()
    clock.advance(15)
    e.client.get("/data/index.json")                        # the new session has it
    go_on.set()
    slow.join(10)
    assert box["r"].json()["ok"] is False
    shown = float(rec.world["IBIT"].iloc[-1])
    rec.world["IBIT"].iloc[-1] *= 1.05
    clock.advance(62)
    assert ticker(e.client, "IBIT").json()["price"] == shown and rec.closes_calls.count("IBIT") == 3
