import numpy as np
import pandas as pd
import pytest

from core.data.prices import load_closes


def series(n, start="2025-01-01", scale=1.0):
    idx = pd.bdate_range(start, periods=n)
    return pd.Series((np.arange(n) + 100.0) * scale, index=idx, name="close")


def test_first_fetch_is_cached(tmp_path):
    s, fresh = load_closes("aaa", tmp_path, fetch=lambda t: series(300))
    assert fresh and len(s) == 300
    assert (tmp_path / "AAA.csv").read_text(encoding="utf-8").startswith("date,close\n")


def test_closes_reused_when_fetch_fails(tmp_path):
    first = series(300)
    load_closes("AAA", tmp_path, fetch=lambda t: first)

    def down(t):
        raise RuntimeError("down")

    s, fresh = load_closes("AAA", tmp_path, fetch=down)
    assert not fresh and len(s) == 300 and s.iloc[-1] == pytest.approx(first.iloc[-1])
    assert load_closes("ZZZ", tmp_path, fetch=down) == (None, False)
    assert load_closes("AAA", tmp_path, fetch=lambda t: series(0))[1] is False


def test_refetch_replaces_cache_whole(tmp_path):
    first = series(300)
    load_closes("AAA", tmp_path, fetch=lambda t: first)
    second = series(301, scale=0.5)    # split-style re-adjustment: every close halves, one day added
    s, fresh = load_closes("AAA", tmp_path, fetch=lambda t: second)
    assert fresh and len(s) == 301 and s.iloc[0] == pytest.approx(first.iloc[0] / 2)
    again, _ = load_closes("AAA", tmp_path, fetch=lambda t: (_ for _ in ()).throw(RuntimeError()))
    assert len(again) == 301 and again.iloc[0] == pytest.approx(first.iloc[0] / 2)


def test_older_response_does_not_replace(tmp_path):
    load_closes("AAA", tmp_path, fetch=lambda t: series(300))
    s, fresh = load_closes("AAA", tmp_path, fetch=lambda t: series(290))
    assert not fresh and len(s) == 300


def test_junk_ticker_refused_before_any_fetch(tmp_path):
    def fetch(t):
        raise AssertionError("fetched")

    with pytest.raises(ValueError):
        load_closes("../x", tmp_path, fetch=fetch)


def _cached(tmp_path):
    first = series(300)
    load_closes("AAA", tmp_path, fetch=lambda t: first)
    return first


@pytest.mark.parametrize("content", ["foo,bar\n1,2\n", "", "date\n2026-01-01\n"])
def test_corrupt_cache_counts_as_no_cache(tmp_path, content):
    (tmp_path / "AAA.csv").write_text(content, encoding="utf-8")

    def down(t):
        raise RuntimeError("down")

    assert load_closes("AAA", tmp_path, fetch=down) == (None, False)
    s, fresh = load_closes("AAA", tmp_path, fetch=lambda t: series(50))
    assert fresh and len(s) == 50


def _bad_series(kind):
    s = series(310)
    if kind == "nan":
        s.iloc[100] = float("nan")
    elif kind == "inf":
        s.iloc[100] = float("inf")
    elif kind == "zero":
        s.iloc[100] = 0.0
    elif kind == "negative":
        s.iloc[100] = -1.0
    elif kind == "unsorted":
        s = s.iloc[::-1]
    elif kind == "duplicated":
        s = pd.concat([s, s.iloc[[-1]]])
    return s


@pytest.mark.parametrize("kind", ["nan", "inf", "zero", "negative", "unsorted", "duplicated"])
def test_invalid_response_does_not_replace(tmp_path, kind):
    first = _cached(tmp_path)
    s, fresh = load_closes("AAA", tmp_path, fetch=lambda t: _bad_series(kind))
    assert not fresh and len(s) == 300 and s.iloc[-1] == pytest.approx(first.iloc[-1])


class _FakeTicker:
    """Stands in for yfinance.Ticker: .history returns a frame with a repeated final date."""

    def __init__(self, symbol):
        self.symbol = symbol

    def history(self, period, auto_adjust):
        idx = pd.DatetimeIndex(["2026-12-02 00:00", "2026-12-03 00:00", "2026-12-04 00:00",
                                "2026-12-04 09:35"]).tz_localize("America/New_York")
        return pd.DataFrame({"Close": [10.0, 11.0, 12.0, 12.5]}, index=idx)


def test_download_closes_keeps_the_last_row_per_date(monkeypatch):
    import yfinance
    from core.data.prices import _sane, download_closes
    monkeypatch.setattr(yfinance, "Ticker", _FakeTicker)
    s = download_closes("SPY")
    assert list(s.index.strftime("%Y-%m-%d")) == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert s.index.is_unique and _sane(s)
    assert s.iloc[-1] == 12.5 and s.name == "close"
