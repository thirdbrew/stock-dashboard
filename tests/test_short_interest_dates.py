"""The short-interest days count business days: weekdays that are not holidays in
config/calendar.csv. Offline: a fake FINRA host has one file per settlement day and answers 403
for any other name, as the real one does."""

import io
import tempfile
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from core.data.short_interest import load_short_interest
from core.events.calendar import holidays, load_calendar, market_events
from core.metrics import fair_value, squeeze_radar as sr

ROWS = load_calendar(Path(__file__).resolve().parent.parent / "config" / "calendar.csv")
# the 15th and the last day of the month, or the business day before: 2027-02-15 is Washington's
# Birthday, 2027-05-31 is Memorial Day and 2028-04-14 is Good Friday
SETTLED = ["2027-01-15", "2027-01-29", "2027-02-12", "2027-02-26", "2027-03-15", "2027-03-31",
           "2027-04-15", "2027-04-30", "2027-05-14", "2027-05-28", "2027-06-15", "2027-06-30",
           "2027-07-15", "2027-07-30", "2027-08-13", "2027-08-31", "2028-03-15", "2028-03-31",
           "2028-04-13", "2028-04-28"]


@pytest.fixture
def finra(monkeypatch, tmp_path):
    """The fake host; returns the names it was asked for."""
    asked = []

    def urlopen(req, timeout=None):
        asked.append(req.full_url.rsplit("/", 1)[1])
        for s in SETTLED:
            if asked[-1] == f"shrt{s.replace('-', '')}.csv":
                return io.BytesIO(
                    "symbolCode|issueName|marketClassCode|currentShortPositionQuantity|"
                    "averageDailyVolumeQuantity|daysToCoverQuantity|changePercent|settlementDate\n"
                    f"AAA|Alpha Co|NYSE|2000000|1000000|2.0|0.0|{s}\n".encode())
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", None, None)

    monkeypatch.setattr(sr.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))     # the radar's download folder
    return asked


# ---- the file the figures come from -------------------------------------

@pytest.mark.parametrize("today,settlement", [
    (date(2027, 2, 24), "2027-02-12"), (date(2027, 3, 8), "2027-02-12"),
    (date(2027, 6, 9), "2027-05-28"), (date(2028, 4, 25), "2028-04-13"),
])
def test_the_newest_file_is_found_when_a_holiday_moves_the_settlement_day(finra, tmp_path, today,
                                                                          settlement):
    v, fresh = load_short_interest(today, tmp_path / "cache")
    assert fresh and v["settlement"] == settlement, f"asked for {finra}"


@pytest.mark.parametrize("today,settlement", [
    (date(2027, 2, 12), "2027-01-29"), (date(2027, 2, 23), "2027-01-29"),
    (date(2027, 4, 1), "2027-03-15"), (date(2027, 8, 30), "2027-08-13"),
])
def test_the_newest_file_is_found_when_no_holiday_moves_it(finra, tmp_path, today, settlement):
    v, fresh = load_short_interest(today, tmp_path / "cache")
    assert fresh and v["settlement"] == settlement, f"asked for {finra}"


def test_an_unreadable_calendar_still_finds_a_file(finra, tmp_path, monkeypatch):
    bad = tmp_path / "calendar.csv"
    bad.write_text("not,a,calendar\n", encoding="utf-8")
    monkeypatch.setattr(fair_value, "CALENDAR_FILE", bad)
    v, fresh = load_short_interest(date(2027, 4, 1), tmp_path / "cache")
    assert fresh and v["settlement"] == "2027-03-15"


# ---- the publication days the page lists --------------------------------

def published(today, settlement):
    label = f"Short interest published (settlement {settlement})"
    return [e["date"] for e in market_events(today, ROWS) if e["label"] == label]


@pytest.mark.parametrize("today,settlement,day", [
    (date(2026, 12, 28), "2026-12-31", "2027-01-12"),       # New Year's Day in between
    (date(2027, 2, 16), "2027-02-12", "2027-02-24"),        # the 15th itself is a holiday
    (date(2027, 12, 16), "2027-12-15", "2027-12-27"),       # 2027-12-24 is a holiday
])
def test_the_page_lists_the_seventh_business_day(today, settlement, day):
    assert published(today, settlement) == [day]


def test_the_page_date_with_no_holiday_in_between():
    assert published(date(2027, 3, 1), "2027-02-26") == ["2027-03-09"]


def test_no_publication_day_is_a_market_holiday():
    ev = market_events(date(2026, 12, 28), ROWS, days=700)
    days = {e["date"] for e in ev if e["kind"] == "SHORT_INTEREST"}
    assert days and not days & {d.isoformat() for d in holidays(ROWS)}
