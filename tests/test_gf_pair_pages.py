# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false
"""A one-way search over 2 to 18 airport pairs also reads one page per pair.

Google's page for several airports leaves out itineraries its page for one pair
lists. `test_gf_chunked_search._Google` answers by the airports each request
asks for, so a pair page can hold a row the combined page lacks."""

from __future__ import annotations

import json
import signal
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from curl_cffi.requests.exceptions import TooManyRedirects
from typer.testing import CliRunner

from conftest import _page, capture_err
from flight_cli import _gf_booking, cli
from flight_cli import _gf_browser as gfb
from flight_cli import _gflight_ids as gfid
from flight_cli._gf_common import PageFetch
from flight_cli._gf_errors import (
    GfBackendError,
    GfBrowserUnavailableError,
    GfThrottledError,
    GfTransportError,
    GfUpstreamStatusError,
)
from flight_cli._metro import GF_PAIR_WORKERS, MAX_GF_PAIR_PAGES, METRO_MEMBERS, gf_leg_pairs
from flight_cli.domain import Leg, SearchOptions
from test_envelope import _envelope_of
from test_gf_chunked_search import (
    _DEP,
    _EAST,
    _EX6_FROM,
    _EX6_PAGES,
    _EX6_TO,
    Page,
    _booked_in,
    _codes,
    _flat,
    _Google,
    _marked,
    _matrix_lists,
    _matrix_only_reasons,
    _no_backoff,  # noqa: F401  # pyright: ignore[reportUnusedImport] - autouse fixture
    _numbers,
    _one_stop,
    _row,
    _search,
    _unreadable,
)
from test_gf_separate_tickets import _answer, _matrix_answers
from test_gf_server_error import _STUB

if TYPE_CHECKING:
    from collections.abc import Callable

    from flight_cli._gf_common import GfTransportMode

_NYC, _LON = METRO_MEMBERS["NYC"], METRO_MEMBERS["LON"]
_PAIRS = [(o, d) for o in _NYC for d in _LON]
_FAST = ("--backend", "gflight", "--fast", "-n", "200")
_JSON = (*_FAST, "--format", "json")
_ENVELOPE = (*_FAST, "--format", "envelope")


def test_an_itinerary_only_its_pair_page_holds_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    def extra(page: Page) -> list[gfid.GFlightWithId]:
        return [_row(999, _DEP, "EWR", "LCY", 90.0)] if page == (("EWR",), ("LCY",)) else []

    result = _search(monkeypatch, _Google(_PAIRS, added=extra), "NYC", "LON", *_JSON)
    assert result.exit_code == 0, result.output
    assert 999 in _numbers(json.loads(result.stdout))


_WHOLE: Page = (_NYC, _LON)


def _pair(o: str, d: str) -> Page:
    return ((o,), (d,))


def _asked(filters: Any) -> Page:
    leg = filters.flight_segments[0]
    return (_codes(leg.departure_airport), _codes(leg.arrival_airport))


def _all_workers_first(google: _Google) -> Callable[..., gfid.Board[gfid.GFlightWithId]]:
    """`google`, holding the first pair pages until every worker is in a read."""
    lock = threading.Lock()
    full = threading.Event()
    now = 0

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        nonlocal now
        if _asked(filters) != _WHOLE:
            with lock:
                now += 1
                if now == GF_PAIR_WORKERS:
                    full.set()
            assert full.wait(5), "the workers never read side by side"
        return google(filters, **kw)

    return call


def _board(
    monkeypatch: pytest.MonkeyPatch, call: object, mode: GfTransportMode = "http", **kw: Any
) -> gfid.Board[Any]:
    """The board the one-page search path holds for NYC-LON."""
    monkeypatch.setattr(gfid, "_one_call", call)
    leg = Leg(origins=_NYC, destinations=_LON, date=_DEP)
    with gfid.search_escalation():
        board = cli._gflight_search((leg,), SearchOptions(), 10, mode, **kw)
    assert isinstance(board, gfid.Board)
    return board


def test_an_itinerary_on_both_pages_is_one_row_at_its_lower_fare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def extra(page: Page) -> list[gfid.GFlightWithId]:
        dear, cheap = (300.0, 250.0) if page == _WHOLE else (250.0, 300.0)
        return (
            [_row(998, _DEP, "JFK", "LHR", dear), _row(999, _DEP, "JFK", "LHR", cheap)]
            if page in (_WHOLE, _pair("JFK", "LHR"))
            else []
        )

    google = _Google(_PAIRS, added=extra)
    result = _search(monkeypatch, google, "NYC", "LON", *_JSON)
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert len(doc) == len(_PAIRS) + 2
    assert [r["price"] for r in doc if r["legs"][0]["flight_number"] in {"998", "999"}] == [
        250,
        250,
    ]
    # The combined page first, then each pair once; one Cheapest tab, the combined page's.
    assert google.calls[0] == (_WHOLE, None)
    assert sorted(p for p, _ in google.calls[1:]) == sorted(_pair(o, d) for o, d in _PAIRS)
    assert google.cheapest == [_WHOLE]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (GfUpstreamStatusError(503), "Google Flights returned HTTP 503"),
        (ValueError("[bad]\x1b row"), "the query failed: [bad] row"),
    ],
    ids=["refused", "untyped"],
)
def test_a_failed_pair_page_leaves_a_partial_board_naming_the_pair(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, reason: str
) -> None:
    def refuse(page: Page) -> Exception | None:
        return failure if page == _pair("EWR", "LCY") else None

    buf = capture_err(monkeypatch)
    google = _Google(_PAIRS, refuse=refuse)
    result = _search(monkeypatch, google, "NYC", "LON", *_JSON)
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)) == len(_PAIRS)
    line = f"Google Flights: 1 of 18 airport-pair pages missing (EWR→LCY): {reason}."
    assert line in _flat(buf.getvalue())
    assert _board(monkeypatch, google).partial


def test_a_failed_pair_page_beside_an_empty_board_is_no_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refuse = {_pair("EWR", "LCY"): GfUpstreamStatusError(503)}.get
    board = _board(monkeypatch, _Google([], refuse=refuse))
    assert board == []
    assert board.partial


def _withholding(google: _Google, *withheld: Page) -> Callable[..., Any]:
    """`google`, with the page Google serves without results for `withheld`."""

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        board = google(filters, **kw)
        if _asked(filters) in withheld:
            html = _page(json.dumps(_STUB))
            return gfid._rows_from_page_html(PageFetch(html, "https://www.google.com/", 200))
        return board

    return call


_NOT_SERVED = (
    "Google Flights: 1 of 18 airport-pair pages missing (EWR→LCY): "
    "Google Flights served the page without results."
)


def test_a_pair_served_without_results_is_named_beside_the_others_fares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google(_PAIRS, added=lambda p: [_row(999, _DEP, "JFK", "LHR", 90.0)] * (p != _WHOLE))
    held = _pair("EWR", "LCY")
    env = _envelope_of(_search(monkeypatch, _withholding(google, held), "NYC", "LON", *_ENVELOPE))
    numbers = {int(r["row"]["legs"][0]["flight_number"]) for c in env["results"] for r in c["rows"]}
    assert numbers == {*range(len(_PAIRS)), 999}
    assert env["complete"] is False
    assert _NOT_SERVED in env["notes"]
    assert [p for p, _ in google.calls].count(held) == 1


@pytest.mark.parametrize("cap", [(), ("--max-price", "500")], ids=["no-cap", "price-cap"])
def test_a_pair_served_without_results_is_not_read_as_no_flights(
    monkeypatch: pytest.MonkeyPatch, cap: tuple[str, ...]
) -> None:
    """Every other page is a board with no flights."""
    google = _withholding(_Google([]), _pair("EWR", "LCY"))
    result = _search(monkeypatch, google, "NYC", "LON", *_FAST, *cap)
    assert result.exit_code == 0, result.output
    assert _NOT_SERVED in _flat(result.stderr)
    said = _flat(result.stdout)
    assert said.endswith(" on the pages read."), said
    env = _envelope_of(_search(monkeypatch, google, "NYC", "LON", *_ENVELOPE, *cap))
    assert env["complete"] is False


def test_a_board_with_every_pair_read_is_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _envelope_of(_search(monkeypatch, _Google(_PAIRS), "NYC", "LON", *_ENVELOPE))
    assert env["complete"] is True
    assert "airport pairs on one page" not in " ".join(env["notes"])


def test_two_codes_google_reads_as_one_airport_ask_no_pair_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google([("JFK", "BSL")])
    env = _envelope_of(_search(monkeypatch, google, "JFK", "BSL,MLH", *_ENVELOPE))
    assert (len(google.calls), env["complete"]) == (1, True)


def test_a_pair_with_no_flights_is_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    buf = capture_err(monkeypatch)
    board = _board(monkeypatch, _Google(_PAIRS[:4]))
    assert len(board) == 4
    assert not board.partial
    assert buf.getvalue() == ""


@pytest.mark.parametrize(
    ("origins", "destinations", "ret", "reads"),
    [
        (("JFK", "LGA", "EWR", "BOS"), ("LHR", "LGW", "STN", "LTN", "LCY"), False, 1),
        (("JFK", "EWR"), ("LHR",), False, 3),
        (("JFK",), ("LHR",), False, 1),
        (("JFK", "EWR"), ("LHR",), True, 3),  # the outbound page and its two pins
    ],
    ids=["20-pairs", "2-pairs", "1-pair", "round-trip"],
)
def test_only_a_one_way_of_2_to_18_pairs_reads_pair_pages(
    monkeypatch: pytest.MonkeyPatch,
    origins: tuple[str, ...],
    destinations: tuple[str, ...],
    ret: bool,
    reads: int,
) -> None:
    google = _Google([(o, d) for o in origins for d in destinations])
    result = _search(
        monkeypatch, google, ",".join(origins), ",".join(destinations), *_JSON, ret=ret
    )
    assert result.exit_code == 0, result.output
    assert len(google.calls) == reads
    assert ret == (_pair("JFK", "LHR") not in google.pages() and len(origins) == 2)


def test_eight_pair_pages_are_read_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    google = _Google(_PAIRS)
    lock = threading.Lock()
    full = threading.Event()
    now = most = 0

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        nonlocal now, most
        if len(filters.flight_segments[0].departure_airport) == 1:
            with lock:
                now += 1
                most = max(most, now)
                if now == GF_PAIR_WORKERS:
                    full.set()
            full.wait(5)
            with lock:
                now -= 1
        return google(filters, **kw)

    assert len(_board(monkeypatch, call)) == len(_PAIRS)
    assert most == GF_PAIR_WORKERS == 8


def test_a_throttle_costs_the_pair_pages_one_shared_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    google = _Google(
        _PAIRS, refuse=lambda page: None if page == _WHOLE else GfThrottledError("rate-limited")
    )
    buf = capture_err(monkeypatch)
    board = _board(monkeypatch, _all_workers_first(google))
    assert len(board) == len(_PAIRS)
    assert board.partial
    assert isinstance(board.stopped, GfThrottledError)
    assert len(google.calls) <= 1 + 5 + (GF_PAIR_WORKERS - 1)
    printed = _flat(buf.getvalue())
    assert "Google Flights rate-limited." in printed
    assert "not asked after another page stopped the search." in printed
    named = [f"{o}→{d}" for o, d in _PAIRS if f"{o}→{d}" in printed]
    assert len(named) == len(_PAIRS)


@pytest.mark.parametrize(
    ("failure", "reads"),
    [(GfThrottledError("rate-limited"), 5), (GfUpstreamStatusError(503), 1)],
    ids=["throttled", "refused"],
)
def test_a_combined_page_that_fails_is_refused_before_any_pair_page(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, reads: int
) -> None:
    google = _Google(_PAIRS, refuse=lambda _page: failure)
    buf = capture_err(monkeypatch)
    result = _search(monkeypatch, google, "NYC", "LON", *_JSON, "--gf-transport", "http")
    assert result.exit_code == 1
    assert [p for p, _ in google.calls] == [_WHOLE] * reads
    assert "airport-pair" not in buf.getvalue()


def test_one_of_two_combined_pages_refused_is_named_and_the_pairs_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [(o, "LAX") for o in _EAST]
    first: Page = (_EAST[:6], ("LAX",))
    google = _Google(
        pairs, refuse=lambda page: GfUpstreamStatusError(503) if page == first else None
    )
    buf = capture_err(monkeypatch)
    monkeypatch.setattr(gfid, "_one_call", google)
    board = cli._gflight_search(
        (Leg(origins=_EAST, destinations=("LAX",), date=_DEP),), SearchOptions(), 10
    )
    assert len(board) == len(pairs)
    assert isinstance(board, gfid.Board)
    assert board.partial
    assert "Google Flights page 1 of 2" in _flat(buf.getvalue())


def test_a_throttle_on_a_later_combined_page_asks_no_pair_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [(o, "LAX") for o in _EAST]
    first, second = ((half, ("LAX",)) for half in (_EAST[:6], _EAST[6:]))
    google = _Google(
        pairs, refuse=lambda page: GfThrottledError("rate-limited") if page == second else None
    )
    buf = capture_err(monkeypatch)
    monkeypatch.setattr(gfid, "_one_call", google)
    board = cli._gflight_search(
        (Leg(origins=_EAST, destinations=("LAX",), date=_DEP),), SearchOptions(), 10
    )
    assert google.pages() == [first, second]
    assert isinstance(board, gfid.Board)
    assert len(board) == 6
    assert board.partial
    assert "12 of 12 airport-pair pages missing" in _flat(buf.getvalue())


def test_equal_fares_are_listed_in_pair_order_whichever_page_answers_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def added(page: Page) -> list[gfid.GFlightWithId]:
        if page == _WHOLE:
            return []
        o, d = page[0][0], page[1][0]
        return [_row(500 + _PAIRS.index((o, d)), _DEP, o, d, 100.0)]

    google = _Google(_PAIRS, fare=lambda _i: 100.0, added=added)
    lock = threading.Lock()
    others_asked = threading.Event()
    others = 0

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        nonlocal others
        if _asked(filters) == _pair(*_PAIRS[0]):
            assert others_asked.wait(5)
        elif _asked(filters) != _WHOLE:
            with lock:
                others += 1
                if others == len(_PAIRS) - 1:
                    others_asked.set()
        return google(filters, **kw)

    numbers = [int(r.flight.legs[0].flight_number) for r in _board(monkeypatch, call)]
    assert numbers == [*range(len(_PAIRS)), *range(500, 500 + len(_PAIRS))]


@pytest.mark.parametrize(
    ("whole", "pair"),
    [((300.0, "USD"), (250.0, "EUR")), ((250.0, "EUR"), (300.0, "USD"))],
    ids=["combined-page", "pair-page"],
)
def test_the_fare_in_the_requested_currency_is_kept(
    monkeypatch: pytest.MonkeyPatch, whole: tuple[float, str], pair: tuple[float, str]
) -> None:
    def added(page: Page) -> list[gfid.GFlightWithId]:
        if page not in (_WHOLE, _pair("JFK", "LHR")):
            return []
        price, currency = whole if page == _WHOLE else pair
        row = _row(999, _DEP, "JFK", "LHR", price)
        flight = row.flight.model_copy(update={"price": price, "currency": currency})
        return [replace(row, flight=flight)]

    board = _board(monkeypatch, _Google(_PAIRS, added=added))
    kept = [r.flight for r in board if r.flight.legs[0].flight_number == "999"]
    assert [(f.price, f.currency) for f in kept] == [(300.0, "USD")]


@pytest.mark.parametrize("mode", ["auto", "browser"])
def test_chrome_reads_the_pair_pages_one_at_a_time_on_one_session(
    monkeypatch: pytest.MonkeyPatch, mode: GfTransportMode
) -> None:
    """`auto` reaches Chrome through a throttle on the pair pages alone."""
    thin = _Google(
        _PAIRS, refuse=lambda page: None if page == _WHOLE else GfThrottledError("rate-limited")
    )
    chrome = _Google(_PAIRS)
    sessions: set[int] = set()

    def browser(filters: Any, *, headed: bool, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        sessions.add(id(gfb.session(headed=headed)))
        assert threading.current_thread() is threading.main_thread()
        return chrome(filters, **kw)

    monkeypatch.setattr(gfid, "_one_call_browser", browser)
    board = _board(monkeypatch, thin, mode)
    assert not board.partial
    assert board.stopped is None
    assert len(sessions) == 1
    asked = [p for p, _ in chrome.calls]
    whole = [_WHOLE] if mode == "browser" else []
    assert asked == [*whole, *(_pair(o, d) for o, d in _PAIRS)]


def test_a_transport_failure_after_a_throttle_still_moves_the_pages_left_to_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The network fails one page in flight after the throttle has failed the others."""
    down = _pair("JFK", "LHR")
    stops: list[GfBackendError] = []
    throttled = threading.Event()
    record = cli._PageAsk._stopped

    def recorded(self: cli._PageAsk, i: int, e: GfBackendError) -> None:
        record(self, i, e)
        stops.append(e)
        if len(stops) == GF_PAIR_WORKERS - 1:
            throttled.set()

    def refuse(page: Page) -> Exception | None:
        if page == _WHOLE:
            return None
        if page == down:
            assert throttled.wait(5)
            return GfTransportError("connection reset")
        return GfThrottledError("rate-limited")

    chrome = _Google(_PAIRS)

    def browser(filters: Any, *, headed: bool, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        del headed
        return chrome(filters, **kw)

    monkeypatch.setattr(cli._PageAsk, "_stopped", recorded)
    monkeypatch.setattr(gfid, "_one_call_browser", browser)
    buf = capture_err(monkeypatch)
    board = _board(monkeypatch, _all_workers_first(_Google(_PAIRS, refuse=refuse)), "auto")
    assert isinstance(stops[GF_PAIR_WORKERS - 1], GfTransportError)
    assert [p for p, _ in chrome.calls] == [_pair(o, d) for o, d in _PAIRS if _pair(o, d) != down]
    assert board.partial
    assert "1 of 18 airport-pair pages missing (JFK→LHR)" in _flat(buf.getvalue())


def test_what_describes_the_search_comes_from_the_combined_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each page here is at the row cap, marks its rows as top flights, and
    drops and leaves unread one row."""
    google = _Google(_PAIRS, fare=lambda i: 200.0 + i)

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        rows = google(filters, **kw)
        whole = len(filters.flight_segments[0].departure_airport) > 1
        if not whole:
            rows = gfid.Board([replace(r, top_flight=True) for r in rows])
            rows = gfid.Board([*rows, _row(999, _DEP, "EWR", "LCY", 90.0)])
        low = 150.0 if whole else 50.0
        return gfid.Board(
            rows,
            insight=gfid.PriceInsight(200.0, low, 400.0, "USD"),
            unread=1,
            capped_at={"USD": 210.0 if whole else 700.0},
        )

    board = _board(monkeypatch, call)
    assert board.insight == gfid.PriceInsight(90.0, 150.0, 400.0, "USD")
    assert not any(r.top_flight for r in board)
    assert board.capped_at == {"USD": 700.0}
    assert board.unread == len(_PAIRS)


def test_an_insight_no_row_is_priced_in_the_currency_of_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google(_PAIRS)
    insight = gfid.PriceInsight(200.0, 150.0, 400.0, "EUR")

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        return gfid.Board(google(filters, **kw), insight=insight)

    assert _board(monkeypatch, call).insight == insight


def test_each_of_two_combined_pages_insights_takes_its_own_pairs_lower_fare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = [(o, "LAX") for o in _EAST]
    cheap = _pair(_EAST[0], "LAX")
    google = _Google(
        pairs,
        fare=lambda i: 200.0 + i,
        added=lambda page: [_row(999, _DEP, _EAST[0], "LAX", 90.0)] if page == cheap else [],
    )

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        whole = len(_asked(filters)[0]) > 1
        insight = gfid.PriceInsight(200.0, 150.0, 400.0, "USD") if whole else None
        return gfid.Board(google(filters, **kw), insight=insight)

    monkeypatch.setattr(gfid, "_one_call", call)
    board = cli._gflight_search(
        (Leg(origins=_EAST, destinations=("LAX",), date=_DEP),), SearchOptions(), 10
    )
    assert isinstance(board, gfid.Board)
    assert [i.cheapest for i in board.page_insights] == [90.0, 200.0]


def test_a_missing_pair_page_keeps_the_combined_pages_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    google = _Google(_PAIRS, refuse={_pair("EWR", "LCY"): GfUpstreamStatusError(503)}.get)

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        cap = {"USD": 210.0} if _asked(filters) == _WHOLE else {}
        return gfid.Board(google(filters, **kw), capped_at=cap)

    assert _board(monkeypatch, call).capped_at == {"USD": 210.0}


def test_a_ctrl_c_does_not_wait_for_the_pages_in_flight() -> None:
    held = threading.Event()
    asked: list[int] = []
    finished: list[int] = []
    waiting = threading.Event()
    # A run started in the background inherits SIGINT ignored.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)

    def work(i: int) -> None:
        asked.append(i)
        waiting.wait(30)
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGINT)
        held.wait(30)
        finished.append(i)

    began = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            cli._on_threads(work, 5, workers=1, cancelled=lambda: bool(waiting.set()))
        assert time.monotonic() - began < 10
        assert not finished
    finally:
        signal.signal(signal.SIGINT, before)
        held.set()
    assert asked == [0]


@pytest.mark.parametrize(
    ("origins", "destinations", "count"),
    [
        (["NYC"], ["LON"], MAX_GF_PAIR_PAGES),
        (["JFK"], ["LHR"], 0),
        (["JFK", "EWR"], ["LHR"], 2),
        (["NYC", "BOS"], ["LON"], 0),
        (["JFK", "EWR"], ["EWR", "LHR"], 0),
    ],
)
def test_the_pairs_a_leg_is_asked_as(
    origins: list[str], destinations: list[str], count: int
) -> None:
    assert len(gf_leg_pairs(origins, destinations)) == count


def test_an_empty_round_trip_over_several_pages_reads_as_one_page_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _search(monkeypatch, _Google([]), ",".join(_EAST), "LAX", *_FAST, ret=True)
    assert result.exit_code == 0, result.output
    assert _flat(result.stdout) == "Google Flights: no results."


@pytest.mark.parametrize("cap", [(), ("--max-price", "500")], ids=["no-cap", "price-cap"])
@pytest.mark.parametrize("enrich", [False, True], ids=["google", "enriched"])
def test_an_empty_envelope_with_a_pair_missing_speaks_of_the_pages_read(
    monkeypatch: pytest.MonkeyPatch, enrich: bool, cap: tuple[str, ...]
) -> None:
    _matrix_answers(monkeypatch, _answer())
    google = _withholding(_Google([]), _pair("EWR", "LAX"))
    how = ("--enrich", "--format", "envelope") if enrich else _ENVELOPE
    env = _envelope_of(_search(monkeypatch, google, "JFK,EWR", "LAX", *how, *cap))
    assert env["complete"] is False
    said = [n for n in env["notes"] if n.startswith("results:")]
    assert said == ["results: no itinerary on the pages read"]


def test_an_empty_envelope_with_every_page_read_speaks_of_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _envelope_of(_search(monkeypatch, _Google([]), "JFK,EWR", "LAX", *_ENVELOPE))
    assert env["complete"] is True
    assert "results: no itinerary in any cabin asked" in env["notes"]


_EWR_MISSING = {_pair("EWR", "LAX"): GfUpstreamStatusError(503)}.get
_AUTO = ("search", "--no-google-url", "--no-matrix-url", "JFK,EWR", "LAX", "--fast")


def _handed_over(
    monkeypatch: pytest.MonkeyPatch, google: _Google, *extra: str
) -> tuple[str, list[tuple[Leg, ...]]]:
    """What `auto` says on stderr as it hands JFK,EWR-LAX to Matrix, and the legs handed."""
    handed: list[tuple[Leg, ...]] = []

    def matrix(*, legs: tuple[Leg, ...], **_kw: object) -> None:
        handed.append(legs)

    monkeypatch.setattr(cli, "_run_matrix_path", matrix)
    monkeypatch.setattr(gfid, "_one_call", google)
    args = [*_AUTO, "--dep", _DEP.isoformat(), *extra]
    result = CliRunner().invoke(cli.app, args, env={"COLUMNS": "200", "NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    return _flat(result.stderr), handed


@pytest.mark.parametrize("missing", [True, False], ids=["pair-missing", "every-pair-read"])
def test_a_filtered_board_handed_to_matrix_speaks_of_the_pages_read(
    monkeypatch: pytest.MonkeyPatch, missing: bool
) -> None:
    google = _Google([("JFK", "LAX")])
    if missing:
        google.refuse = _EWR_MISSING
    said, handed = _handed_over(monkeypatch, google, "--cash-only", "--max-price", "60")
    assert len(handed) == 1
    where = " on the pages read" if missing else ""
    assert (
        "Using Matrix: no Google Flights itinerary matched a price cap of USD 60"
        f"{where} (1 rows filtered out)." in said
    )


def test_an_award_search_handed_to_matrix_speaks_of_the_pages_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def configured(_sel: cli.ProviderSelection) -> bool:
        return True

    monkeypatch.setattr(cli, "_should_run_awards", configured)
    google = _Google(
        [("JFK", "LAX")],
        refuse=_EWR_MISSING,
        marked=lambda _page: [_marked(_row(960, _DEP, "JFK", "LAX", 50.0))],
    )
    said, handed = _handed_over(monkeypatch, google, "--max-price", "60")
    assert len(handed) == 1
    assert (
        "Using Matrix: no one-ticket Google Flights itinerary matched a price cap of USD 60 "
        "on the pages read (" in said
    )


def test_a_party_with_an_infant_handed_to_matrix_speaks_of_the_pages_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google([], refuse=_EWR_MISSING)
    said, handed = _handed_over(monkeypatch, google, "--cash-only", "--pax", "1A1IL")
    assert len(handed) == 1
    assert (
        "Using Matrix: Google Flights served no rows on the pages read for a party with an infant."
        in said
    )


@pytest.mark.parametrize("typed", ["BSL,ZRH,GVA,LHR,FRA,CDG,MLH", "MLH,BSL,ZRH,GVA,LHR,FRA,CDG"])
def test_a_second_code_of_an_airport_asks_no_more_pairs(
    monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    airports = ("BSL", "ZRH", "GVA", "LHR", "FRA", "CDG")
    pairs = [(o, d) for o in _NYC for d in airports]
    alone = _pair("JFK", "BSL")
    google = _Google(
        pairs, added=lambda page: [_row(999, _DEP, "JFK", "BSL", 50.0)] * (page == alone)
    )
    env = _envelope_of(_search(monkeypatch, google, "NYC", typed, *_ENVELOPE))
    assert google.calls[0] == ((_NYC, airports), None)
    assert sorted(p for p, _ in google.calls[1:]) == sorted(_pair(o, d) for o, d in pairs)
    assert env["complete"] is True
    assert min(r["price"] for c in env["results"] for r in c["rows"]) == 50


def test_matrix_is_handed_the_codes_the_user_gave(monkeypatch: pytest.MonkeyPatch) -> None:
    google = _Google([("JFK", "BSL")])
    handed: list[tuple[Leg, ...]] = []

    def matrix(*, legs: tuple[Leg, ...], **_kw: object) -> None:
        handed.append(legs)

    monkeypatch.setattr(cli, "_run_matrix_path", matrix)
    result = _search(monkeypatch, google, "JFK", "MLH,BSL,LHR", "--fast", "--max-price", "60")
    assert result.exit_code == 0, result.output
    assert [legs[0].destinations for legs in handed] == [("MLH", "BSL", "LHR")]
    assert len(google.calls) == 1 + 2


def test_a_combined_pages_insight_takes_the_fare_of_an_airport_asked_by_its_other_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served = ("BSL", *_EAST[1:])
    pairs = [("JFK", d) for d in served]
    cheap = _pair("JFK", "BSL")
    google = _Google(
        pairs,
        fare=lambda i: 200.0 + i,
        added=lambda page: [_row(999, _DEP, "JFK", "BSL", 90.0)] * (page == cheap),
    )

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        whole = len(_asked(filters)[1]) > 1
        insight = gfid.PriceInsight(200.0, 150.0, 400.0, "USD") if whole else None
        return gfid.Board(google(filters, **kw), insight=insight)

    typed = ",".join(("MLH", *_EAST[1:]))
    env = _envelope_of(_search(monkeypatch, call, "JFK", typed, *_ENVELOPE))
    assert [(i["cheapest"], i["level"]) for i in env["insight"]] == [(90, "low"), (200, "typical")]


def test_two_failed_combined_pages_are_each_named(monkeypatch: pytest.MonkeyPatch) -> None:
    first: Page = (_EAST[:6], ("LAX",))
    google = _Google([], refuse=lambda page: GfUpstreamStatusError(503 if page == first else 502))
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *_FAST)
    assert result.exit_code == 1
    assert [p for p, _ in google.calls] == [first, (_EAST[6:], ("LAX",))]
    said = _flat(result.stderr)
    for page, status in (("1 of 2 (JFK,", 503), ("2 of 2 (BWI,", 502)):
        assert f"Google Flights page {page}" in said, said
        assert f"→LAX) is missing: Google Flights returned HTTP {status}." in said, said
    assert "airport-pair" not in said


@pytest.mark.parametrize("started", [0, 1])
def test_a_worker_that_cannot_start_loses_no_page_already_read(
    monkeypatch: pytest.MonkeyPatch, started: int
) -> None:
    """One worker reads every pair; with none, each pair is named as not read."""
    start = threading.Thread.start
    left = started

    def limited(thread: threading.Thread) -> None:
        nonlocal left
        if not left:
            raise RuntimeError("can't start new thread")
        left -= 1
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", limited)
    google = _Google([("JFK", "LAX"), ("EWR", "LAX")])
    result = _search(monkeypatch, google, "JFK,EWR", "LAX", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert sorted(r["price"] for c in env["results"] for r in c["rows"]) == [100, 101]
    assert env["complete"] is bool(started)
    line = (
        "Google Flights: 2 of 2 airport-pair pages missing (JFK→LAX, EWR→LAX): "
        "the query failed: can't start new thread."
    )
    assert (line in env["notes"]) is not bool(started)
    assert len(google.calls) == 1 + 2 * started


def test_a_later_combined_page_that_breaks_loses_no_page_already_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second: Page = (_EAST[6:], ("LAX",))
    google = _Google(
        [(o, "LAX") for o in _EAST],
        refuse=lambda page: ValueError("[bad] row") if page == second else None,
    )
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert len([r for c in env["results"] for r in c["rows"]]) == len(_EAST)
    assert env["complete"] is False
    named = [n for n in env["notes"] if n.startswith("Google Flights page 2 of 2")]
    assert len(named) == 1
    assert named[0].endswith(" is missing: the query failed: [bad] row.")


_MANY = (*_EAST, "ORD", "DFW", "DEN", "SEA", "SFO", "IAH")
_TABS_UNREAD = "Itineraries on separate tickets not read:"


@pytest.mark.parametrize("count", range(2, MAX_GF_PAIR_PAGES + 1))
def test_a_search_loads_at_most_twenty_pages(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Over 11 airports the pairs are asked beside two combined pages, whose
    Cheapest tabs take what the 20 leave: one at 17 pairs, none at 18."""
    origins = _MANY[:count]
    google = _Google([(o, "LAX") for o in origins])
    env = _envelope_of(_search(monkeypatch, google, ",".join(origins), "LAX", *_ENVELOPE))
    whole = 1 if count < 11 else 2
    omitted = max(0, 2 * whole + count - 20)
    assert (len(google.calls), len(google.cheapest)) == (whole + count, whole - omitted)
    assert len(google.calls) + len(google.cheapest) <= 20
    assert env["complete"] is (omitted == 0)
    said = [n for n in env["notes"] if n.startswith(_TABS_UNREAD)]
    assert len(said) == bool(omitted), said
    if omitted:
        assert f"{omitted} of the 2 combined pages" in said[0]


def test_a_search_with_no_room_for_a_tab_says_an_empty_answer_is_of_the_pages_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _search(monkeypatch, _Google([]), ",".join(_MANY), "LAX", *_FAST)
    assert result.exit_code == 0, result.output
    assert _flat(result.stdout) == "Google Flights: no results on the pages read."


def test_a_throttled_tab_and_the_pairs_after_it_spend_one_ladder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tab is throttled four times, then fails for a reason that ends no search."""
    tab = iter([GfThrottledError("rate-limited")] * 4 + [GfUpstreamStatusError(503)])
    google = _Google(
        [("JFK", "LAX"), ("EWR", "LAX")],
        refuse=lambda page: GfThrottledError("rate-limited") if len(page[0]) == 1 else None,
        refuse_cheapest=lambda _page: next(tab),
    )
    how = (*_ENVELOPE, "--gf-transport", "http")
    env = _envelope_of(_search(monkeypatch, google, "JFK,EWR", "LAX", *how))
    assert len(google.cheapest) == 5
    pair_reads = len(google.calls) - 1
    assert 1 <= pair_reads <= 2, "at most one read for each worker in flight"
    assert env["complete"] is False


def test_resets_on_a_page_google_then_refused_leave_the_next_page_its_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An HTTP status is an answer, so the resets before it do not count against
    the network for the page after it."""
    reset = gfid._RetryableTransportError("connection reset by peer")
    met = {
        _HALVES[0]: iter([reset, reset, GfUpstreamStatusError(503)]),
        _HALVES[1]: iter([reset]),
    }
    google = _Google(
        [(o, "LAX") for o in _EAST],
        refuse=lambda page: next(met[page], None) if page in met else None,
    )
    how = (*_ENVELOPE, "--gf-transport", "http")
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *how)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert len([r for c in env["results"] for r in c["rows"]]) == len(_EAST)
    assert [p for p, _ in google.calls[:5]] == [_HALVES[0]] * 3 + [_HALVES[1]] * 2
    assert env["complete"] is False


def test_a_failed_combined_page_leaves_its_tabs_room_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """17 airports to one leave room for one of the two Cheapest tabs."""
    origins = _MANY[:17]
    first, second = ((half, ("LAX",)) for half in (origins[:9], origins[9:]))
    google = _Google(
        [(o, "LAX") for o in origins],
        refuse=lambda page: GfUpstreamStatusError(503) if page == first else None,
        marked=lambda page: [_marked(_row(960, _DEP, "FLL", "LAX", 50.0))] * (page == second),
    )
    env = _envelope_of(_search(monkeypatch, google, ",".join(origins), "LAX", *_ENVELOPE))
    assert google.cheapest == [second]
    assert min(r["price"] for c in env["results"] for r in c["rows"]) == 50
    assert not [n for n in env["notes"] if n.startswith(_TABS_UNREAD)]
    assert env["complete"] is False


def test_a_refused_tab_counts_against_the_page_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    origins = _MANY[:17]
    google = _Google(
        [(o, "LAX") for o in origins], refuse_cheapest=lambda _page: GfUpstreamStatusError(503)
    )
    result = _search(monkeypatch, google, ",".join(origins), "LAX", *_ENVELOPE)
    env = _envelope_of(result)
    assert google.cheapest == [(origins[:9], ("LAX",))]
    assert len(google.calls) == 2 + 17
    said = " ".join(env["notes"])
    assert f"{_TABS_UNREAD} Google Flights returned HTTP 503." in said
    assert "no room for those of 1 of the 2 combined pages" in said


def _booked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The booking pages opened, each answering with one seller."""
    opened: list[str] = []

    def booking(url: str, **_kw: object) -> _gf_booking.BookingOptions:
        opened.append(url)
        return _gf_booking.BookingOptions("USD", (_gf_booking.Seller("Delta", 90.0, None, True),))

    monkeypatch.setattr(_gf_booking, "booking_options", booking)
    return opened


@pytest.mark.parametrize("count", range(2, MAX_GF_PAIR_PAGES + 1))
def test_a_search_with_sellers_loads_at_most_twenty_pages(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    opened = _booked(monkeypatch)
    origins = _MANY[:count]
    google = _Google([(o, "LAX") for o in origins])
    result = _search(monkeypatch, google, ",".join(origins), "LAX", *_JSON, "--sellers")
    assert result.exit_code == 0, result.output
    assert len(opened) == 1
    assert len(json.loads(result.stdout)["booking_options"]) == 1
    assert len(google.calls) + len(google.cheapest) + len(opened) <= 20
    whole = 1 if count < 11 else 2
    omitted = max(0, 2 * whole + count + 1 - 20)
    tabs = max(0, whole - omitted)
    assert (len(google.calls), len(google.cheapest)) == (min(whole + count, 19), tabs)
    said = _flat(result.stderr)
    assert (_TABS_UNREAD in said) is (tabs < whole)
    limit = "one search loads at most 20 Google pages, the seller lookup included"
    unread = f"1 of 18 airport-pair pages missing ({origins[-1]}→LAX): {limit}."
    assert (unread in said) is (count == 18)


@pytest.mark.parametrize("path", [_FAST, ()], ids=["fast", "default"])
def test_new_york_to_london_with_sellers_leaves_its_tab_out(
    monkeypatch: pytest.MonkeyPatch, path: tuple[str, ...]
) -> None:
    _matrix_answers(monkeypatch, _answer())
    opened = _booked(monkeypatch)
    google = _Google(_PAIRS)
    result = _search(monkeypatch, google, "NYC", "LON", *path, "--sellers")
    assert result.exit_code == 0, result.output
    assert (len(google.calls), len(google.cheapest), len(opened)) == (1 + 18, 0, 1)
    said = _flat(result.stderr)
    assert "airport-pair pages missing" not in said
    assert (
        f"{_TABS_UNREAD} one search loads at most 20 Google pages, the seller lookup included, "
        "which left no room for them." in said
    )


def test_a_pair_left_out_for_the_seller_lookup_keeps_its_reason_beside_a_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _booked(monkeypatch)
    google = _Google(
        [(o, "LAX") for o in _MANY],
        refuse=lambda page: GfThrottledError("rate-limited") if len(page[0]) == 1 else None,
    )
    how = (*_JSON, "--sellers", "--gf-transport", "http")
    result = _search(monkeypatch, google, ",".join(_MANY), "LAX", *how)
    assert result.exit_code == 0, result.output
    left = _MANY[-1]
    assert _pair(left, "LAX") not in google.pages()
    assert f"1 of 18 airport-pair pages missing ({left}→LAX): one search" in _flat(result.stderr)


@pytest.mark.parametrize(("currency", "stated"), [("USD", True), ("EUR", False)])
def test_a_filtered_insight_is_restated_from_a_pairs_fare_in_its_currency(
    monkeypatch: pytest.MonkeyPatch, currency: str, stated: bool
) -> None:
    """The cap leaves no row of the combined page and one of a pair page."""

    def call(filters: Any, **_kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        whole = _asked(filters) == _WHOLE
        rows = [_row(1, _DEP, "JFK", "LHR", 500.0)] if whole else []
        if _asked(filters) == _pair("EWR", "LCY"):
            rows = [_row(2, _DEP, "EWR", "LCY", 90.0)]
        insight = gfid.PriceInsight(500.0, 150.0, 400.0, currency) if whole else None
        return gfid.Board(rows, insight=insight)

    monkeypatch.setattr(gfid, "_one_call", call)
    leg = Leg(origins=_NYC, destinations=_LON, date=_DEP)
    board = cli._gflight_search((leg,), SearchOptions(max_price=100), 10)
    assert isinstance(board, gfid.Board)
    assert board.insight == (gfid.PriceInsight(90.0, 150.0, 400.0, "USD") if stated else None)


_HALVES: tuple[Page, Page] = ((_EAST[:6], ("LAX",)), (_EAST[6:], ("LAX",)))
_ODD = "the query failed: too many redirects"


@pytest.mark.parametrize(
    ("met", "why", "ends"),
    [
        (
            (GfUpstreamStatusError(503), TooManyRedirects("too many redirects")),
            ("Google Flights returned HTTP 503", _ODD),
            "Google Flights returned HTTP 503. Use --backend matrix, or fetch the page the other "
            "way with --gf-transport http or browser.",
        ),
        (
            (TooManyRedirects("too many redirects"), GfUpstreamStatusError(503)),
            (_ODD, "Google Flights returned HTTP 503"),
            "Google Flights query failed: too many redirects",
        ),
    ],
    ids=["second", "first"],
)
def test_two_combined_pages_are_each_named_where_one_breaks_untyped(
    monkeypatch: pytest.MonkeyPatch,
    met: tuple[Exception, Exception],
    why: tuple[str, str],
    ends: str,
) -> None:
    google = _Google([], refuse=lambda page: met[_HALVES.index(page)])
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *_FAST)
    assert result.exit_code == 1
    assert google.pages() == list(_HALVES)
    said = _flat(result.stderr)
    for page, reason in zip(("1 of 2 (JFK,", "2 of 2 (BWI,"), why, strict=True):
        assert f"Google Flights page {page}" in said, said
        assert f"→LAX) is missing: {reason}." in said, said
    assert ends in said.rpartition("is missing:")[2], said


def test_a_first_combined_page_that_breaks_ends_no_later_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google(
        [(o, "LAX") for o in _EAST],
        refuse=lambda page: TooManyRedirects("too many redirects") if page == _HALVES[0] else None,
    )
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert len(google.calls) == 2 + 12
    assert len([r for c in env["results"] for r in c["rows"]]) == 12
    assert env["complete"] is False
    assert any(n.startswith("Google Flights page 1 of 2") and _ODD in n for n in env["notes"])


def test_a_single_combined_page_that_breaks_is_said_as_one_page_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google(_PAIRS, refuse=lambda _page: TooManyRedirects("too many redirects"))
    result = _search(monkeypatch, google, "NYC", "LON", *_FAST)
    assert (result.exit_code, len(google.calls)) == (1, 1)
    assert _flat(result.stderr) == "Google Flights query failed: too many redirects"


def test_rows_filtered_on_the_pair_pages_alone_are_said_as_filtered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def added(page: Page) -> list[gfid.GFlightWithId]:
        return [_row(999, _DEP, "EWR", "LCY", 90.0)] if page == _pair("EWR", "LCY") else []

    google = _Google([], added=added)
    result = _search(monkeypatch, google, "NYC", "LON", *_FAST, "--max-price", "60")
    assert result.exit_code == 0, result.output
    said = _flat(result.stderr)
    assert "no itinerary matched a price cap of USD 60 (1 rows filtered out)." in said, said


def test_the_cheapest_tabs_own_row_cap_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    google = _Google(_PAIRS)

    def call(filters: Any, *, cheapest: bool = False, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        cap = 150.0 if cheapest else 210.0 if _asked(filters) == _WHOLE else 700.0
        return gfid.Board(google(filters, cheapest=cheapest, **kw), capped_at={"USD": cap})

    assert _board(monkeypatch, call, separate_tickets="show").capped_at == {"USD": 150.0}


def test_the_hidden_separate_tickets_of_every_combined_page_are_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google(
        [(o, "LAX") for o in _EAST],
        marked=lambda page: [_marked(_row(960, _DEP, page[0][0], "LAX", 50.0))],
    )
    argv = (*_FAST, "--no-separate-tickets")
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *argv)
    assert result.exit_code == 0, result.output
    assert len(google.cheapest) == 2
    assert "2 itineraries on separate tickets hidden" in _flat(result.stderr)


@pytest.mark.parametrize("origins", [("JFK", "EWR"), _EAST], ids=["one-page", "two-pages"])
def test_the_combined_pages_history_and_facets_are_the_searchs(
    monkeypatch: pytest.MonkeyPatch, origins: tuple[str, ...]
) -> None:
    google = _Google([(o, "LAX") for o in origins])
    told: list[float] = []

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        price = 1000.0
        if len(_asked(filters)[0]) > 1:
            told.append(price := 1.0 + len(told))
        history = gfid.PriceHistory(((_DEP, price),), "USD")
        facets = gfid.RouteFacets("USD", price, 2000.0, 60, 600, 30, 300, (), (), ())
        return gfid.Board(google(filters, **kw), history=history, facets=facets)

    monkeypatch.setattr(gfid, "_one_call", call)
    board = cli._gflight_search(
        (Leg(origins=origins, destinations=("LAX",), date=_DEP),), SearchOptions(), 10
    )
    assert isinstance(board, gfid.Board)
    histories = [h for h in (board.history, *board.page_histories) if h is not None]
    facets = [f for f in (board.facets, *board.page_facets) if f is not None]
    assert told == [1.0, 2.0][: len(told)]
    assert [h.points[0][1] for h in histories] == told
    assert [f.price_low for f in facets] == told
    assert (len(board.page_histories), len(board.page_facets)) == (
        (0, 0) if len(told) == 1 else (2, 2)
    )


@pytest.mark.parametrize(
    ("origins", "pages"),
    [(("JFK",), 1), (("JFK", "EWR"), 1), (_EAST, 2)],
    ids=["one-pair", "one-combined-page", "two-combined-pages"],
)
def test_a_cheapest_tab_that_breaks_untyped_leaves_its_page_answered(
    monkeypatch: pytest.MonkeyPatch, origins: tuple[str, ...], pages: int
) -> None:
    google = _Google(
        [(o, "LAX") for o in origins],
        refuse_cheapest=lambda _page: TooManyRedirects("too many redirects"),
    )

    def call(filters: Any, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        insight = gfid.PriceInsight(100.0, 150.0, 300.0, "USD")
        return gfid.Board(google(filters, **kw), insight=insight)

    result = _search(monkeypatch, call, ",".join(origins), "LAX", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert len(google.cheapest) == pages
    env = _envelope_of(result)
    assert len([r for c in env["results"] for r in c["rows"]]) == len(origins)
    assert len(env["insight"]) == pages
    assert env["complete"] is False
    said = _flat(result.stderr)
    assert "is missing" not in said, said
    unread = "separate tickets not read: the query failed: too many redirects."
    assert said.count(unread) == pages, said


def test_the_multi_page_note_says_an_untyped_tab_error_costs_that_tab_alone() -> None:
    """The memory note on paged searches states what a tab that breaks untyped costs."""
    note = Path(__file__).resolve().parent.parent / "docs/memories/gf_multi_page_legs.md"
    text = " ".join(note.read_text(encoding="utf-8").split())
    assert (
        "Any error in a tab leaves the page's board as it was. An untyped one costs that tab "
        "alone: the next page is still asked, and the tab's line says "
        "`the query failed: <error>`." in text
    )


@pytest.mark.parametrize("hide", [(), ("--no-separate-tickets",)], ids=["show", "hide"])
@pytest.mark.parametrize(("origins", "pages"), [(("JFK",), 1), (_EAST, 2)], ids=["one", "two"])
def test_a_cheapest_tab_row_the_filter_cannot_read_costs_that_tab_alone(
    monkeypatch: pytest.MonkeyPatch, origins: tuple[str, ...], pages: int, hide: tuple[str, ...]
) -> None:
    bad_id: Any = 99  # the row parser passes an id of any type on
    google = _Google(
        [(o, "LAX") for o in origins],
        marked=lambda page: [
            replace(_marked(_row(960, _DEP, page[0][0], "LAX", 50.0)), flight_id=bad_id)
        ],
    )
    argv = (*_ENVELOPE, *hide, "--extension", "MAXCONNECT 5:00")
    result = _search(monkeypatch, google, ",".join(origins), "LAX", *argv)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert len([r for c in env["results"] for r in c["rows"]]) == len(origins)
    assert env["complete"] is False
    unread = "separate tickets not read: the query failed: 1 validation error for Slice"
    assert _flat(result.stderr).count(unread) == len(google.cheapest) == pages, result.stderr


def test_an_untyped_reason_that_ends_in_a_full_stop_is_said_with_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = TooManyRedirects("30 redirects followed. See the page for more details.")
    google = _Google([("JFK", "LAX")], refuse_cheapest=lambda _page: error)
    result = _search(monkeypatch, google, "JFK", "LAX", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert _flat(result.stderr).endswith(f"not read: the query failed: {error}"), result.stderr


def _returns_refused(pairs: list[tuple[str, str]], *pages: Page, tab: Exception) -> _Google:
    """A Google that refuses every return board of `pages` with a 503, and breaks
    their Cheapest tabs with `tab`."""

    def refuse(page: Page) -> Exception | None:
        pinned = google.calls[-1][1] is not None
        return GfUpstreamStatusError(503) if pinned and page in pages else None

    google = _Google(
        pairs, refuse=refuse, refuse_cheapest=lambda page: tab if page in pages else None
    )
    return google


@pytest.mark.parametrize("stops", [True, False], ids=["throttled", "untyped"])
def test_a_tab_that_fails_after_its_pages_returns_were_refused_is_acted_on(
    monkeypatch: pytest.MonkeyPatch, stops: bool
) -> None:
    """One outbound a page, and page 2 of 4 refuses its one return board."""
    pairs = [("JFK", "LHR"), ("JFK", "VIE"), ("IAD", "LHR"), ("IAD", "VIE")]
    tab = GfThrottledError("rate-limited") if stops else TooManyRedirects("too many redirects")
    google = _returns_refused(pairs, _EX6_PAGES[1], tab=tab)
    argv = (*_ENVELOPE, "--gf-transport", "http")
    result = _search(monkeypatch, google, ",".join(_EX6_FROM), ",".join(_EX6_TO), *argv, ret=True)
    assert result.exit_code == 0, result.output
    asked = _EX6_PAGES[:2] if stops else _EX6_PAGES
    assert [p for p, pin in google.calls if pin is not None] == asked
    assert list(dict.fromkeys(google.cheapest)) == asked
    said = _flat(result.stderr)
    assert "is missing: Google Flights returned HTTP 503." in said, said
    why = "Google Flights rate-limited" if stops else _ODD
    assert said.count(f"{_TABS_UNREAD} {why}.") == 1, said


@pytest.mark.parametrize(
    ("argv", "lines"),
    [
        (_FAST, 1),
        ((), 1),
        ((*_FAST, "--cabin", "economy,business"), 2),
        ((*_FAST, "--cabin", "economy,business", "--gf-transport", "browser"), 2),
    ],
    ids=["google", "default", "cabins", "cabins-in-chrome"],
)
def test_a_tab_that_breaks_beside_refused_returns_is_said_with_the_refusal(
    monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...], lines: int
) -> None:
    _matrix_answers(monkeypatch, _answer())
    google = _returns_refused(
        [("JFK", "LAX")], _pair("JFK", "LAX"), tab=TooManyRedirects("too many redirects")
    )

    def browser(filters: Any, *, headed: bool, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        del headed
        return google(filters, **kw)

    monkeypatch.setattr(gfid, "_one_call_browser", browser)
    result = _search(monkeypatch, google, "JFK", "LAX", *argv, ret=True)
    said = _flat(result.output)
    assert said.lower().count(f"itineraries on separate tickets not read: {_ODD}.") == lines, said
    assert said.count("Google Flights returned HTTP 503") >= 1, said


@pytest.mark.parametrize("unread", [0, 2])
def test_the_rows_of_a_tab_the_filter_cannot_read_are_counted_as_unread(
    monkeypatch: pytest.MonkeyPatch, unread: int
) -> None:
    """`unread` rows the parser could not read, and one on separate tickets that
    the filter could not: Google lists a flight on any of them."""
    bad_id: Any = 99
    marked = replace(_marked(_row(960, _DEP, "JFK", "LAX", 50.0)), flight_id=bad_id)
    google = _Google([("JFK", "LAX")], marked=lambda _page: [marked])

    def call(filters: Any, *, cheapest: bool = False, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        board = google(filters, cheapest=cheapest, **kw)
        return gfid.Board(board, unread=unread) if cheapest else board

    result = _search(monkeypatch, call, "JFK", "LAX", *_ENVELOPE, "--extension", "MAXCONNECT 5:00")
    notes = _envelope_of(result)["notes"]
    rows = f"Google Flights: {unread + 1} economy rows its pages served could not be read"
    assert any(n.startswith(rows) for n in notes), notes


@pytest.mark.parametrize("ret", [False, True], ids=["one-way", "round-trip"])
@pytest.mark.parametrize("failed", [0, 1], ids=["first-refused", "second-refused"])
def test_a_broken_tab_is_said_where_another_pages_refusal_ends_the_search(
    monkeypatch: pytest.MonkeyPatch, failed: int, ret: bool
) -> None:
    google = _Google(
        [],
        refuse=lambda page: GfUpstreamStatusError(503) if page == _HALVES[failed] else None,
        refuse_cheapest=lambda _page: TooManyRedirects("too many redirects"),
    )
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *_FAST, ret=ret)
    assert result.exit_code == 1, result.output
    said = _flat(result.stderr)
    unread = f"): itineraries on separate tickets not read: {_ODD}."
    assert said.count(unread) == 1, said
    assert f"Google Flights page {2 - failed} of 2 (" in said.partition(unread)[0], said


def test_a_tabs_stop_that_ends_an_empty_search_is_said_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google = _Google([], refuse_cheapest=lambda _page: GfThrottledError("rate-limited"))
    argv = (*_FAST, "--gf-transport", "http")
    result = _search(monkeypatch, google, ",".join(_EAST), "LAX", *argv)
    assert result.exit_code == 1, result.output
    said = _flat(result.stderr)
    assert said.count("Google Flights rate-limited") == 1, said


def test_a_cabins_throttled_tab_names_no_browser_where_chrome_could_not_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every cabin is asked over http once Chrome cannot open."""
    wall = GfThrottledError("rate-limited")
    google = _returns_refused([("JFK", "LAX")], _pair("JFK", "LAX"), tab=wall)

    def browser(*_a: Any, **_kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        raise GfBrowserUnavailableError("no Chrome")

    monkeypatch.setattr(gfid, "_one_call_browser", browser)
    argv = (*_FAST, "--cabin", "economy,business", "--gf-transport", "browser")
    said = _flat(_search(monkeypatch, google, "JFK", "LAX", *argv, ret=True).stderr)
    unread = "itineraries on separate tickets not read: Google Flights rate-limited."
    assert said.count(unread) == 2, said


@pytest.mark.parametrize(
    ("broken", "beside"),
    [({"flight_id": 99}, True), ({"amenities": None}, False)],
    ids=["row-check", "cabin-check"],
)
def test_a_tab_fare_listed_in_a_second_cabin_that_cannot_be_read_is_counted_as_unread(
    monkeypatch: pytest.MonkeyPatch, broken: dict[str, Any], beside: bool
) -> None:
    """The tab lists AA960 in first on one ticket and again in economy on separate
    tickets, the listing `+CABIN 3` takes. AA961, `beside` it, is taken on one
    ticket, so the base board shows it and it is not unread."""

    def listed(number: int, cabin: str, **kw: Any) -> gfid.GFlightWithId:
        row = _row(number, _DEP, "JFK", "LAX", 50.0)
        return replace(_booked_in(row, cabin), others=(replace(_marked(row), **kw),))

    rows = [listed(961, "ECONOMY")] * beside + [listed(960, "FIRST", **broken)]
    google = _Google([("JFK", "LAX")], marked=lambda _page: rows)
    monkeypatch.setattr(cli, "_matrix_into", _matrix_lists(("AA960", _DEP, "JFK", "LAX")))
    argv = ("--enrich", "--format", "json", "--cabin", "economy", "--ext", "+CABIN 3")
    result = _search(monkeypatch, google, "JFK", "LAX", *argv)
    assert _matrix_only_reasons(result) == [["google_unread"]]
    assert json.loads(result.stdout)["cross_check"]["google"]["unread"] == 1


@pytest.mark.parametrize(
    ("first", "last", "bad", "unparsed", "returns", "lost"),
    [
        (GfUpstreamStatusError(503), GfUpstreamStatusError(503), 1, 2, 3, 3),
        (GfUpstreamStatusError(503), GfUpstreamStatusError(503), 0, 2, 3, 2),
        (_unreadable(3), GfUpstreamStatusError(503), 0, 0, 3, 3),
        (GfUpstreamStatusError(503), _unreadable(3), 1, 0, 3, 4),
        (_unreadable(3), GfThrottledError("rate-limited"), 0, 0, 1, 3),
    ],
    ids=["tab-broke", "tab-read", "first-return", "last-return", "throttled"],
)
def test_the_rows_left_unread_on_a_page_whose_returns_were_refused_are_counted_once(
    monkeypatch: pytest.MonkeyPatch,
    first: GfBackendError,
    last: GfBackendError,
    bad: int,
    unparsed: int,
    returns: int,
    lost: int,
) -> None:
    """Page 2 of 4 has two outbounds and is refused both their returns, `first` then
    `last`, and `lost` rows go unread on those returns and its Cheapest tab: `bad`
    the filter breaks on and `unparsed` the parser could not read. Each of the 4
    outbound pages and the `returns` other pages' returns leaves one row unread."""
    second, bad_id = _EX6_PAGES[1], cast("Any", 99)
    broken = replace(_marked(_row(960, _DEP, "JFK", "VIE", 50.0)), flight_id=bad_id)

    def refuse(page: Page) -> Exception | None:
        pin = google.calls[-1][1]
        return None if pin is None or page != second else first if pin == 1 else last

    google = _Google(
        [("JFK", "LHR"), ("JFK", "VIE"), ("IAD", "LHR"), ("IAD", "VIE"), ("LGA", "VIE")],
        refuse=refuse,
        marked=lambda page: [broken] * bad if page == second else [],
        unread=1,
    )

    def call(filters: Any, *, cheapest: bool = False, **kw: Any) -> gfid.Board[gfid.GFlightWithId]:
        board = google(filters, cheapest=cheapest, **kw)
        on_second = cheapest and google.cheapest[-1] == second
        return gfid.Board(board, unread=unparsed) if on_second else board

    argv = (*_ENVELOPE, "--gf-transport", "http", "--extension", "MAXCONNECT 5:00")
    result = _search(monkeypatch, call, ",".join(_EX6_FROM), ",".join(_EX6_TO), *argv, ret=True)
    assert result.exit_code == 0, result.output
    notes = _envelope_of(result)["notes"]
    rows = f"Google Flights: {4 + returns + lost} economy rows its pages served could not be read"
    assert any(n.startswith(rows) for n in notes), notes


@pytest.mark.parametrize("own", [0, 1], ids=["none-on-the-page", "one-on-the-page"])
def test_a_tab_the_filter_breaks_on_adds_no_row_over_the_stop_ceiling(
    monkeypatch: pytest.MonkeyPatch, own: int
) -> None:
    """The tab holds a one-stop row, then one the filter breaks on, so both are
    unread. The page has `own` one-stop rows, which the ceiling line still counts."""
    bad_id: Any = 99
    broken = replace(_marked(_row(960, _DEP, "JFK", "LAX", 50.0)), flight_id=bad_id)
    google = _Google(
        [("JFK", "LAX")],
        added=lambda _page: [_one_stop(900, "JFK", "LAX")] * own,
        marked=lambda _page: [_marked(_one_stop(910, "JFK", "LAX")), broken],
    )
    argv = (*_ENVELOPE, "--stops", "0", "--extension", "MAXCONNECT 5:00")
    result = _search(monkeypatch, google, "JFK", "LAX", *argv)
    assert result.exit_code == 0, result.output
    notes = _envelope_of(result)["notes"]
    assert any(n.startswith("Google Flights: 2 economy rows its pages") for n in notes), notes
    over = [n for n in notes if "over the stop ceiling" in n]
    assert len(over) == own, notes
    assert all(n.startswith("Google Flights returned 1 row over") for n in over), over
