# stock-dashboard

Compare up to eight stocks or ETFs on eleven switchable panels. The page also forecasts how far each
one is likely to move, as a range. Every forecast is meant to be logged before the outcome is known
and graded once it is.

![The page for a made-up company: a line of growth of 100, a shaded range for the next month, bars for past monthly forecasts, and labels for earnings, dividend and Fed dates](docs/screenshot.png)

*The companies here and their numbers are made up. The shaded area is the 68% and 95% range for the
next 21 trading sessions. Each thin vertical bar is a past monthly range, drawn at the date it was for.*

**Status, December 2026.** The code is complete and tested, but there is no public site yet. The
nightly and weekly jobs are written and switched off, so no forecast has been logged or graded and
there is no track record to show. Local mode works today.

## How the forecasts work

The model is a regression on past volatility (HAR). It gives a 68% and a 95% range for the next 5 and
21 trading sessions and says nothing about direction.

To count as useful, it has to beat a plain baseline, the volatility of the last 21 sessions, on a
Diebold-Mariano test. The threshold, the minimum sample and the dates on which the result is read are
already fixed, before any forecast has been logged. The log itself is only ever added to, and the code
will not write a forecast once the next session could have opened.

Before a page is published, the build searches every text file for price levels, blocked tickers and
advice wording, and a single hit stops it. The 1,794 tests run offline on made-up data.

It is written in Python (pandas, NumPy), with FastAPI for local mode and plain JavaScript with Chart.js
for the page. GitHub Actions is set up to run the two jobs.

## Try it

You need Python 3.12 or later. From the repository root:

    pip install -e ".[dev]"
    python -m local.server

Then open `http://127.0.0.1:8791` and add a ticker. Prices come from Yahoo when you ask for them. If
you want to publish a page of your own, read the License section first.

## Contents

- What it is: [What this is not](#what-this-is-not-anti-goals), [How the nightly site works](#how-the-nightly-site-works)
- The page: [Overview](#the-page), [Chart](#the-chart), [Radar](#radar), [Rates](#rates),
  [Crypto](#crypto), [Market and Screener](#market-and-screener), [Phone install](#install-on-a-phone)
- The forecasts: [The bar for the scorecard](#the-bar-for-the-scorecard), [Method](#method)
- Running it: [Blocked tickers](#blocked-tickers), [Local mode](#running-local-mode),
  [Tests](#tests), [License](#license)

## How the nightly site works

None of this runs until the two jobs are switched on. The site is static, rebuilt nightly. Each night
it also logs volatility-band forecasts before their outcomes are known and grades them later, so the
track record is public. Rows are appended and committed before the next session opens, and the commit
history shows when each row was added. A local mode serves the same pages for any ticker from your own
machine.

The page address is added here after the first deployment.

## What this is not (anti-goals)

- No point price prediction and no up or down arrow. The forecasts are volatility bands:
  a range of likely returns, never a price target.
- No forecast that was written after the next session could have opened. The forecast log is only
  ever appended to, and the code refuses to write a row once that session may have started.
- No buy or sell wording. The fair value card says where the price stands against the model's
  range and shows the figures behind it. It gives no advice.
- Nothing personal: no holdings, account numbers, keys or limits. The public output holds derived
  numbers (returns, volatility, percent ranges, ratios, percentiles, hit or miss) and two published
  facts about a fund (its assets and its yearly fee), with no price levels: the public chart is
  growth of 100 built from returns, and real prices appear in local mode only.

## The page

Three views share the top bar: My tickers, which this section and the next ones describe, and Market
and Screener, which have their own section. My tickers, from the top down:

- The top bar: a box to add a ticker (up to eight), one chip for each chosen ticker, a Radar
  bell (see the Radar section), a Dark and Light switch, and a "Panels" button. On a chip the
  symbol button focuses that ticker and the "x" button removes it.
- The header of the focused ticker: its symbol, name, "Stock" or "Fund", the change of the last
  session in percent (signed and coloured, never an arrow) and the ticker's last date ("as of").
  In local mode it also shows the last close. The public page says "Growth of 100 shown; price
  levels appear only in local mode."
- The chart card: range buttons, switches for Compare, for each kind of marker and for past
  forecasts, and the chart (see the next section).
- The seven key figures of the focused ticker: returns over 1, 3 and 12 months (21, 63 and 252
  sessions), volatility, beta against the benchmark, worst fall and yield. They are the numbers of
  the Compare panel for that ticker. Volatility, beta and worst fall look at up to the last 252
  sessions (one year); a ticker with a shorter history uses what it has.
- The panels, as tabs: one tab per panel that is switched on, and only the open tab's panel is
  shown and drawn. The "Panels" button opens a menu of tick-boxes that switch each panel on or
  off. When the open panel is switched off, the first panel still on is opened. Radar is the
  second tab, after Compare.
- One colour for each ticker. A ticker has one colour in the chart and in the Compare bars: the
  focused ticker takes the accent colour and the other tickers take the compare colours in their
  order; changing the focus redraws the open tab, so the bars follow it.
- On a phone. At phone width the chips stay in one row that scrolls sideways. The active tab is
  scrolled into view in the tab strip, when the page opens and when a tab is chosen. On a narrow
  screen a wide table scrolls sideways in its own box, and the text around it stays in place.
- The theme: the page takes the device's light or dark setting when it opens (dark when the
  browser cannot tell), until you pick a theme with the switch. From then on the picked
  theme is remembered. A theme taken from the device is not saved.
- Movement: the highlight of the view, range, theme and panel choices slides to the one you choose,
  the Screener's rows glide to their new places when a column sorts them, and the panel menu and the
  detail card open softly. It all lives in `site/static/motion.js` and the last section of the
  stylesheet, and the page works the same without it. If your device asks for reduced motion,
  nothing moves.
- Memory: every choice (tickers, focus, range, switches, open tab, panels, a picked theme, and the
  view, period, filters and sorting of the Market and Screener section) is remembered in the browser only, and nothing is sent anywhere. The page also saves which panels
  it has listed. A panel the browser has never seen starts switched on, and the eight panels that
  came before Radar keep the state the saved value gave them.

## The chart

One chart of the focused ticker sits above the key figures and the panels. It draws ranges and
dates; it does not draw a direction. The shaded range is a range of likely returns, not a
prediction of direction, and the dotted markers only mark dates.

- The line: on the public page it is growth of 100 from the left edge of the range, built from the
  published daily returns with dividends reinvested (total return), and there are no price levels.
  Local mode draws the adjusted close of the focused ticker, and switches to growth of 100 when
  Compare is on.
- Range buttons: 1M, 3M, 6M, 1Y, 3Y and 5Y. A range longer than the ticker's history is disabled.
- Compare: draws the other selected tickers as lines of growth of 100 beside the focused one.
  Lines beyond the third are dashed.
- The shaded range: the 68% and 95% ranges for the next 21 sessions, drawn as two straight
  segments of cumulative variance through the 5-session and 21-session values of this run, which
  are the ones it logs. When an earlier run already logged a range for the same session that differs
  by 0.05 percentage points or more, the chart and the forecast table say that the logged one is the
  one that is graded; the log is not rewritten and the range shown is not replaced. It never
  narrows. Only the 5- and 21-session ranges are logged and graded; the sessions between are drawn
  for the eye and nothing between the two horizons is graded. A ticker whose data is older than
  the site's latest session gets no projected range.
- Brackets: the last twelve monthly forecasts on the scoring grid, at 68% and 95%, drawn at their
  outcome dates once those dates have passed.
- Markers: dotted lines at dates, by kind: earnings, ex-dividend dates, splits, Fed decision days
  (past and coming), and coming CPI and jobs-report days. Each kind has its own switch, and funds
  have no earnings markers. Hovering a past marker of a ticker shows the move on that session and
  on the next. Hovering a coming earnings marker shows the typical earnings move. Coming dates are
  drawn only inside the next 21 sessions, and only for a ticker whose data is as fresh as the
  site's latest session; the shaded range also needs a forecast range for that ticker.
- How the markers look: each kind has its own colour (earnings, ex-dividend dates, splits and Fed
  decisions; the CPI and jobs-report days share one), and a short label above the plot names the
  kind, in rows. A label that would overlap its neighbour in its row is left out; its dotted line
  stays. When more than 40 marked dates are in view, the lines are drawn fainter. The legend sits
  under the plot. Hovering a coming session shows one line for each range, with both bounds.
- The typical earnings move is the median absolute two-session move around past report dates (the
  session of the date and the next, because the source gives dates only, not whether the report
  came before the open or after the close). It is shown from four reports on.
- How far back each kind reaches: earnings markers reach as far back as the source's dates go, at
  most the chart's five years; Fed decision days, dividends and splits reach back five years.
- What a ticker file holds: up to 1260 daily returns (about five years), and the correlation
  matrix uses the last 252 dates the tickers have in common. Where one ticker has a date that the
  other lacks (a coin's weekend, a day the source lost), both returns run from one common date to
  the next.
- Memory: the chart's choices (focus, range, Compare, markers, past forecasts) are remembered in
  the browser only, like every other choice on the page.

## Radar

The second tab says what is true of the chosen tickers as of each ticker's last session, and which
dates are coming. It describes; it does not forecast. It opens with one fixed sentence: "Each line
states a condition that is present or a date that is scheduled. None is a signal, and nothing here
says what happens next."

How a move is measured. A move is the last session's log return divided by the one-day sigma the
model implied before that session. Sigma is the model's standard deviation of the log return. The
model is fitted only on the closes before that session, so its range could not have seen the move.
The one-day sigma is the 5-session sigma over the square root of five, from the model described
under Method. The tab shows a move as a signed simple return, its size in times the one-day sigma,
and where it falls. The 68% and 95% ranges are 0.87 and 1.96 sigmas, and a move is outside a range
when its size, as shown to two decimals, reaches that many sigmas. With too little history the tab
says "n/a".

The parts, from the top:

- Your tickers: one row for each chosen ticker, with the last session's move, its size and its
  range (inside its 68% range, outside its 68% range or outside its 95% range). A ticker whose last
  session is older than the page's date, because its prices could not be refreshed, shows its
  name followed by "(as of" and its own date; the rest of its row is as it is.
- Conditions present: one plain line for each condition that holds for a chosen ticker. A ticker
  whose last session is older than the page's date has no condition lines; one line takes their
  place and says that its data is as of its date and that its conditions are not listed until its
  prices are refreshed. There are five conditions:
  - Earnings within five weekdays: the next report date the source gives falls 1 to 5 weekdays
    after the last session. Weekdays are counted without skipping market holidays. The dates the
    source gives are estimates, so the line says "expected". The line gives the date and the
    typical two-session move defined in the chart section, which appears from four reports on.
    Funds have no earnings line.
  - At a 252-session high, or at a 252-session low: the last close is the highest or lowest
    adjusted close of the last 252 sessions, and a close equal to the highest or the lowest counts.
    It is a yes or no, never a price level. The line also says on how many sessions of the history
    shown that was so: a session counts when 252 closes end at it and its close is the highest (or
    lowest) of them. A ticker with fewer than 252 sessions has neither.
  - Outside the 95% range twice running: each of the last two sessions was outside the 95%
    one-day range, each judged against the range set before that session. The two sessions may
    have moved in opposite directions.
  - Crowded short and rising: days to cover is in the top tenth of the screened stocks in the
    short-interest file (the Positioning tab's percentile, 90 or higher), and the return over the
    last five sessions is a rise outside the 95% five-session range (1.96 times the 5-session
    sigma set before those five sessions). The Positioning tab shows the short-interest figures
    and carries a note about what studies have found for heavily shorted stocks as a group.
- Coming up (14 days): the dated events in the next 14 days, counted from the site's as-of date,
  soonest first. They are every dated event of the market calendar (Fed decision days, CPI days,
  jobs-report days, the monthly option expiry, the S&P 500 quarterly rebalance and the days short
  interest is published) and the chosen tickers' next expected earnings and ex-dividend dates.
- Across the list: the parts that need the whole list, drawn when the page has the list-wide file
  `data/radar.json`, which the nightly build writes. They are how many tickers moved outside their
  68% range and outside their 95% range, next to what a model with exact ranges would give on an
  average day; a table headed "Outside their 95% range, largest move first (at most 50 shown)",
  holding only the moves outside the 95% range, largest first, up to a fixed limit; the conditions
  above, by kind, with their tickers; and, under the heading "Earnings expected in the next 14
  days", the tickers with an expected report date in that window; and, under the heading
  "Ex-dividend dates in the next 14 days", the ex-dividend dates of the whole list, soonest first,
  with the tickers of a date in alphabetical order (at most 40 tickers are listed, then one line
  counts the rest). The file holds only tickers whose data is as fresh as the build: a ticker
  whose prices could not be refreshed that night is left out of the counts, moves, conditions and
  dates, and its own row on the tab still shows, from its own file, as described under Your
  tickers. If the public page cannot load the file, or the file holds no tickers, the tab says
  "The list-wide parts could not be loaded." Local mode shows the chosen tickers' parts only: the
  local server's list-wide file is empty and the tab says that the list-wide parts are not
  available.
- The bell: the bell in the top bar shows a number, hidden at zero, that counts the lines for the
  chosen tickers. Each condition that holds counts one, and a last session outside the 95% range
  counts one more. A ticker whose last session is older than the page's date counts nothing.
  Clicking the bell switches Radar on if it is off, opens its tab and scrolls to it, and fetches
  nothing. The page hides the bell when it does not list Radar.

What Radar is not. It computes nothing about what prices did afterwards: there is no average later
return, no hit rate and no figure for the sessions after a condition appeared. The only
frequencies it states are how often a condition was present in the history shown, and the share
of tickers a model with exact ranges would put outside its ranges on an average day. The typical
earnings move is a median over past report dates, as in the chart section. The conditions are
descriptions: no line predicts, volume is not used and nothing is sent to a phone (the bell is a
count on the page, not a message). It holds no price level either, in line with the rest of the
public page.

## Rates

The Rates tab opens with one fixed note, of two sentences: "How each ticker moved together
with Treasury prices over the last year, and how large its moves were on past Fed decision days. A
description of the past: it does not say what a ticker does when rates change."

The model. For each ticker the tab fits an ordinary least squares regression of the ticker's daily
log return on an intercept, the daily log return of the 7-10 year Treasury fund (IEF) and the
daily log return of the market's fund, the benchmark (SPY). Every return is that of the same
session, so the fit describes how the series moved together on past days and nothing more. The fit
uses the last 252 sessions the series share, counting only sessions on which every series has a
usable return; a date missing from any one series removes two sessions for all of them. "too
little shared history" is shown whenever no fit can be made: most often fewer than 120 shared
sessions, and also when a series did not move. A row without a fit has two cells, the ticker and
the reason, which stands across the rest of the row. For the benchmark itself the fit has one
factor, the fund, because a series is not fitted on itself. For the fund itself there is no fit and
the row says "this fund is the rates measure itself". When the fund's prices could not be loaded,
every other row says "rates measure unavailable" and the fund's own row still says it is the
measure itself.

The columns:

- Rates beta: the ticker's average move, in percent, on a day the fund rose 1%, with the market's
  move held fixed. The fund's price rises when yields fall, so for the same move of the market, a
  positive rates beta means the ticker tended to do better on days yields fell and a negative one
  worse; it is not the ticker's plain direction on those days. The two can differ: when stocks and
  bonds rise and fall together, a ticker can rise on most days the fund rises and still have a
  negative rates beta.
- t-statistic: the rates beta divided by its standard error. The standard errors are robust to
  changing volatility (White's estimator with a small-sample correction). With about 250 daily
  observations a t-statistic under about 2 in size is not distinguishable from no relation at the
  usual 5% level; the tab's caption adds that among eight unrelated rows one such size turns up by
  chance about one time in three.
- Market beta: the same kind of figure for the benchmark's moves, shown with a dash for the
  benchmark itself.
- R squared: the share of the variation in the ticker's daily returns that the fit accounts for,
  from 0 to 1.
- Sessions: how many shared sessions the fit used.

Fed decision days. Under the table, each ticker has its own line giving the median move on the Fed
decision days inside its history and, beside it, the median move on all its days. A move is the
absolute daily return. The Fed decision days are the days marked as Fed decisions in the market
calendar file, those that fall within each ticker's loaded history (up to five years). A ticker
with no Fed decision day in its dates says so on its line, and a ticker whose file holds no
returns has no line. When the calendar could not be read the tab says "The calendar of Fed
decision days could not be read."; when the calendar holds no Fed decision day, or no chosen
ticker has returns, it says "No Fed decision day falls inside the history loaded for the chosen
tickers."

What Rates is not. It is a description of past co-movement over one year, not a statement of what
a ticker does when rates change, and it says nothing about what the Fed does next. No price level
is shown or published by this tab, in line with the rest of the public page. The fund is a stand-in for rates, a bond fund with a fixed maturity range, and the fit
does not separate rates from everything else that moved with it. The fund's prices are loaded once
per build, beside the benchmark's. If that load fails the build goes on, and the fund's own row in
the fund list fetches its prices again.

## Crypto

The Crypto tab opens with one fixed note: "Funds that each hold one coin, priced on the stock
exchange's own sessions. A fund does not trade when the exchange is closed, and its price can
differ from the coin's. A description of the past: nothing here says what a coin does next."

What the tab is for. It has two parts, both about the past: how six crypto funds moved lately, and
how each chosen ticker's daily returns moved together with the bitcoin fund's (IBIT) over the last
year.

Why funds and not coins. The build keeps finished daily bars only: a bar dated today is kept from
16:30 New York time on. A coin trades around the clock and its daily bar ends in the evening, New
York time, so at that mark the day's bar is not finished yet; the forecast log never takes a bar
that is not finished. A fund trades on the exchange's sessions, so its bar is finished at that mark
like the other tickers'. The cost is the one the note names: a fund's price can differ from the
coin's.

The funds. The tab lists six: IBIT, FBTC and GBTC hold bitcoin, ETHA and ETHE hold ether, and BSOL
holds solana. They are rows of the ordinary fund list, so each has its own file like any other
ticker.

The funds table has one row for each fund and these columns. Fund: the symbol. Holds: the coin.
Last session: the change of the fund's last session, the figure of the Radar tab. 1 month, 3 months
and 12 months: the returns over 21, 63 and 252 sessions, the figures of the Compare tab. Volatility
1y and Worst fall 1y: the Compare tab's volatility and worst fall, which look at up to the last 252
sessions. 68% range, 5 sessions: the volatility band of the fund for the next five sessions, shown
as a signed range of returns, from the bands in the fund's own file. Every figure is copied from the
fund's own ticker file, so it is the figure the other tabs show for that fund. A fund whose file is
missing, failed or is not from the page's latest session is left out of the table, never shown with
old numbers. The funds are listed whether or not any ticker is chosen.

Three lines can stand where the table would be. "The crypto funds could not be loaded." appears when
the funds file cannot be read. "No crypto fund is in this build." appears when the file loads and
lists no fund. "The crypto funds file is from a different session than this page and is not shown;
reload the page to see it." appears when the file's date is not the page's. They are tried in that
order, and the table is drawn only when none of them applies.

The fit table, headed "Your tickers against bitcoin", has one row for each chosen ticker (with no
ticker chosen it says "Pick a ticker to see this panel."). It is the regression of the Rates
section with the bitcoin fund in place of the Treasury fund: an ordinary least squares fit of the
ticker's daily log return on an intercept, the daily log return of the bitcoin fund (IBIT) and the
daily log return of the benchmark. It uses the last 252 sessions the series share, and the same
rules apply: "too little shared history" is shown when no fit can be made, most often with fewer
than 120 shared sessions, and a row without a fit has two cells. For the benchmark the fit has one
factor, the fund, because a series is not fitted on itself. For the fund itself there is no fit and
the row says "this fund is the bitcoin measure itself". When the fund's prices could not be loaded,
every other row says "bitcoin measure unavailable".

The columns of the fit table:

- Ticker: the symbol.
- Bitcoin beta: the ticker's average move, in percent, on a day the bitcoin fund rose 1%, with the
  market's move held fixed. With two regressors this is a partial coefficient, so it is read for
  the same move of the market: a positive bitcoin beta means that, for the same move of the market,
  the ticker tended to do better on days the fund rose, and a negative one worse; it is not the
  ticker's plain direction on those days, which can differ.
- t-statistic: the bitcoin beta divided by its standard error, which is robust to changing
  volatility (White's estimator with a small-sample correction). With about 250 daily observations a
  t-statistic under about 2 in size is not distinguishable from no relation at the usual 5% level;
  the tab's caption adds that among eight unrelated rows one such size turns up by chance about one
  time in three.
- Market beta: the same kind of figure for the benchmark's moves, shown with a dash for the
  benchmark itself.
- R squared: the share of the variation in the ticker's daily returns that the fit accounts for.
- Sessions: how many shared sessions the fit used.

The bitcoin fund's prices are loaded once per build, beside the benchmark's. If they cannot be
loaded the build goes on and the fit table says so; the fund is also a row of the fund list, so its
own row fetches the prices again, and if that fails too its row is missing from the funds table.
The public build writes the funds file,
`data/crypto.json`, on every build; it holds derived numbers only. In local mode the server builds
the funds on request.

What Crypto is not. It describes how the funds moved and how a ticker's returns moved together with
the bitcoin fund's on past days, and nothing about what a coin, a fund or a ticker does next. A
fund is a stand-in for its coin, and the fit does not separate bitcoin from everything else that
moved with it. No price level is shown or published by this tab, in line with the rest of the
public page.

## Market and Screener

A row of three buttons under the top bar switches between My tickers (everything described above),
Market and Screener. The last two look at the whole list. Everything they show is a figure of the
past, a condition present now, or a date that is scheduled, and nothing says what comes next. The
view is remembered in the browser, and the address can name it (`#tickers`, `#market`,
`#screener`), so the browser's Back button returns to the view before. The search box, the bell and
the theme switch stay; adding a ticker and the bell lead to My tickers.

The data. Both views draw from one file, `data/market.json`, which every build writes from the
ticker files that are ok and as fresh as the build. It is fetched at the first visit of either view,
once. A name whose latest prices are not from the build's session is left out and named on the page.
Every figure is the one the tabs of My tickers show. The one figure made for this file is the weight
of a stock: its share, in percent and to three decimals, of the summed company value of the stocks on
the list. The public file holds no price and no company value; in local mode it also holds both. The
local server has no list-wide figures, so there the two views show the line the Radar tab uses for
that case.

Market, from the top. A switch between 1 session, 5 sessions, 1 month, 3 months and 12 months (1, 5,
21, 63 and 252 sessions) governs everything below it.

- The day: how many stocks rose, fell and stood still, by the move as shown to one decimal; the
  share of stocks above their 200-day average; and how many are at a 252-session high or low, as two
  buttons that open the Screener with that condition on.
- Indexes and other markets: the moves of eight funds, each named by its ticker. It is the fund's
  move, not the index's.
- Sectors: the eleven sectors, sorted by the move of the sector's fund, and how many of a sector's
  stocks rose.
- The heat map: every stock as a tile, grouped by sector. The size follows the company's value and
  the colour the move, in seven steps whose borders the legend states. The company's value is the
  last close times the shares of all its classes, also the classes that are not listed. Where two
  classes of one company are both on the list (Alphabet, Fox, News Corp), each carries only its own
  shares, so that the company is not counted twice. The layout is the squarified treemap of Bruls, Huizing and van
  Wijk (2000). On a narrow screen the sectors stand under each other, and sizes compare within a
  sector only. A stock without a share count is drawn at the smallest size of its sector, and the
  caption counts these. The falls and the rises differ in lightness and in more than red against
  green, so that a red-green blind reader can tell them apart; the tests measure it.
- The largest moves: the ten largest rises and the ten largest falls among the stocks. For one
  session each also has its size in times of its own one-day sigma (see the Radar section).

Screener. Filters by kind, by sector or fund group, by the lowest and the highest value of a figure,
by conditions (at a 252-session high or low, the last session outside its own 95% range, earnings in
the next 14 days), by the state of the trend, and by where the price stands against the range of the
fair value model: below, inside or above it, which are the Fair value tab's own answers (a name
without a verdict there has none here). All filters hold together; the groups, the trend states and
the three answers are "one of". A value is compared at the digits the table shows, borders included. A
name that fails no filter but lacks the figure of one is left out, and the page says how many names
that is and for which filter. The table is sorted by a tap on a heading, names without the figure
last, and "Copy tickers" copies every name that passes. Seven ready-made screens each replace all
filters. A screen describes what is true of a name today and says nothing about what its price does
next.

A tap on a tile or a row opens a card with the name's figures and a button that opens it in My
tickers. With eight tickers already chosen it says so and removes none.

## Install on a phone

Installing is for the public site only: local mode cannot be installed. Open the site in the
phone's browser and choose "Add to Home Screen" from the browser's menu. Nothing is installed from
a store.

The installed page asks the network first for its shell (the page, its own scripts and stylesheet,
the manifest and the two icons the manifest names) and uses the copy kept on the device when there
is no connection. The phone fetches the touch icon itself when the page is added. The service
worker never keeps or answers requests for data. Without a connection the page says the data could
not be loaded, unless the browser itself still holds a recent copy of the data files, in which case
the page shows that copy. Local mode has no manifest and no service worker.

## The bar for the scorecard

Fixed before launch, so the results cannot move it. The rule is named "dm-1" and was fixed before
the first forecast was logged; it does not change after the first forecast row is written.

Every logged forecast is graded once its outcome date has closed. Only the forecasts on a fixed
grid are scored, so that overlapping forecasts do not count twice: one date in every 5 sessions for
the weekly band and one in every 21 for the monthly band, counted from the first forecast date.

- Coverage: the share of outcomes that land inside the band, averaged by forecast date, with a t
  interval across dates.
- Model against baseline: the baseline is the trailing 21-session volatility, and the band that
  is scored is the 95% band. The interval score (band width plus a penalty for a miss) is averaged
  by date for the model and for the baseline. For each scored date the difference is the baseline's
  score minus the model's, so a positive difference means the model did better that date.
- Look dates: the verdict is decided only on look dates, which are 6, 12 and 24 months after the
  first forecast date, then every 12 months (36, 48 and so on). At a look the sample is every
  scored date whose outcome date is on or before the look date. Between looks the page shows the
  verdict, the statistic and the sample size of the latest look, with the date of the next look;
  dates that mature after the look never enter it. A grade written late for a scored date whose
  outcome date is on or before the look still enters that look, so the figures of the latest look
  can change when such a grade arrives. Before the first look the page says "not shown to be
  better" and gives the date of that look.
- The test: a Diebold-Mariano test on the date-by-date differences, with a Newey-West
  (Bartlett weights) estimate of the long-run variance. In plain text the statistic is:

      DM = mean(d) / sqrt(LRV / n)

  Here d is the series of differences, n is the number of scored dates at the look, and LRV is
  the long-run variance: the variance of the differences plus twice their autocovariances at lags 1
  to K, each autocovariance weighted by 1 - j/(K+1) for lag j. The variance and the
  autocovariances divide by n and measure deviations from the mean of the whole sample. K is the
  whole-number part of 4 times (n/100) to the power 2/9. Volatility comes in regimes, so the
  differences of neighbouring dates tend to move together, and a plain t-test would understate the
  uncertainty; this test allows for that.
- The verdict is given per horizon. The page says "better than the baseline" only when the sample
  at the latest look holds at least 45 scored dates and DM is 2.0 or more. Otherwise it says "not
  shown to be better". If the long-run variance is zero there is no statistic and the verdict is
  "not shown to be better".
- Scale: at about 252 sessions a year, the 5-session horizon has about 50 scored dates one year
  after the first forecast (49 in a year with fewer sessions), so its first look that can pass is
  the 12-month look. The 21-session horizon has about 12 scored dates a year, about 36 after three
  years and about 47 or 48 after four, so its first look that can pass is the 48-month look.
- Limits. The test is one-sided, so the page never says "worse": "not shown to be better" covers
  equal and worse alike. A small sample makes this kind of test reject too often, and skewed score
  differences make that worse; the floor of 45 scored dates reduces this but does not remove it.
  Every further look is another chance of a false "better". Across the first three looks (6, 12 and
  24 months) the chance of at least one, when there is no true difference, is at most about 7
  percent: 3 looks times about 2.3 percent each, the normal-approximation chance of reaching 2.0 by
  luck. That is a large-sample figure, and looks in later years add to it. Scores are in return
  units, so turbulent dates weigh more than quiet ones. A ticker whose forecast fell back to the
  baseline contributes a difference of zero, which pulls the average toward "no difference".
- Live figures: the number of dates scored, the coverage and the mean scores are refreshed every
  night; the page publishes no nightly test statistic.

## Method

What the forecast is, as the code does it (`core/forecast/`):

- Model: a HAR regression of volatility. The inputs are squared daily log returns, averaged over
  the last 1 day, the last 5 days and the last 22 days. For the 5-session and the 21-session
  horizon, the target is the average squared return over the sessions that follow. It is fitted by
  ordinary least squares with an intercept on the last 756 usable rows, and the forecast sigma is
  the square root of the horizon times the predicted daily variance.
- Fallback: with fewer than 252 usable rows, or a fit that gives no positive finite variance, the
  band uses the trailing 21-session baseline (the square root of the average squared return over
  the last 21 sessions, scaled to the horizon) and the log row is flagged `fallback`. With fewer
  than 22 closes there is no forecast at all.
- Bands: normal and zero-drift, symmetric in log space, at z = 0.87 (the 68% band) and z = 1.96
  (the 95% band). The baseline gets bands in the same way. A normal distribution gives 1.0 for 68%,
  and that was too wide: in 2019 to 2022, for the 500 most-traded US stocks among those still trading
  in late 2026, the 5-session band at 1.0 held 74% of the outcomes. 0.87 was chosen on those same
  years, where it holds 68% at 5 sessions (64% to 73% by year) and 66% at 21 sessions. The 95% band
  held 95% and is unchanged.
- Grades: every logged row is graded when its outcome date has closed. A hit is the realized simple
  return landing inside a band. The interval (Winkler) score of the 95% band uses alpha 0.05: the
  band width plus 40 times the distance of a miss. Hits and scores are computed from the realized
  return rounded to 6 decimals, so every grade can be recomputed from the two public files
  (`forecasts/log` and `forecasts/grades`). The model's score is compared with the baseline's by
  the Diebold-Mariano test described under the bar, at the look dates only.
- Sessions: the 5 and 21 sessions are counted on the exchange's published holiday calendar
  (`config/calendar.csv`), and the prices only confirm it. The price source sometimes loses a day and
  gives it back later. When the calendar and the prices disagree about a day, the outcomes from that
  day on wait, and a line at the top of the page names it. A weekday that no price series has after
  21 more sessions counts as an unscheduled closure.
- Survivorship: each night the build also loads the closes of any ticker that has a logged forecast
  waiting for a grade, even if the ticker has left the universe since. Such a ticker is used for
  grading only: it gets no page entry and no new forecast. Rows whose outcome date has passed but
  that have no grade (for example because no closes can be found) are counted in `scorecard.json`
  as `ungraded_matured`, and the scorecard panel says how many there are.
- What it is not: no direction and no drift, no intraday data, and normal tails, which real returns
  do not have.

## Blocked tickers

A ticker can be blocked from the universe before any fetch: set `STOCKDASH_BLOCKED`
(comma-separated, case-insensitive) or list tickers in `config/blocked_tickers.txt`. A blocked
ticker gets no page and no forecast, and no published file names it. The cached copy of the
short-interest file is kept whole, as its source publishes it: a row missing there would show which
ticker is blocked. One case cannot be hidden: when the ticker is a row of `config/universe.csv`, the
weekly job removes that row in a public commit, and the commit shows it.

`config/blocked_tickers.txt` is a public file: it is tracked and anyone can read it. Private
entries belong only in the repository secret `STOCKDASH_BLOCKED` or, for local mode, in the
`blocked` list of the private folder's `settings.json`. A malformed entry in the secret or in the
public file is reported by its position, never by its text; one in `settings.json` is reported
without either.

## Running local mode

Local mode serves the same page on your own machine for any ticker you ask for, not only the ones
in the universe. It shows price levels, which the public site never does, and it never writes the
forecast log.

Local mode runs from the repository root (`python -m local.server`). Install once from there,
then start the server:

    pip install -e ".[dev]"
    python -m local.server

Open `http://127.0.0.1:8791`. The server listens on the loopback address only, and nothing
configures that: there is no option or setting that changes the address. The prices it shows are
the last completed close; an unfinished session is never used. The company figures of a ticker are
fetched again when it is opened and they are a week old. While one ticker's data is slow to
arrive, the server still answers for the other tickers, the index and the calendar; the page draws
once every chosen ticker's file has arrived.

An optional private folder adds a blocked list and private panels. Set the environment variable
`STOCKDASH_PRIVATE` to a folder outside the repository (the server refuses a folder that is the
repository, inside it, or contains it). The folder may hold:

- `settings.json` with a `blocked` list of tickers that local mode will not serve:

      {"blocked": ["ZZBLK"]}

- a `panels/` folder of panel modules. Only panels whose id starts with `private_` are loaded.

A `settings.json` that cannot be read or is malformed stops the server at start-up, so a blocked
list never silently comes out empty.

## Tests

    python -m pytest -q

All tests run offline on made-up data. In January 2027 there were 1,794 of them.

## License

MIT, see the LICENSE file. It covers the code. Five things around it come from others:

- The index members and their sectors in `config/universe.csv` come from Wikipedia's
  [List of S&P 500 companies](https://en.wikipedia.org/wiki/List_of_S%26P_500_companies), whose text
  is under the
  [Creative Commons Attribution-ShareAlike 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
  license. The table was cut down to ticker, name and sector, and the funds were added. The file
  stays under that license.
- The dates in `config/calendar.csv` were typed from the pages of the Federal Reserve, the Bureau of
  Labor Statistics and the NYSE. Each row names its page.
- Chart.js, which draws the charts, is loaded from a public CDN and has its own MIT license.
- The movement is adapted from free recipes of [transitions.dev](https://transitions.dev): the
  sliding tabs, the sorted table and the dropdown menu. Its license allows that in any product but
  not publishing its collection as a library of your own.
- Prices and company figures are fetched from Yahoo through the yfinance library, and short-interest
  counts from FINRA's public files, when you run the code. None are stored here. The yfinance
  project says that Yahoo's data is meant for personal use, so read Yahoo's terms before you publish
  a page built with this code.
