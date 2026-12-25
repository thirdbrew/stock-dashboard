"""Cheap checks on the two documents a newcomer reads first."""

import re
from pathlib import Path

from local.server import PRIVATE_ENV

ROOT = Path(__file__).resolve().parent.parent
HANDOFF = ROOT / "docs" / "HANDOFF.md"
README = ROOT / "README.md"
ALLOWED_PHRASES = ("No buy or sell wording", "not a buy list")


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def test_handoff_exists_and_is_plain():
    raw = HANDOFF.read_bytes()
    assert raw.endswith(b"\n")
    assert b"\r" not in raw
    raw.decode("ascii")


def _flat(path: Path) -> str:
    return " ".join(_text(path).split())


def test_handoff_has_items_1_to_22():
    text = _text(HANDOFF)
    for n in range(1, 23):
        assert re.search(rf"^{n}\. ", text, re.M), f"item {n} is missing"


def test_handoff_has_no_local_paths_or_addresses():
    text = _text(HANDOFF)
    assert not re.search(r"[A-Za-z]:[\\/]", text)
    assert "/Users/" not in text
    assert "/home/" not in text
    for domain in re.findall(r"@([A-Za-z0-9.-]+)", text):
        assert domain == "users.noreply.github.com", domain


def test_readme_documents_local_mode():
    text = _text(README)
    assert "Running local mode" in text
    assert "python -m local.server" in text
    assert "127.0.0.1:8791" in text
    assert PRIVATE_ENV in text


def test_no_buy_or_sell_wording():
    for path in (HANDOFF, README):
        text = _text(path)
        for phrase in ALLOWED_PHRASES:
            text = text.replace(phrase, "")
        assert not re.search(r"\b(buy|sell)\b", text, re.I), path.name


def test_readme_says_up_to_eight_tickers_and_dashes_the_lines_beyond_the_third():
    text = " ".join(_text(README).split())
    assert text.count("up to eight") == 2
    assert "Compare up to eight stocks or ETFs" in text
    assert "a box to add a ticker (up to eight)" in text
    assert text.count("Lines beyond the third are dashed.") == 1


def test_readme_is_ascii():
    _text(README).encode("ascii")


def test_readme_says_the_blocked_file_is_public():
    text = " ".join(_text(README).split())
    assert "`config/blocked_tickers.txt` is a public file" in text
    assert "repository secret" in text and "private folder" in text


def test_handoff_says_what_the_push_did_and_what_is_still_switched_off():
    text = _flat(HANDOFF)
    assert "created EMPTY (no README, no license and no .gitignore of GitHub's own)" in text
    assert "The code is under the MIT license, in the LICENSE file." in text
    assert "GitHub Actions is switched off for the repository" in text
    assert "the first nightly run starts the forecast log" in text


def test_the_license_is_mit_and_the_readme_names_what_it_does_not_cover():
    assert _text(ROOT / "LICENSE").startswith("MIT License\n\nCopyright (c) 2026 ")
    section = _flat(README).split("## License", 1)[1]
    for phrase in ("MIT, see the LICENSE file", "`config/universe.csv`", "Wikipedia",
                   "Creative Commons Attribution-ShareAlike 4.0", "Chart.js", "yfinance",
                   "None are stored here", "personal use"):
        assert phrase in section, phrase


def test_handoff_schedule_is_utc_with_the_new_york_times():
    text = _flat(HANDOFF)
    assert "GitHub cron is UTC" in text and "shift by an hour with daylight saving" in text
    for stamp in ("03:15 UTC", "22:15 New York", "23:15", "15:00 UTC", "10:00 New York", "11:00"):
        assert stamp in text, stamp


def test_handoff_intro_stays_true_after_the_push():
    text = _flat(HANDOFF)
    assert "first public push and for running the site afterwards" in text


def test_readme_claims_only_what_the_code_keeps():
    text = _flat(README)
    assert "Rows are appended and committed before the next session opens" in text
    assert "the commit history shows when each row was added" in text
    assert "Every logged forecast is graded" in text and "Only the forecasts on a fixed grid are scored" in text
    assert "one date in every 5 sessions for the weekly band and one in every 21 for the monthly band" in text
    assert "The verdict is given per horizon" in text
    assert "The page address is added here after the first deployment." in text
    assert not re.search(r"https?://(?!127[.]0[.]0[.]1|en[.]wikipedia[.]org/|creativecommons[.]org/)", text)  # no address of the live page


def test_readme_method_section_matches_the_code():
    from core.forecast.bands import Z68, Z95
    from core.forecast.har import BASELINE_DAYS, HORIZONS, M_DAYS, W_DAYS, har_sigma
    from core.forecast.scorecard import DM_BAR, LOOK_MONTHS_FIRST, MIN_DATES, RULE
    import inspect
    text = _flat(README)
    assert "## Method" in _text(README)
    method = text.split("## Method", 1)[1].split("## Blocked tickers", 1)[0]
    window = inspect.signature(har_sigma).parameters["window"].default
    min_rows = inspect.signature(har_sigma).parameters["min_rows"].default
    assert (window, min_rows, W_DAYS, M_DAYS, BASELINE_DAYS, Z68, Z95) == (756, 252, 5, 22, 21, 0.87, 1.96)
    assert HORIZONS == (5, 21) and DM_BAR == 2.0 and MIN_DATES == 45
    assert LOOK_MONTHS_FIRST == (6, 12, 24) and RULE == "dm-1"
    for phrase in ("HAR regression", "squared daily log returns", "last 1 day, the last 5 days and "
                   "the last 22 days", "ordinary least squares with an intercept",
                   "last 756 usable rows", "fewer than 252 usable rows", "trailing 21-session baseline",
                   "`fallback`", "fewer than 22 closes", "normal and zero-drift", "z = 0.87", "z = 1.96",
                   "interval (Winkler) score", "alpha 0.05", "rounded to 6 decimals",
                   "recomputed from the two public files", "Survivorship", "grading only",
                   "`ungraded_matured`", "no direction and no drift", "no intraday data",
                   "normal tails", "Diebold-Mariano test described under the bar"):
        assert phrase in method, phrase


def test_readme_chart_section_matches_the_code():
    from build import MAX_RETURNS
    from core.forecast.cone import CONE_SESSIONS, MAX_BRACKETS
    from core.events.moves import MIN_REPORTS
    from panels.risk import SCRIPT
    assert (MAX_RETURNS, CONE_SESSIONS, MAX_BRACKETS, MIN_REPORTS) == (1260, 21, 12, 4)
    assert "CORR_WINDOW = 252" in SCRIPT
    text = _flat(README)
    chart = text.split("## The chart", 1)[1].split("## The bar for the scorecard", 1)[0]
    for phrase in ("growth of 100", "dividends reinvested (total return)", "no price levels",
                   "Local mode draws the adjusted close", "the next 21 sessions",
                   "two straight segments of cumulative variance", "never narrows",
                   "Only the 5- and 21-session ranges are logged and graded", "drawn for the eye",
                   "the last twelve monthly forecasts on the scoring grid",
                   "the median absolute two-session move", "from four reports on",
                   "as far back as the source's dates go",
                   "up to 1260 daily returns (about five years)", "the last 252 dates"):
        assert phrase in chart, phrase


def test_readme_allows_the_growth_line_but_no_price_levels():
    text = _flat(README)
    assert "with no price levels" in text


def test_handoff_covers_the_chart():
    text = _flat(HANDOFF)
    for phrase in ("8 to 10 requests per stock", "past Fed decision days",
                   "as far back as the source's dates go",
                   "refreshed once", "about a month after the first nightly run"):
        assert phrase in text, phrase


def test_readme_bar_section_states_the_dm_rule_exactly():
    from core.forecast.scorecard import DM_BAR, LOOK_MONTHS_FIRST, MIN_DATES, RULE
    assert (RULE, DM_BAR, MIN_DATES, LOOK_MONTHS_FIRST) == ("dm-1", 2.0, 45, (6, 12, 24))
    text = _flat(README)
    bar = text.split("## The bar for the scorecard", 1)[1].split("## Method", 1)[0]
    for phrase in (
            'The rule is named "dm-1" and was fixed before the first forecast was logged',
            "it does not change after the first forecast row is written",
            "Diebold-Mariano test",
            "6, 12 and 24 months after the first forecast date, then every 12 months",
            "every scored date whose outcome date is on or before the look date",
            "DM = mean(d) / sqrt(LRV / n)",
            "twice their autocovariances",
            "Newey-West",
            "at least 45 scored dates and DM is 2.0 or more",
            '"better than the baseline"', '"not shown to be better"',
            "A grade written late for a scored date whose outcome date is on or before the look "
            "still enters that look, so the figures of the latest look can change when such a "
            "grade arrives",
            "at about 252 sessions a year, the 5-session horizon has about 50 scored dates one year "
            "after the first forecast (49 in a year with fewer sessions), so its first look that "
            "can pass is the 12-month look",
            "about 12 scored dates a year, about 36 after three years and about 47 or 48 after "
            "four, so its first look that can pass is the 48-month look",
            "The test is one-sided, so the page never says \"worse\"",
            "covers equal and worse alike",
            "skewed score differences make that worse",
            "reduces this but does not remove it",
            "at most about 7 percent",
            "a large-sample figure, and looks in later years add to it",
            "turbulent dates weigh more than quiet ones",
            "fell back to the baseline contributes a difference of zero",
            "the page publishes no nightly test statistic"):
        assert phrase in bar, phrase
    assert bar.count("DM = ") == 1                       # one formula line, in plain text
    assert "$" not in bar and "\\" not in bar


def test_handoff_has_items_1_to_53_in_order():
    text = _text(HANDOFF)
    numbers = [int(n) for n in re.findall(r"^(\d+)\. ", text, re.M)]
    assert numbers == list(range(1, 54))


def test_readme_describes_the_page_and_installing():
    raw = _text(README)
    text = _flat(README)
    assert "## The page" in raw and "## Install on a phone" in raw
    page = text.split("## The page", 1)[1].split("## The chart", 1)[0]
    for phrase in ("Panels", "Dark", "Light", "one tab per panel", "remembered in the browser only",
                   "the symbol button focuses", "seven key figures"):
        assert phrase in page, phrase
    install = text.split("## Install on a phone", 1)[1].split("## The bar for the scorecard", 1)[0]
    for phrase in ("Add to Home Screen", "public site only", "the data could not be loaded"):
        assert phrase in install, phrase
    chart = text.split("## The chart", 1)[1].split("## Install on a phone", 1)[0]
    assert "own colour" in chart and "label" in chart and "more than 40" in chart
    assert "the CPI and jobs-report days share one" in chart
    for phrase in ("one chip for each chosen ticker", "the \"x\" button removes it",
                   "one tab per panel that is switched on",
                   "The \"Panels\" button opens a menu of tick-boxes",
                   "takes the device's light or dark setting when it opens",
                   "A theme taken from the device is not saved"):
        assert phrase in page, phrase
    assert "asks the network first for its shell" in install
    assert "uses the copy kept on the device when there is no connection" in install


def test_handoff_items_42_to_44_cover_installing():
    text = _flat(HANDOFF)
    for phrase in ("`SHELL` in `site/root/sw.js`", "`CACHE`", "`scripts/make_icons.py`",
                   "never edited by hand", "secure address", "no manifest and no service worker",
                   "touch icon", "raise the number in `CACHE`"):
        assert phrase in text, phrase


def _item(text: str, n: int) -> str:
    """The flattened text of HANDOFF item n, up to the next numbered item."""
    m = re.search(rf"^{n}\. (.*?)(?=^\d+\. |\Z)", text, re.M | re.S)
    assert m, f"item {n} is missing"
    return " ".join(m.group(1).split())


def test_readme_local_mode_says_what_a_slow_ticker_holds_up():
    text = _flat(README)
    local = text.split("## Running local mode", 1)[1].split("## Tests", 1)[0]
    assert ("While one ticker's data is slow to arrive, the server still answers for the other "
            "tickers, the index and the calendar; the page draws once every chosen ticker's file "
            "has arrived.") in local


def test_readme_install_and_theme_sentences_are_exact():
    text = _flat(README)
    install = text.split("## Install on a phone", 1)[1].split("## The bar for the scorecard", 1)[0]
    assert "the page, its own scripts and stylesheet, the manifest" in install
    assert ("Without a connection the page says the data could not be loaded, unless the browser "
            "itself still holds a recent copy of the data files, in which case the page shows that "
            "copy.") in install
    page = text.split("## The page", 1)[1].split("## The chart", 1)[0]
    assert "(dark when the browser cannot tell)" in page


def test_handoff_items_42_and_44_name_the_real_hazard_and_the_loopback_rule():
    text = _text(HANDOFF)
    item42 = _item(text, 42)
    assert "raise the number in `CACHE`" in item42
    assert "removes the old copies" in item42
    assert "at its next load with a connection either way" in item42
    assert "A name in `SHELL` that matches no file makes the worker's install fail without any message" in item42
    assert "installed copies then keep the old worker" in item42
    assert "check every name in `SHELL` against the built site after any change" in item42
    item44 = _item(text, 44)
    assert "does not register its worker when it is opened from a loopback address" in item44
    assert "leaves no worker behind" in item44
    assert "Local mode has no manifest and no service worker, by design." in item44


def test_handoff_things_to_know_cover_running_the_public_site():
    text = _flat(HANDOFF)
    for phrase in (
            "Actions logs of a public repository are public",
            "bare, comma-separated symbols",
            "`config/blocked_tickers.txt` is a public file",
            "visible as one missing row",
            "fails the output check every night",
            "git pull --rebase",
            "Never run `python build.py --mode public` in the real clone",
            "`--mode local`",
            "180-minute limit",
            "does not last",
            "rewrites every index row from the public list",
            "settled before the first nightly row exists",
            "repository's About box",
            "60 days without repository activity",
            "re-enable the schedule in the Actions tab",
            "`constraints.txt`",
            "five years",
            "about 560 price histories",
            "stale as-of dates"):
        assert phrase in text, phrase


def test_handoff_bar_item_says_settled():
    text = _flat(HANDOFF)
    assert 'rule "dm-1"' in text and "Diebold-Mariano" in text and "fixed look dates" in text
    assert "must not change after the first forecast row" in text
    assert "a floor of 45 scored dates" in text
    assert "The weekly band can first pass at its 12-month look" in text
    assert "the monthly band at its 48-month look (about four years)" in text


def test_handoff_says_looks_are_recomputed_and_suggests_an_append_only_file():
    text = _flat(HANDOFF)
    assert "Looks are recomputed each night from the public files, not stored." in text
    assert "writing each look's result to an append-only file" in text
    assert "a late grade can no longer change a look that was already shown" in text
    assert "Deciding this before the first look does not change the rule." in text


def test_handoff_branch_item_matches_the_guarded_commit_steps():
    text = _flat(HANDOFF)
    assert ("On another branch the commit steps are skipped, but the page would still be deployed "
            "from that branch's code, so run by hand only from `main`.") in text


RADAR_BANNED = re.compile(r"\b(buy|sell|buying|selling|squeeze|breakout|alert|signal)\b"
                          r"|price target", re.I)


def _radar_section() -> str:
    raw = _text(README)
    assert "\n## Radar\n" in raw
    assert raw.index("\n## The chart\n") < raw.index("\n## Radar\n")
    return " ".join(raw.split("\n## Radar\n", 1)[1].split("\n## ", 1)[0].split())


def test_readme_radar_section_matches_the_code():
    import build
    from core.metrics import fair_value, radar as metric
    from panels import radar as panel
    assert (metric.Z68, metric.Z95, metric.WINDOW_52W, metric.SOON_WEEKDAYS,
            metric.RISE_SESSIONS) == (0.87, 1.96, 252, 5, 5)
    assert build.RADAR_COMING_DAYS == 14
    section = _radar_section()
    assert panel.NOTE in section
    assert "computes nothing about what prices did afterwards" in section
    for number in ("0.87", "1.96", "252"):
        assert number in section, number
    for phrase in ("the last session's log return divided by the one-day sigma the model implied "
                   "before that session",
                   "the 5-session sigma over the square root of five",
                   "outside the 95% five-session range",
                   "highest or lowest adjusted close of the last 252 sessions",
                   "a yes or no",
                   "within five weekdays",
                   "twice running",
                   "top tenth",
                   "The Positioning tab",
                   "the next 14 days",
                   "`data/radar.json`",
                   "Local mode shows the chosen tickers' parts only",
                   "The bell",
                   "no line predicts",
                   "volume is not used",
                   "nothing is sent to a phone"):
        assert phrase in section, phrase
    # the list-wide file
    assert "holds only tickers whose data is as fresh as the build" in section
    assert "its own row on the tab still shows" in section
    assert "only the moves outside the 95% range, largest first" in section
    # what the tab lists, counts and leaves out
    for phrase in ("the monthly option expiry", "the S&P 500 quarterly rebalance",
                   "the days short interest is published", "counted from the site's as-of date",
                   "every dated event of the market calendar"):
        assert phrase in section, phrase
    assert ("days to cover is in the top tenth of the screened stocks in the short-interest file "
            "(the Positioning tab's percentile, 90 or higher)") in section
    assert fair_value.SI_WARN_PERCENTILE == 90.0
    assert ("The only frequencies it states are how often a condition was present in the history "
            "shown, and the share of tickers a model with exact ranges would put outside its "
            "ranges on an average day.") in section
    assert "its conditions are not listed until its prices are refreshed" in section
    assert "(as of" in section and "counts nothing" in section
    assert '"Earnings expected in the next 14 days"' in section
    assert f'"{panel.LIST_FAILED}"' in section
    assert panel.MOVES_HEAD in section
    assert "the local server's list-wide file is empty" in section
    assert "without skipping market holidays" in section
    # what the tab does not carry
    assert not RADAR_BANNED.search(section.replace(panel.NOTE, "")), RADAR_BANNED.findall(section)
    assert "signal" in section                    # only inside the fixed sentence
    assert section.count("signal") == panel.NOTE.count("signal")


def test_readme_counts_eleven_panels_and_keeps_the_panel_memory_sentence():
    text = _flat(README)
    assert "eleven switchable panels" in text
    page = text.split("## The page", 1)[1].split("## The chart", 1)[0]
    assert "Radar is the second tab, after Compare." in page
    assert ("A panel the browser has never seen starts switched on, and the eight panels that "
            "came before Radar keep the state the saved value gave them.") in page


def test_handoff_items_45_and_46_cover_radars_constants_and_fits():
    text = _text(HANDOFF)
    item45 = _item(text, 45)
    for phrase in ("`core/metrics/radar.py`", "`RADAR_MOVES_MAX`", "`RADAR_COMING_DAYS`",
                   "`build.py`", "from that night on", "nothing about the forecast log",
                   "`MOVES_HEAD`", "`WINDOW_DAYS`"):
        assert phrase in item45, phrase
    for phrase in ("`SI_WARN_PERCENTILE`", "`core/metrics/fair_value.py`", "the list-wide earnings "
                   "heading", "the nothing-dated line", "`RISE_SESSIONS`", "`EXPECTED`"):
        assert phrase in item45, phrase
    assert " ".join(item45.split()).endswith("Change the README's Radar section with them.")
    item46 = _item(text, 46)
    for phrase in ("`compute` in `panels/radar.py`", "three fits", "one, two and five sessions earlier",
                   "`price_levels` in `build.py`", "six fits per ticker per night in a public build",
                   "three in local mode"):
        assert phrase in item46, phrase
    assert "not where to look when the nightly job is slow" in " ".join(item46.split())


RATES_BANNED = re.compile(r"\b(buy|sell|buying|selling|signal|hedge|winner|loser|benefit|"
                          r"beneficiary|play|opportunity|should|will)\b|price target", re.I)


def _rates_section() -> str:
    raw = _text(README)
    assert "\n## Rates\n" in raw
    assert raw.index("\n## Radar\n") < raw.index("\n## Rates\n")
    return " ".join(raw.split("\n## Rates\n", 1)[1].split("\n## ", 1)[0].split())


def test_readme_rates_section_matches_the_code():
    import build
    from core.metrics import rates as metric
    from panels import rates as panel
    assert (metric.WINDOW, metric.MIN_SESSIONS) == (252, 120)
    section = _rates_section()
    assert panel.NOTE in section
    for number in ("252", "120"):
        assert number in section, number
    assert build.RATES_PROXY in section
    assert "does not say what a ticker does when rates change" in section
    for phrase in ("ordinary least squares", "daily log return", "an intercept",
                   "7-10 year Treasury fund", "the benchmark", "one factor",
                   "robust", "a t-statistic under about 2 in size is not distinguishable "
                   "from no relation", "R squared", "Fed decision days",
                   "absolute daily return", "past co-movement", "nothing about what the Fed does next",
                   "The fund's prices are loaded once per build, beside the benchmark's",
                   "the fund's own row in the fund list fetches its prices again"):
        assert phrase in section, phrase
    assert not RATES_BANNED.search(section), RATES_BANNED.findall(section)


def test_readme_rates_section_is_pinned_against_the_panel_texts():
    from panels import rates as panel
    section = _rates_section()
    assert panel.NO_FED in section and panel.NO_CALENDAR in section
    for phrase in ("for the same move of the market", "one fixed note", "at the usual 5% level",
                   "No price level is shown or published by this tab"):
        assert phrase in section, phrase
    assert not RATES_BANNED.search(section), RATES_BANNED.findall(section)


def test_handoff_items_47_and_48_cover_the_rates_measure():
    text = _text(HANDOFF)
    item47 = _item(text, 47)
    for phrase in ("`RATES_PROXY`", "`panels/__init__.py`", "`build.py`", "`WINDOW`",
                   "`MIN_SESSIONS`", "`core/metrics/rates.py`", "252", "maturity",
                   "must be changed by hand with them", '"about 250 sessions"',
                   '"eight unrelated rows"', "`MAX_TICKERS`", "`site/static/app.js`"):
        assert phrase in item47, phrase
    item48 = _item(text, 48)
    for phrase in ("the build goes on", "rates measure unavailable", "for every ticker",
                   "nothing else depends on it", "local mode", "not tried again"):
        assert phrase in item48, phrase


CRYPTO_BANNED = re.compile(r"\b(buy|sell|buying|selling|signal|hedge|winner|loser|benefit|"
                           r"beneficiary|play|opportunity|should|will|moon|dip|rally)\b|price target",
                           re.I)


def _crypto_section() -> str:
    raw = _text(README)
    assert "\n## Crypto\n" in raw
    assert raw.index("\n## Rates\n") < raw.index("\n## Crypto\n")
    return " ".join(raw.split("\n## Crypto\n", 1)[1].split("\n## ", 1)[0].split())


def test_readme_crypto_section_matches_the_code():
    import panels
    from panels import crypto as panel
    section = _crypto_section()
    assert panel.NOTE in section
    assert panels.CRYPTO_PROXY in section
    assert len(panels.CRYPTO_FUNDS) == 6
    for ticker, coin in panels.CRYPTO_FUNDS:
        assert re.search(rf"\b{ticker}\b", section), ticker
    for coin in {c for _t, c in panels.CRYPTO_FUNDS}:
        assert coin in section, coin
    for phrase in ("for the same move of the market", "it is not the ticker's plain direction",
                   "at the usual 5% level", "a partial coefficient", "shared history",
                   "data/crypto.json", "finished daily bars"):
        assert phrase in section, phrase
    for head in panel.FUND_HEADS + panel.FIT_HEADS:
        assert head in section, head
    for line in (panel.FUNDS_FAILED, panel.NO_FUNDS, panel.STALE_FUNDS,
                 panel.REASON_PROXY, panel.REASON_UNAVAILABLE):
        assert line in section, line
    assert panel.LOADING not in section
    assert not CRYPTO_BANNED.search(section), CRYPTO_BANNED.findall(section)


def test_the_fund_list_has_65_entries_and_the_readme_states_no_other_fund_count():
    from core.data.universe import ETFS
    assert len(ETFS) == 65
    text = _flat(README)
    for m in re.finditer(r"\b(\d+) (funds|ETFs) in the (fund )?list", text):
        assert m.group(1) == "65", m.group(0)


def test_readme_describes_colours_chips_tabs_and_wide_tables():
    text = _flat(README)
    page = text.split("## The page", 1)[1].split("## The chart", 1)[0]
    for phrase in ("A ticker has one colour in the chart and in the Compare bars",
                   "the focused ticker takes the accent colour",
                   "changing the focus redraws the open tab",
                   "At phone width the chips stay in one row that scrolls sideways",
                   "The active tab is scrolled into view in the tab strip",
                   "On a narrow screen a wide table scrolls sideways in its own box, and the text "
                   "around it stays in place"):
        assert phrase in page, phrase
    radar = text.split("## Radar", 1)[1].split("## Rates", 1)[0]
    assert ("under the heading \"Ex-dividend dates in the next 14 days\", the ex-dividend dates "
            "of the whole list") in radar


def test_handoff_items_49_and_50_cover_the_crypto_measure_and_file():
    text = _text(HANDOFF)
    item49 = _item(text, 49)
    for phrase in ("`CRYPTO_PROXY`", "`CRYPTO_FUNDS`", "`panels/__init__.py`", "`ETFS`",
                   "`core/data/universe.py`", "`config/universe.csv`", "252", '"about 250"',
                   '"eight unrelated rows"', "must be changed by hand with them",
                   "public build", "blocked list", "output check", "publishes nothing"):
        assert phrase in item49, phrase
    item50 = _item(text, 50)
    for phrase in ("`data/crypto.json`", "every public build", "local server", "on request",
                   "bitcoin measure unavailable", "not tried again until the session renews",
                   "16:30"):
        assert phrase in item50, phrase
    # the blocked measure is named by the ticker files, its own caption and (bitcoin) the funds file
    for phrase in ("by every ticker file", "by its own panel's caption",
                   "for the bitcoin measure, by the funds file"):
        assert phrase in item49, phrase
    # the bitcoin fund is also a row of the fund list: a failed measure load is fetched again by its row
    for phrase in ("`_closes_of`", "its row is missing from the funds table"):
        assert phrase in item50, phrase
    item48 = _item(text, 48)
    assert "`_closes_of`" in item48
    readme = _flat(README)
    assert "its row is missing from the funds table" in readme


def test_readme_says_local_mode_runs_from_the_repository_root():
    text = _flat(README)
    assert "Local mode runs from the repository root (`python -m local.server`)." in text


def test_readme_market_section_matches_the_code():
    text = _flat(README)
    section = text.split("## Market and Screener", 1)[1].split("## Install on a phone", 1)[0]
    data = (ROOT / "site" / "static" / "market_data.js").read_text(encoding="utf-8")
    periods = re.findall(r'\["[dm]\d+", "([^"]+)"\]', re.search(r"var PERIODS = (.*?);", data).group(1))
    assert periods == ["1 session", "5 sessions", "1 month", "3 months", "12 months"]
    assert ", ".join(periods[:4]) + " and " + periods[4] in section
    for phrase in ("`data/market.json`", "`#tickers`, `#market`, `#screener`", "not the index's", "squarified treemap",
                   "sizes compare within a sector only", "lacks the figure of one is left out",
                   "says nothing about what its price does next", "removes none"):
        assert phrase in section, phrase
    assert "seven steps" in section and len(re.findall(r'"--hm-|--hm-[du]\d: ', (ROOT / "site" / "static" / "style.css")
                                                       .read_text(encoding="utf-8"))) == 12
    presets = re.search(r"var PRESETS = \[(.*?)\n  \];", data, re.S).group(1)
    assert "Seven ready-made screens" in section and len(re.findall(r'\["[A-Z]', presets)) == 7


def test_handoff_items_51_to_53_name_what_the_code_has():
    import build
    from core.data import universe
    text = _text(HANDOFF)
    item51, item52, item53 = (_item(text, n) for n in (51, 52, 53))
    assert "`MARKET_FIELDS`" in item51 and "`MARKET_BIG`" in item51 and build.MARKET_BIG == 1e6
    data = (ROOT / "site" / "static" / "market_data.js").read_text(encoding="utf-8")
    for name in ("STEPS", "SECTORS", "FIGURES"):
        assert f"`{name}`" in item51 and f"var {name} = " in data, name
    assert "`ETF_GROUPS`" in item52 and len(universe.SECTORS) == 11 and '"Sector not known"' in data
    assert "`shares`" in item53 and "`shares_all`" in item53 and "no request except" in item53
    from core.metrics import valuation_lib
    assert (valuation_lib.ALL_CLASSES_LEAST, valuation_lib.ALL_CLASSES_MOST) == (0.98, 10.0)
    assert "between 0.98 and 10 times" in item53 and "`SHARE_CLASSES`" in item53
