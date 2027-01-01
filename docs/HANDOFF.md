# Handoff: the first public push and running the site afterwards

This is the owner's checklist for the first public push and for running the site afterwards. Run
every command from the repository root. The push itself is done (items 1 to 3). The site has not
been switched on, so the list goes on at item 4.

## Checklist

1. The commit identity is `thirdbrew` / `thirdbrew@users.noreply.github.com`. A fresh clone does
   not carry that setting, so set it there before the first commit.
2. The public GitHub repository was created EMPTY (no README, no license and no .gitignore of
   GitHub's own) in December 2026, and `main` was pushed to it.
3. The code is under the MIT license, in the LICENSE file. The last section of the README names
   what that license does not cover.
4. Add the repository secret `STOCKDASH_BLOCKED`.
5. In Settings, then Pages, set the source to "GitHub Actions".
6. GitHub Actions is switched off for the repository, so that no scheduled run could start before
   the secret of item 4 exists. After items 4 and 5, switch it on in Settings, then Actions, then
   General. From then on the schedules of item 8 run by themselves, and the first nightly run
   starts the forecast log and with it fixes the rule of item 29.
7. Run the "weekly" workflow by hand (it builds the universe and the fundamentals), then the
   "nightly" workflow. Check the page.
8. Confirm that the scheduled runs fire. GitHub cron is UTC, so the times shift by an hour with
   daylight saving. The nightly run is at 03:15 UTC, Tuesday to Saturday, which is 22:15 New York
   time in winter and 23:15 in summer, Monday to Friday nights. The weekly run is at 15:00 UTC
   on Saturdays, which is 10:00 New York time in winter and 11:00 in summer.
9. The forecast log starts with the first nightly run. The weekly band can first pass at its
   12-month look and the monthly band at its 48-month look (about four years).
10. Retype `config/calendar.csv` when the Federal Reserve, the Bureau of Labor Statistics and the
    NYSE publish next year's dates. The page warns 60 days ahead.
11. If Yahoo refuses the GitHub runners, the page shows stale `as_of` dates, not blanks. Decide
    then what to do.
12. Rerun the privacy scan before every push: `python scripts/privacy_scan.py --repo .` with
    `--forbidden <file>` naming your private list of forbidden strings.

## Things to know

13. The calendar file's Federal Reserve dates were typed on 2026-12-06 from the Fed's meeting
    calendar. Dates after the next meeting are tentative. On that day the page listed 2027 as
    eight meetings ending on 16-17 November, with 26-27 October marked "Monetary Policy Strategy
    Meeting" and no December meeting. Recheck the page before relying on those rows. The calendar
    now also holds past Fed decision days for the chart, typed from the Fed's pages and checked
    there, and they never need retyping.
14. A malformed `config/calendar.csv` does not fail the build: the page shows an empty calendar
    and a warning. The nightly job runs the tests first, though, and `tests/test_calendar.py` loads
    this file, so a malformed one stops that job: run the tests after editing it.
15. If a ticker is added to the blocked list after it already has rows in the public forecast
    log, the nightly build fails its own output check from then on, because the check scans
    `forecasts/`. That is deliberate. The choices then are to take the ticker off the list or to
    rewrite the log's history. Decide before adding a ticker that is already in the universe.
16. The public page and log hold returns, volatility, ratios and percent ranges, and a fund's
    assets and yearly fee, not quotes. That does not hide prices: anyone who knows one price can
    rebuild levels from the published daily returns, and the dividend yield does the same for a known
    dividend. If that matters, drop the `returns` arrays and the yield from the public output. The
    files now carry five years of returns, and dropping `returns` would also remove the chart.
17. Branch protection on `main` that blocks direct pushes would stop the nightly job from
    committing the forecast log. Leave `main` open to the GitHub Actions bot, or the log stops
    growing.
18. On another branch the commit steps are skipped, but the page would still be deployed from
    that branch's code, so run by hand only from `main`.
19. Local mode shows the last completed close, not an intraday price. The price cache never holds
    an unfinished session, by design, so a daytime run cannot leak a half-finished bar into the
    forecast log.
20. The chart library is loaded from a public CDN at a pinned version, and the page checks it
    against a fixed hash. The page has no other outside resource.
21. GitHub lets anyone who can open a pull request read the Actions cache of `main`, and this
    project's cache holds the fetched price histories, the company figures and the short-interest
    file. Before item 6 switches Actions on, decide whether that is acceptable under the price
    source's terms, and in the same settings require approval for the workflow runs of every
    outside contributor.
22. Scheduled runs do nothing on market holidays beyond rebuilding the page: no new closing price
    means no new forecast rows.
23. Actions logs of a public repository are public: anything a job prints is readable by anyone.
    Keep the `STOCKDASH_BLOCKED` secret to bare, comma-separated symbols, with no notes or
    comments, so that a mistake in it can never print more than a position. Store at least two
    symbols: GitHub puts stars in place of a secret's text wherever that text appears in a log, so
    a single short symbol would show itself by the place of the stars.
24. Private blocked entries belong only in the secret; `config/blocked_tickers.txt` is a public
    file. Blocking a member of the public index list is visible as one missing row, and the weekly
    commit that removes the row names the ticker: the blocked list keeps a ticker's data off the
    page, it does not keep such a ticker secret. A blocked symbol that is also a
    capitalised word used on the page (single letters and short words) fails the output check
    every night.
25. The bot commits to `main` every weeknight, and on a Saturday when the index list changed. Run
    `git pull --rebase` before local work, or your pushes are rejected.
26. Never run `python build.py --mode public` in the real clone unless you mean to publish: it
    appends real rows under `forecasts/`. Use a copy of the repository, or `--mode local`.
27. Time the first manual weekly run against its 180-minute limit. The estimate of 8 to 10
    requests per stock (one more for the earnings dates) for about 500 stocks was never
    measured. A run that is cut off resumes with the stalest files on the next run.
28. Removing a row from `config/universe.csv` by hand does not last: the Saturday refresh
    rewrites every index row from the public list. Only the blocked list removes a ticker
    durably.
29. The scorecard bar is settled before the first nightly row exists: rule "dm-1", a
    Diebold-Mariano test evaluated only on fixed look dates (6, 12 and 24 months after the first
    forecast date, then every 12 months), with a floor of 45 scored dates at a look. The weekly
    band has about 50 scored dates at its 12-month look; the monthly band has about 47 or 48 at
    its 48-month look and cannot pass before then. The rule must not change after the first forecast row is written, because
    changing it then moves the goalposts. The README's bar section states the rule and its
    limits, and the tests tie that text to the code.
30. After the first deployment, put the page address in the README, in place of the sentence "The
    page address is added here after the first deployment.", and in the repository's About box, and
    rewrite the README's paragraph that begins with "Status".
31. GitHub disables scheduled workflows in a public repository after 60 days without repository
    activity. The nightly commits count as activity, but if the job ever stops committing,
    re-enable the schedule in the Actions tab.
32. Dependencies are pinned in `constraints.txt`. Upgrade them deliberately, run the tests, and
    expect to raise the price-source library when the source changes (it is not pinned).
33. The price history covers five years. In about five years the first forecast date leaves that
    window and the scoring grid's origin would start to move. Before then, fetch the benchmark's
    full history or store the first forecast date.
34. The first nights fetch about 560 price histories back to back. If the source rate-limits the
    runner, the page shows stale as-of dates and the job's log shows the refusals.
35. Looks are recomputed each night from the public files, not stored. Before the first look
    comes due (six months after the first forecast), consider writing each look's result to an
    append-only file, so that a late grade can no longer change a look that was already shown.
    Deciding this before the first look does not change the rule.
36. Earnings markers on the chart reach as far back as the source's dates go, at most the chart's
    five years. On 2026-12-07 the source returned 24 past report dates, back to January 2021, for
    each of the two stocks checked, and a company with a shorter listing or fewer dates from the
    source has fewer markers. Fed days, dividends and splits reach back five years. The typical
    earnings move appears from four reports on. The weekly job asks the source for one page of 25
    report dates in one request. Reading that page needs the `lxml` package, which is now a
    dependency. After the first weekly run on GitHub, read the job's line "earnings history
    missing for K of N stocks". If K is close to N, the runner could not read the page and the
    chart has no earnings markers.
37. Past forecast brackets appear about a month after the first nightly run: the first monthly
    ranges must reach their outcome dates before there is anything to draw.
38. A fundamentals file without the three history lists (`ex_dividends`, `splits`,
    `earnings_dates`) has no history until the weekly run refreshes it. Local mode has each such
    file refreshed once per server run, when its ticker is first opened. A file that is a week old
    (`REFRESH_DAYS` in `local/server.py`) is asked for again when its ticker is opened, once a day per
    server run, and is replaced only by one that has everything the old one had.
39. The two single calendar dates (next earnings and ex-dividend) come from the price library,
    which converts them with the machine's time zone, so such a date can be a day off. The
    ex-dividend date is a day early when the weekly job or local mode runs on a machine set west
    of UTC. The GitHub runners use UTC. When a single date falls within a day of a date in the
    history lists, the list's date is used, so an event is not marked twice. A coming date known
    only from the single field keeps the library's date.
40. The holiday rows of `config/calendar.csv` are typed through 2028. After the last typed year
    the list of coming sessions would count holidays as sessions, and the sessions that grades and
    looks are counted in would again be whatever days the benchmark has prices for, so the rows
    need extending before then. Type a year whole: a year with one row counts as covered.
41. When the page lists "benchmark prices were not refreshed", the price source failed for the
    benchmark that night and the cached history was used, or it answered without the new close
    that other tickers already had. The site's "as of" date did not advance, and tickers whose
    own prices did refresh got no forecast row for the new session, so the forecast log has no
    row for that date. The next successful night continues by itself and nothing needs repair. If
    it happens on several nights running, look at the nightly job's output.
42. When a file of the page's shell is added or renamed (the page, a script, the stylesheet, the
    manifest or one of the two icons the manifest names), update `SHELL` in `site/root/sw.js` and
    raise the number in `CACHE`. Raising the number removes the old copies kept on installed
    devices; it is not what delivers a changed file, because the worker asks the network first and
    a changed file reaches an installed copy at its next load with a connection either way. A name
    in `SHELL` that matches no file makes the worker's install fail without any message, and
    installed copies then keep the old worker, so check every name in `SHELL` against the built
    site after any change (the test that reads `SHELL` does this). The touch icon is not in
    `SHELL`: the phone fetches it when the page is added.
43. The icons in `site/static/icons/` are written by `scripts/make_icons.py` and are never edited
    by hand. To change them, change the script, run it and commit the three files it writes. Two
    of them are in `SHELL`, so raise the number in `CACHE` as well.
44. Installing needs a secure address, which the public host provides. Local mode has no manifest
    and no service worker, by design. The page does not register its worker when it is opened from
    a loopback address (localhost, 127.0.0.1 or [::1]), so a preview of the built site on this
    machine leaves no worker behind.
45. Radar's thresholds are constants: `Z68`, `Z95`, `WINDOW_52W`, `SOON_WEEKDAYS` and
    `RISE_SESSIONS` at the top of `core/metrics/radar.py`, and `RADAR_MOVES_MAX` and
    `RADAR_COMING_DAYS` in `build.py`. Changing one changes what the Radar tab and
    `data/radar.json` list from that night on, and nothing about the forecast log. The tab's
    wording repeats these constants and must be changed by hand with them, in `panels/radar.py`:
    the 14 days in the heading "Coming up (14 days)", in `WINDOW_DAYS` of the drawing script, in
    the nothing-dated line and in the list-wide earnings heading (`RADAR_COMING_DAYS`); "five
    weekdays" (`SOON_WEEKDAYS`); "252" (`WINDOW_52W`); "five sessions" (`RISE_SESSIONS`); the 68%
    and 95% of the range texts (`Z68`, `Z95`); "32%" and "5%" in `EXPECTED`, which follow from
    those two ranges; and the 50 of `MOVES_HEAD` (`RADAR_MOVES_MAX`). "Top tenth" is set by
    `SI_WARN_PERCENTILE` in `core/metrics/fair_value.py`, the percentile the Positioning tab
    warns at, and the crowded-short line repeats it. Change the README's Radar section with them.
46. Radar adds model fits to each night. `compute` in `panels/radar.py` makes three fits per call
    (the ranges implied one, two and five sessions earlier). In a public build every panel's
    `compute` runs a second time for each ticker inside `price_levels` in `build.py` (the
    public-output check's list of price levels), so Radar costs six fits per ticker per night in a
    public build. Local mode runs `compute` once for each ticker file it builds, so three in local
    mode. These calls are cheap next to fetching prices and are not where to look when the
    nightly job is slow.
47. The rates measure is the constant `RATES_PROXY` (the 7-10 year Treasury fund), defined in
    `panels/__init__.py` and re-exported by `build.py`. The fit's window and its minimum are
    `WINDOW` (252) and `MIN_SESSIONS` (120) in `core/metrics/rates.py`. The Rates panel's captions
    repeat the fund's name, its maturity and the number 252, in `panels/rates.py`, and must be
    changed by hand with them. The caption also states "about 250 sessions" and "eight unrelated
    rows", which follow `WINDOW` and the limit of chosen tickers (`MAX_TICKERS` in
    `site/static/app.js`) and must be changed by hand with them. Change the README's Rates section
    with them too.
48. When the rates measure cannot be loaded, the build goes on and the Rates panel shows "rates
    measure unavailable" for every ticker; nothing else depends on it. The fund is loaded once
    per build, beside the benchmark and the bitcoin measure; it is also a row of the fund list,
    so when that load fails the fund's own row fetches it again (`_closes_of` in `build.py`).
    In local mode a failed load is not tried again until the session renews, at the next New
    York day, the 16:30 mark or midnight UTC.
49. The bitcoin measure and the list of crypto funds are the constants `CRYPTO_PROXY` and
    `CRYPTO_FUNDS` in `panels/__init__.py`, re-exported by `build.py`. The funds are also rows of
    `ETFS` in `core/data/universe.py` and of `config/universe.csv`, so a fund added to or removed
    from `CRYPTO_FUNDS` is changed in all three places. The fit's window and minimum are the ones of
    item 47. The Crypto panel's caption repeats the measure's name, the number 252, "about 250"
    and "eight unrelated rows", in `panels/crypto.py`; they follow `WINDOW` and `MAX_TICKERS` as in
    item 47 and must be changed by hand with them. Change the README's Crypto section with them
    too. A measure on the blocked list is named by every ticker file (the `proxy` field of its
    block), by its own panel's caption and, for the bitcoin measure, by the funds file
    `data/crypto.json` (its `proxy` field), so a public build with `CRYPTO_PROXY` (or
    `RATES_PROXY`) on the blocked list is refused by the output check and publishes nothing;
    change the constant before blocking its symbol.
50. The funds file `data/crypto.json` is written by every public build, from the ticker files of
    the funds that are fresh and ok (an empty list when none was built), and answered by the local
    server on request, built from the funds' own files. When the measure cannot be loaded the build
    goes on and the tab's fit table says "bitcoin measure unavailable"; the fund is also a row of
    the fund list, so its own row fetches it again (`_closes_of` in `build.py`), and if that fails
    too its row is missing from the funds table. The measure is loaded once per build, beside the
    benchmark and the rates measure. In local mode a failed load is not tried again until the
    session renews, at the next New York day, the 16:30 mark or midnight UTC. Any other ticker whose
    prices could only be read from an older file is asked for again after a minute (`old_prices` in
    `local/server.py`); the measures and the benchmark are left alone, because the fits of all
    tickers use the closes they were loaded with.
51. The list-wide table `data/market.json` is written by every build from the ticker files and
    answered empty by the local server. Its columns are `MARKET_FIELDS` in `build.py`; the page
    reads them by name, so a column can be added without touching the page. The output check reads
    the file row by row against the ticker's own price levels and refuses any number of a million or
    more (`MARKET_BIG`), which a company value is and no published figure is. The colour borders of
    the heat map (`STEPS`), the sector names with their funds (`SECTORS`), the fund groups, the
    ready-made screens and the digits of every figure (`FIGURES`) are constants at the top of
    `site/static/market_data.js`. Changing one of these changes the README's Market and Screener
    section too.
52. Sectors come from the third column of the public index table and are the fourth column,
    `sector`, of `config/universe.csv`. Only the eleven names of `SECTORS` in
    `core/data/universe.py` are accepted: when the table's columns move or a sector is renamed, a
    stock keeps the sector the file already has, and a new stock has none and stands under "Sector
    not known" on the map. If that heading appears, look at the table. The groups of the funds are
    typed in `ETF_GROUPS` in the same file; a fund added to `ETFS` needs a group there (a test says
    so).
53. A company's value is the last close times the shares of all its classes. The price source has
    two counts on a stock's information page: `sharesOutstanding` is only the class listed under the
    symbol, and `impliedSharesOutstanding` is all classes. `shares_outstanding` in
    `core/metrics/valuation_lib.py` takes the second when it is between 0.98 and 10 times the first,
    and the fair value divides by the same count. The weekly record's `extra` block keeps both counts,
    `shares` (the listed class) and `shares_all`; they add no request except when that page could
    not be read. A record without them falls back to the count of its fair-value base, which is
    missing for the stocks without a fair value; those are drawn small and counted in the caption
    until the next weekly run. Two listed classes of one company are typed in `SHARE_CLASSES` in
    `core/data/universe.py` and each carry their own shares; a test looks for a pair that is missing
    there, and because the nightly job runs the tests first, it stops until the pair is typed. The unlisted shares of such a company are in neither tile. After a stock split the counts
    of the last weekly run are put on the new shares when they are read (item 55).
54. When the page says that the holiday calendar and the prices disagree about a day, no outcome from
    that day on is graded until the day is settled (`market_sessions` in `build.py`). If the exchange
    was closed that day, add a `HOLIDAY` row for it to `config/calendar.csv`, and the grades go on
    that night. If it was open, the price source has lost the day: wait, it comes back by itself. A
    day that no series has after 21 more sessions (`SILENT_SESSIONS`) counts as closed without a
    row. A day that a grade was once counted over keeps its place, whatever the prices say later.
    If the benchmark's own close of a day never comes back, the benchmark's forecasts for that day
    stay ungraded and are counted as such; those of the other tickers are graded.
55. After a stock split the price history is on the new shares at once, and the weekly record is not.
    `core/data/basis.py` compares the two each time a record is read, by closes that the record keeps
    from its own fetch (`price_marks`), and puts the share counts, the fair value and the dividends on
    the basis of the newest close. Only a split that the source lists counts; the files are never
    changed by it. A record without `price_marks`, from before December 2026, is read as it is until the
    weekly run replaces it. The weekly run keeps the old record when the source has a split in the
    closes and not in the share count, or the other way round, for thirty days at most (`mixed`); a
    split of 6 for 5 or smaller passes, and the values are then off by that much. A spin-off, which the
    source lists as a split at an odd ratio, changes the dividends only.
56. When a request for a yearly statement fails, the price library says nothing and gives an empty
    table. The weekly record therefore keeps the free cash flow and the revenue of its fair value
    (`statements`), and the next weekly run uses the kept row for a statement that got no answer, if the
    other statement is the same to the last figure, both end in the same fiscal year, that year's end is
    less than a year ago and the reporting currency is the same (`_with_known` in
    `core/metrics/fair_value.py`). The source can have the new year of one statement weeks before the
    other's, so between the end of a fiscal year and its report a statement that the value needs and
    that got no answer gives "insufficient data". Growth, rates and share count are always the new ones. If only the lost statement changed at
    the source since it was kept, for example by a correction, the value is the one from before that
    change. The Fair value tab names each ticker whose value rests on a kept statement
    (`statement_kept`), and the job's last line says for how many stocks it did this; if that is many,
    look at the source. Without a row it can use, as in the first weekly run, the page says
    "insufficient data" until the next one.
