"""Local mode: the same page as the public site, served on this machine for any ticker on request.

    python -m local.server

The server binds to the loopback address only (HOST, PORT below), answers only requests whose Host
header is a loopback name, routes GET only, and sends no CORS header. It may show price levels and
the private panels found in the private folder (the folder named by the environment variable
PRIVATE_ENV); none of that ever reaches the public repository: the server writes nothing but the
cache folder, and never the forecast log. There is no option that changes the address it binds to.

Everything that computes a number is the build's own code: prepare_shared, ticker_payload,
failed_payload, select_rows and render_page from build.py, so the page and the build cannot drift
apart. Prices go through completed_fetchers, so the price cache holds completed sessions only and
the price shown is the last completed close.

Requests that compute are serialised only where they share state: one lock guards the shared inputs
and each computing step, and each ticker has a lock of its own that is held across that ticker's
network fetches. A ticker whose data is slow to arrive holds up only its own requests.
"""

import json
import os
import re
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

import weekly
from build import (BENCHMARK_STALE_WARNING, CRYPTO_FUNDS, NY, SESSION_DONE, SITE_DIR, Fetchers,
                   Shared, calendar_payload, completed_fetchers, crypto_payload, empty_scorecard,
                   failed_payload, index_payload, load_series_checked, market_payload, prepare_shared,
                   radar_payload, render_page, select_rows, ticker_payload)
from core.blocked import blocked_tickers
from core.data.cache import clean_json, write_json
from core.data.fundamentals import (carry_history, fetch_fundamentals, fundamentals_path,
                                    has_history, load_fundamentals)
from core.data.universe import ETFS
from core.symbols import canonical, is_coin
from panels import CRYPTO_PROXY, PRIVATE_PREFIX, Panel, load_panels

HOST = "127.0.0.1"
PORT = 8791
PRIVATE_ENV = "STOCKDASH_PRIVATE"

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = SITE_DIR / "static"
_STATIC_NAME = re.compile(r"[A-Za-z0-9_-]+\.(js|css)")
_STATIC_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
_NOT_AVAILABLE = "not available"
RETRY_AFTER = timedelta(seconds=60)      # a failed fetch for a ticker is not tried again sooner
REFRESH_DAYS = 7                         # a company record is asked for again at this age
_SAME_ORIGIN = ("same-origin", "none")


# ---------------------------------------------------------------- the private folder

def _same_folder(a: Path, b: Path) -> bool:
    """Whether two resolved paths name one folder. The disk is asked too: where it ignores letter
    case, a resolved path still has the case it was typed in. A folder that is not there can only
    be compared by its path."""
    try:
        return a == b or a.samefile(b)
    except OSError:
        return False


def _check_apart(private_dir: Path, repo_root: Path) -> None:
    """ValueError when the two folders are the same, or one holds the other (paths resolved
    first), so nothing private can sit where git would see it."""
    private, repo = Path(private_dir).resolve(), Path(repo_root).resolve()
    if (any(_same_folder(p, repo) for p in (private, *private.parents))
            or any(_same_folder(p, private) for p in repo.parents)):
        raise ValueError("the private folder must be outside the repository and must not "
                         "contain it")


def _read_blocked(path: Path) -> set[str]:
    """The canonical tickers of settings.json's `blocked` list. A missing file means none; a file
    that is there but malformed raises ValueError naming it: a blocked list that silently came
    out empty is the dangerous direction."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise ValueError(f"{path.name}: cannot be read ({type(exc).__name__})") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path.name}: is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: must hold a JSON object")
    raw = data.get("blocked", [])
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError(f"{path.name}: 'blocked' must be a list of strings")
    try:
        return {canonical(x) for x in raw}
    except ValueError as exc:
        raise ValueError(f"{path.name}: 'blocked' holds an entry that is not a ticker") from None


def load_private(private_dir: Path | None, repo_root: Path) -> tuple[set[str], list[Panel]]:
    """(blocked tickers from settings.json, the private panels from panels/).

    None gives (set(), []). A folder that is the repository, inside it or containing it raises
    ValueError, and so does one that does not exist, a malformed settings.json, and a panel
    module that does not load or whose id does not start with "private_"."""
    if private_dir is None:
        return set(), []
    _check_apart(private_dir, repo_root)
    private = Path(private_dir).resolve()
    if not private.is_dir():
        raise ValueError("the private folder does not exist")
    blocked = _read_blocked(private / "settings.json")
    folder = private / "panels"
    found = load_panels([folder]) if folder.is_dir() else []
    return blocked, [p for p in found if p.id.startswith(PRIVATE_PREFIX)]


# ---------------------------------------------------------------- the app

def _ny_now() -> datetime:
    return datetime.now(NY)


def _dump(payload) -> bytes:
    """The JSON bytes of payload, or an exception when it cannot be written without NaN."""
    return json.dumps(clean_json(payload), allow_nan=False, ensure_ascii=False).encode("utf-8")


def _json(body: bytes) -> Response:
    return Response(body, media_type="application/json", headers={"Cache-Control": "no-store"})


def _record_ok(rec, ticker: str, kind: str) -> bool:
    """A fetched fundamentals record worth keeping: for this ticker, and for an ETF not a record
    that has errors and no data at all (the weekly job's rule); a stock record with no DCF base
    and errors is a source outage, not a record."""
    if not isinstance(rec, dict) or rec.get("ticker") != ticker:
        return False
    if kind == "etf":
        return not rec.get("errors") or weekly._has_data(rec)
    return not (rec.get("base") is None and rec.get("errors"))


def _aged(rec: dict, today: date) -> bool:
    """Whether a cached record is due for a new fetch: a week old, as the weekly job would have
    it, or with a `fetched` that is no date or lies ahead (one day ahead is another time zone)."""
    try:
        age = (today - date.fromisoformat(rec["fetched"])).days
    except (KeyError, TypeError, ValueError):
        return True
    return not -1 <= age < REFRESH_DAYS


def _loses_nothing(rec: dict, old: dict, today: date) -> bool:
    """Whether a refreshed record can stand in for the old one: it has the closes that show a stock
    split, no failure that the old one did not have, and a value wherever the old one had one. A
    report or ex-dividend date that has passed may go."""
    if not rec.get("price_marks") or set(rec.get("errors") or {}) - set(old.get("errors") or {}):
        return False
    if old.get("base") is not None and rec.get("base") is None:
        return False
    had, has = old.get("extra") or {}, rec.get("extra") or {}
    return not any(v is not None and has.get(k) is None
                   and not (k in ("next_earnings", "ex_dividend") and str(v) < today.isoformat())
                   for k, v in had.items())


def _behind(t: str, closes: pd.Series, shared: Shared) -> bool:
    """Whether ticker `t`'s closes end before the session of the page (a coin's: before the last whole
    UTC day)."""
    newest = (shared.started.astimezone(timezone.utc).date() - timedelta(days=1) if is_coin(t)
              else shared.as_of)
    return closes.index[-1].date() < newest


class _SameOriginOnly:
    """Refuse a request whose Sec-Fetch-Site header is present and is neither same-origin nor
    none: a page on another site (or another local port) must not make this server fetch
    anything. Requests without the header (command-line tools) pass."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            for name, value in scope["headers"]:
                if name == b"sec-fetch-site" and value.decode("latin-1").strip().lower() \
                        not in _SAME_ORIGIN:
                    refusal = JSONResponse({"detail": "cross-site request refused"},
                                           status_code=403)
                    await refusal(scope, receive, send)
                    return
        await self.app(scope, receive, send)


class _Session:
    """The build's Shared inputs, prepared once per New York day, per side of the 16:30 mark and
    per UTC day (the moments at which the set of completed sessions can change; a coin's day ends
    at midnight UTC), and the locks.

    `lock` guards every field below, the dictionaries `shared.closes` and `shared.forecasts`, and
    each computing step (`current`, `ticker_payload`, `index_payload`, `row_of`, the calendar);
    it is never held across a network call for a requested ticker. `ticker_locks` holds one lock
    per ticker: a request for that ticker holds it from before its first look at `shared.closes`
    until its payload is built, so two requests for one ticker make one price fetch and one
    fundamentals fetch, and the ticker's cache files have one writer at a time. Order: the ticker's
    lock first, then `lock`; `lock` is never held while waiting for a ticker lock."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.ticker_locks: dict[str, threading.Lock] = {}
        self.key = None
        self.shared: Shared | None = None
        self.notes: list[str] = []
        self.retry_at: dict[tuple[str, str], datetime] = {}     # ("closes" | "fund", ticker)
        # tickers shown from an older price file because the fetch failed: ticker -> (the shared inputs
        # that hold the old closes, when to ask again). An entry of other shared inputs is out of date.
        self.old_prices: dict[str, tuple[Shared, datetime]] = {}
        self.refreshed: set[str] = set()     # tickers whose fundamentals were refreshed this run
        self.renewed: dict[str, date] = {}   # ticker -> the day a week-old record was last asked for
        # the crypto funds' payloads for the funds file: ticker -> (self.key at the time, payload);
        # an entry of another key is out of date. Only the funds file reads or writes it.
        self.fund_payloads: dict[str, tuple[object, dict]] = {}


def create_app(cache_dir: Path, private_dir: Path | None, fetchers: Fetchers = Fetchers(),
               now: Callable[[], datetime] = _ny_now, *, root: Path = REPO_ROOT,
               fetch_fund: Callable = fetch_fundamentals,
               static_dir: Path = STATIC_DIR,
               crypto_funds: Sequence[tuple[str, str]] | None = None) -> FastAPI:
    """The local-mode app. `root` holds config/ and forecasts/ (read only); `fetch_fund` fetches
    a fundamentals record, `static_dir` holds the .js and .css files, `crypto_funds` is the list of
    (ticker, coin) the funds file lists (None: build.CRYPTO_FUNDS); all four are parameters so
    that tests run offline. A failed fetch for a ticker is never stored and is tried again only
    after RETRY_AFTER by the `now` clock; until one succeeds, a ticker with an older price file is
    shown from that file. Raises ValueError, at start-up, for a private folder that is unsafe or
    malformed."""
    cache_dir, root = Path(cache_dir), Path(root)
    funds = list(CRYPTO_FUNDS if crypto_funds is None else crypto_funds)
    static_root = Path(static_dir).resolve()
    if private_dir is not None:
        _check_apart(private_dir, root)
    private_blocked, private_panels = load_private(private_dir, REPO_ROOT)
    blocked = blocked_tickers(path=root / "config" / "blocked_tickers.txt", extra=private_blocked)
    panels = sorted(load_panels() + private_panels, key=lambda p: (p.order, p.id))
    fetch = completed_fetchers(fetchers, now)
    session = _Session()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(_SameOriginOnly)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def current() -> tuple[Shared | None, list[str]]:
        """The shared inputs for the moment `now` says, and notes about how they went (call with
        the lock held). None when SPY closes are unavailable; that is tried again next time."""
        started = now()
        ny = started.astimezone(NY)
        key = (ny.date(), (ny.hour, ny.minute) >= SESSION_DONE,
               started.astimezone(timezone.utc).date())
        if session.key != key or session.shared is None:
            notes: list[str] = []
            try:
                shared = prepare_shared("local", cache_dir, root, fetch, blocked, started)
            except Exception as exc:
                shared = None
                notes.append(f"setup failed: {type(exc).__name__}")
            if shared is None and not notes:
                notes.append("SPY closes are unavailable")
            if shared is not None and not shared.benchmark_fresh:
                notes.append(BENCHMARK_STALE_WARNING)
            session.key, session.shared, session.notes = key, shared, notes
        return session.shared, session.notes

    def universe() -> list[dict]:
        """The universe rows minus blocked; an unreadable or malformed file gives none."""
        try:
            return select_rows(root, blocked, None)
        except Exception:
            return []

    def ticker_lock(t: str) -> threading.Lock:
        """The ticker's own lock (made on first use); returned with session.lock released."""
        with session.lock:
            return session.ticker_locks.setdefault(t, threading.Lock())

    def held(kind: str, t: str) -> bool:
        until = session.retry_at.get((kind, t))
        return until is not None and now() < until

    def hold(kind: str, t: str) -> None:
        session.retry_at[(kind, t)] = now() + RETRY_AFTER

    def release(kind: str, t: str) -> None:
        session.retry_at.pop((kind, t), None)

    def ask_again(t: str, shared: Shared) -> bool:
        """Whether the ticker's closes in `shared` are old ones and it is time for another fetch."""
        of, due = session.old_prices.get(t, (None, None))
        return of is shared and now() >= due

    def row_of(t: str) -> dict:
        for r in universe():
            if r["ticker"] == t:
                return r
        etf = t in {e for e, _name in ETFS}
        return {"ticker": t, "name": t, "kind": "etf" if etf else "stock"}

    def ensure_fundamentals(row: dict) -> None:
        """Fetch the ticker's fundamentals once and cache them as weekly.py does; a failed fetch
        leaves no file and the ticker is served without them. A cached record that predates the
        history lists is fetched again once per server run; a history list the new fetch lacks
        keeps the cached list, and a record the weekly job would refuse leaves the old file. A
        record that is a week old is asked for again, once a day per server run, and is replaced
        only by one that loses nothing.

        Call with the ticker's lock held and session.lock free: the session state is read and
        written under session.lock, the fetch and the ticker's own file are not."""
        t = row["ticker"]
        old = load_fundamentals(t, cache_dir)
        with session.lock:
            today = now().astimezone(NY).date()
            complete = old is not None and (has_history(old) or t in session.refreshed)
            skip = held("fund", t) or (complete and (not _aged(old, today)
                                                     or session.renewed.get(t) == today))
            if complete and not skip:
                session.renewed[t] = today
        if skip:
            return
        try:
            rec = fetch_fund(t, row["kind"])
        except Exception:
            with session.lock:
                hold("fund", t)
            return
        rec = carry_history(rec, old)
        good = (_record_ok(rec, t, row["kind"])
                and (old is None or weekly._valid(t, row["kind"], cache_dir)(rec))
                and (not complete or _loses_nothing(rec, old, today)))
        if good:
            try:
                write_json(fundamentals_path(t, cache_dir), rec)
            except OSError:
                good = False            # the ticker is served with the record it has
        with session.lock:
            if good:
                release("fund", t)
                if old is not None:
                    session.refreshed.add(t)
            else:
                hold("fund", t)

    def calendar(today: date, last_session: date | None = None) -> tuple[dict, list[str]]:
        """(the calendar file's content, the warnings about it): the build's own function."""
        notes: list[str] = []
        return calendar_payload(root, today, notes, last_session=last_session), notes

    @app.get("/")
    def page() -> HTMLResponse:
        return HTMLResponse(render_page(panels, "local"), headers={"Cache-Control": "no-store"})

    @app.get("/static/{name}")
    def static_file(name: str) -> Response:
        m = _STATIC_NAME.fullmatch(name)
        path = static_root / name if m else None
        try:
            found = (path is not None and path.is_file() and not path.is_symlink()
                     and path.resolve().parent == static_root)
        except (OSError, ValueError):
            found = False
        if m is None or path is None or not found:
            raise HTTPException(status_code=404, detail="Not Found")
        return Response(path.read_bytes(), media_type=_STATIC_TYPES[m.group(1)],
                        headers={"Cache-Control": "no-store"})

    @app.get("/data/index.json")
    def index_file() -> Response:
        with session.lock:
            shared, notes = current()
            today = now().astimezone(NY).date()
            _cal, cal_notes = calendar(today, shared.as_of if shared is not None else None)
            index = index_payload(now(), shared.as_of if shared is not None else None, "local",
                                  panels, universe(), [*notes, *cal_notes])
        return _json(_dump(index))

    def ticker_body(t: str) -> bytes:
        """The JSON bytes of the ticker file of canonical, unblocked ticker `t`: its price fetch,
        its fundamentals fetch and its payload, under its own lock and then session.lock (never
        held across a fetch). A ticker that cannot be built gives the failed payload. Shared by
        the ticker route and the funds file."""
        with ticker_lock(t):                       # the ticker's lock first, then session.lock
            with session.lock:
                row = row_of(t)
            try:
                with session.lock:
                    shared, _notes = current()     # this request goes on with this object
                    if shared is None:
                        return _dump(failed_payload(row, "local", panels))
                    first = t not in shared.closes
                    if first and held("closes", t):
                        return _dump(failed_payload(row, "local", panels))
                    fetch_closes = first or ask_again(t, shared)
                if fetch_closes:                   # the price fetch runs outside session.lock
                    series, fresh = load_series_checked(t, cache_dir, shared.fetchers, "local",
                                                        shared.started)
                    with session.lock:
                        if first and series is None:    # a failure is never remembered as a result
                            hold("closes", t)
                            return _dump(failed_payload(row, "local", panels))
                        release("closes", t)
                        if first or (fresh and series is not None):
                            shared.closes[t] = series
                            shared.forecasts.pop(t, None)       # it was made from the old closes
                        if not fresh and _behind(t, shared.closes[t], shared):
                            session.old_prices[t] = (shared, now() + RETRY_AFTER)
                        else:
                            session.old_prices.pop(t, None)
                ensure_fundamentals(row)           # fetches outside session.lock
                with session.lock:
                    payload, _forecast = ticker_payload(row, shared, panels)
                    body = _dump(payload)
                return body
            except Exception as exc:
                print(f"ticker {t} failed: {type(exc).__name__}", file=sys.stderr)
                return _dump(failed_payload(row, "local", panels))

    @app.get("/data/tickers/{ticker}.json")
    def ticker_file(ticker: str) -> Response:
        try:
            t = canonical(ticker)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid ticker") from None
        if t in blocked:
            raise HTTPException(status_code=404, detail=_NOT_AVAILABLE)
        return _json(ticker_body(t))

    @app.get("/data/scorecard.json")
    def scorecard_file() -> Response:
        with session.lock:
            shared, _notes = current()
            today = now().astimezone(NY).date()
            card = (shared.scorecard if shared is not None else empty_scorecard(today, None))
        return _json(_dump(card))

    @app.get("/data/calendar.json")
    def calendar_file() -> Response:
        with session.lock:
            shared, _notes = current()
            today = now().astimezone(NY).date()
            cal, _cal_notes = calendar(today, shared.as_of if shared is not None else None)
        return _json(_dump(cal))

    @app.get("/data/radar.json")
    def radar_file() -> Response:
        with session.lock:
            shared, _notes = current()
            radar = radar_payload(shared.as_of if shared is not None else None, {})
        return _json(_dump(radar))

    @app.get("/data/market.json")
    def market_file() -> Response:
        """The list-wide table, empty here: this server reads a ticker only when it is asked for."""
        with session.lock:
            shared, _notes = current()
            market = market_payload(shared.as_of if shared is not None else None, [], {}, {}, "local")
        return _json(_dump(market))

    def fund_payload(t: str, key) -> dict | None:
        """The ticker file of crypto fund `t` for the session `key`: the one the session already
        holds, else one built the way the ticker route builds it (the fund's lock, fetches outside
        session.lock) and kept when it is ok and not behind the page's session, whose closes a
        later fetch may still bring. None when it cannot be read back."""
        with session.lock:
            held_one = session.fund_payloads.get(t)
            if held_one is not None and held_one[0] == key:
                return held_one[1]
        payload = json.loads(ticker_body(t))
        if not isinstance(payload, dict):
            return None
        if payload.get("ok") is True:
            with session.lock:
                if (session.key == key and session.shared is not None
                        and payload.get("as_of") == session.shared.as_of.isoformat()):
                    session.fund_payloads[t] = (key, payload)
        return payload

    @app.get("/data/crypto.json")
    def crypto_file() -> Response:
        """The funds file, from the funds' own ticker files. It never raises to the client: any
        unexpected error gives the empty shape. A fund that is blocked, fails or has no data is
        left out."""
        as_of = None
        try:
            with session.lock:
                shared, _notes = current()
                key = session.key
            as_of = shared.as_of if shared is not None else None
            payloads: dict[str, dict] = {}
            asked = funds if shared is not None else []     # without SPY nothing is fetched
            for t, _coin in asked:
                if t in blocked:
                    continue
                try:
                    payload = fund_payload(t, key)
                except Exception as exc:
                    print(f"fund {t} failed: {type(exc).__name__}", file=sys.stderr)
                    continue
                if payload is not None:
                    payloads[t] = payload
            return _json(_dump(crypto_payload(as_of, payloads, funds)))
        except Exception as exc:
            print(f"funds file failed: {type(exc).__name__}", file=sys.stderr)
            return _json(_dump({"as_of": as_of.isoformat() if as_of is not None else None,
                                "proxy": CRYPTO_PROXY, "funds": []}))

    return app


def main() -> None:
    """Serve on the loopback address. The private folder comes from the environment variable
    PRIVATE_ENV (unset or empty: none); nothing else configures the server."""
    raw = os.environ.get(PRIVATE_ENV, "").strip()
    app = create_app(REPO_ROOT / "cache", Path(raw) if raw else None)
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
