# pyright: reportPrivateUsage=false
"""Google's server error on a search page is named, not read as a re-shaped page.

Google sometimes answers a search page with HTTP 200 and a `ds:1` that holds an
RPC status, `[13, null, [ErrorResponse]]`, ending `errorHasStatus: true` where a
board's blob ends on `sideChannel`. The two fixtures are live NYC-LON pages of
that shape, trimmed to their scripts: in one the `ds:1` blob is the page's last,
in the other it comes before `ds:4`.
"""

from __future__ import annotations

import contextlib
import contextvars
import gzip
import http.server
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast, override

import pytest
from curl_cffi import Curl, CurlECode, CurlError, CurlOpt
from curl_cffi.requests import Session
from curl_cffi.requests import exceptions as curl_exc
from fli.search.client import (  # pyright: ignore[reportMissingTypeStubs]
    DEFAULT_TIMEOUT as REQUEST_TIMEOUT,
)
from rich.console import Console
from typer.testing import CliRunner

from conftest import GFLIGHT_PAGE_DIR, _ds1, _page
from flight_cli import _doctor, _gf_browser, _gf_calgraph, cli
from flight_cli import _gflight_ids as gfid
from flight_cli._gf_common import PageFetch
from flight_cli._gf_errors import (
    GfBackendError,
    GfPageShapeError,
    GfResultsWithheldError,
    GfSearchServerError,
    GfThrottledError,
    GfTransportError,
)
from flight_cli.models import SearchResult
from test_gf_full_board import _DEP, _RET, _SEARCH, _URL, _no_matrix, _one_way_filters
from test_gf_rung_parity import (
    _MATRIX,
    _NO_BOARD,
    _answered,
    _chrome,
    _html,
    _read_by_chrome,
    _search,
    _shape,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from click.testing import Result

_ERROR_PAGES = [
    "page_ds1_error_status13.html.gz",
    "page_ds1_error_status13_before_ds4.html.gz",
]
_BOARDLESS = "Google Flights' search page carried no readable ds:1 payload; the page shape changed"
_TOO_SHORT = (
    "ds:1 decoded to 2 top-level entries, too few to hold a board at [2, 3]; "
    "the payload layout changed"
)


def _error_page(name: str = _ERROR_PAGES[0]) -> str:
    return gzip.decompress((GFLIGHT_PAGE_DIR / name).read_bytes()).decode()


def _read(html: str) -> gfid.Board[gfid.GFlightWithId]:
    return gfid._rows_from_page_html(PageFetch(html, _URL, 200))


def _outcome(html: str) -> object:
    """A page's rows and what the board says beside them, or its refusal."""
    try:
        board = _read(html)
    except GfBackendError as e:
        return type(e), str(e)
    return list(board), vars(board)


def _committed_pages() -> list[Any]:
    plain = sorted(GFLIGHT_PAGE_DIR.glob("*.json"))
    zipped = sorted((GFLIGHT_PAGE_DIR / "rung_parity").glob("*.json.gz"))
    return [
        *(pytest.param(_page(p.read_text()), id=p.name) for p in plain),
        *(pytest.param(_page(gzip.decompress(p.read_bytes()).decode()), id=p.name) for p in zipped),
    ]


def _no_status(_html: str) -> None:
    return None


def _none_parsed() -> str:
    """The three-row JFK-LAX capture with every row read and none parsed."""
    payload: list[Any] = json.loads(_ds1("ds1_jfk_lax_3rows.json"))
    for row in gfid._rows_from_ds1(payload).rows:
        row[0][2][0][20] = None
    return json.dumps(payload)


# ───────────────────────── the page is named ─────────────────────────


@pytest.mark.parametrize("name", _ERROR_PAGES)
def test_a_ds1_holding_a_server_error_is_that_error(name: str) -> None:
    """Red at the base, which raised `_BoardlessPageError`: "carried no readable
    ds:1 payload; the page shape changed"."""
    with pytest.raises(GfSearchServerError) as caught:
        _read(_error_page(name))
    assert caught.value.code == 13
    assert not isinstance(caught.value, GfPageShapeError)


@pytest.mark.parametrize("html", _committed_pages())
def test_no_committed_page_reads_as_a_server_error(
    html: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard, green at the base by behavior: every committed page reads as
    it did before the detector, rows or refusal. Red at the base only on the
    missing name."""
    assert gfid._ds1_error_status(html) is None
    read = _outcome(html)
    monkeypatch.setattr(gfid, "_ds1_error_status", _no_status)
    assert _outcome(html) == read


@pytest.mark.parametrize(
    ("html", "refusal", "message"),
    [
        pytest.param(_NO_BOARD, gfid._BoardlessPageError, re.escape(_BOARDLESS), id="no-ds1"),
        pytest.param(
            _error_page().replace("({key: 'ds:1'", "({key: 'ds:4'"),
            gfid._BoardlessPageError,
            re.escape(_BOARDLESS),
            id="error-keyed-ds4",
        ),
        pytest.param(
            _error_page().replace("data:[13,null,", "data:[13,null,,"),
            gfid._BoardlessPageError,
            re.escape(_BOARDLESS),
            id="undecodable-status",
        ),
        pytest.param(
            _error_page().replace("data:[13,", "data:[true,"),
            gfid._BoardlessPageError,
            re.escape(_BOARDLESS),
            id="bool-code",
        ),
        pytest.param(
            _page("[null, null]"), GfPageShapeError, re.escape(_TOO_SHORT), id="too-short"
        ),
        pytest.param(
            _page(_ds1("ds1_blocks_relocated.json")),
            GfPageShapeError,
            r"ds:1 holds flight rows at \[[\d, ]+\], not at \[2, 3\] \(found 0 there\); "
            r"the payload layout changed",
            id="rows-elsewhere",
        ),
        pytest.param(
            _page(_none_parsed()),
            gfid._PageUnreadError,
            r"none of 3 Google Flights rows parsed; the row shape changed",
            id="none-parsed",
        ),
    ],
)
def test_a_real_shape_change_keeps_its_type_and_message(
    html: str, refusal: type[GfBackendError], message: str
) -> None:
    """A guard, green at the base by behavior: a page with no server error in
    its `ds:1` is refused as the base refused it."""
    with pytest.raises(GfBackendError) as caught:
        _read(html)
    assert type(caught.value) is refusal
    assert re.match(message, str(caught.value))


@pytest.mark.parametrize(
    ("bags", "remedy"),
    [
        (False, "use [bold]--backend matrix[/]"),
        (True, "drop [bold]--bags[/] to search Matrix, which prices no bags"),
    ],
    ids=["plain", "bags"],
)
def test_the_refusal_names_the_server_error_and_its_code(bags: bool, remedy: str) -> None:
    """Red at the base, which had no type to render; its page rendered as
    "Google Flights' page shape changed"."""
    refusal = cli._gf_refusal(GfSearchServerError(13), bags=bags)
    assert refusal.note == "Google Flights answered with a server error (status 13)"
    assert refusal.message == (
        "[yellow]Google Flights answered with a server error (status 13).[/] "
        f"Retry later, or {remedy}."
    )


def test_doctor_reads_the_server_error_as_upstream() -> None:
    """Red at the base, where the page read as "shape", a cause that does not
    lift on its own."""
    assert _doctor._classify(GfSearchServerError(13)) == (
        "upstream",
        "Google Flights answered the search with a server error (status 13)",
    )


def test_the_price_graph_does_not_refuse_on_a_server_error() -> None:
    """A guard, green at the base, which suppressed the page as a shape error:
    the graph is its own request."""
    _gf_calgraph._refuse_a_wall(PageFetch(_error_page(), _URL, 200))


# ───────────────────────── the page without results ─────────────────────────

# The whole `ds:1` of a page Google served in place of a board, captured
# 2026-12-25 with its token redacted.
_STUB: list[Any] = [
    [None, None, 0, "<token>"],
    [[8, *[None] * 7, [*[None] * 7, [8, 9, 10, 11, 12]]]],
]


def test_a_page_without_results_is_not_a_shape_change() -> None:
    """Red at 0062f4c, which said "the payload layout changed"."""
    with pytest.raises(GfBackendError) as caught:
        gfid._rows_from_ds1(_STUB)
    assert not isinstance(caught.value, GfPageShapeError)
    assert type(caught.value) is GfResultsWithheldError
    assert "without results" in str(caught.value)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        [None, None],
        _STUB[:1],
        [*_STUB, None],
        [[None, None, 0, None], _STUB[1]],
        [[], _STUB[1]],
        ["<token>", _STUB[1]],
        [_STUB[0], None],
        [_STUB[0], "x"],
    ],
    ids=repr,
)
def test_any_other_short_payload_is_a_shape_change(payload: list[Any]) -> None:
    with pytest.raises(GfPageShapeError, match="too few to hold a board"):
        gfid._rows_from_ds1(payload)


def test_a_stub_beside_a_board_does_not_hide_it() -> None:
    html = _page(json.dumps(_STUB)) + _page(_ds1("ds1_jfk_lax_3rows.json"))
    assert len(_read(html)) == 3


def test_the_price_graph_does_not_refuse_on_a_page_without_results() -> None:
    """The graph is its own request, as it is beside a server error."""
    _gf_calgraph._refuse_a_wall(PageFetch(_page(json.dumps(_STUB)), _URL, 200))


def test_a_page_without_results_is_read_once_on_either_rung(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    page = _page(json.dumps(_STUB))
    fake = gf_session(page)
    with pytest.raises(GfResultsWithheldError):
        gfid._one_call_laddered(_one_way_filters(), gfid.HTTP_TRANSPORT)
    chrome = _chrome(monkeypatch, tmp_path, page)
    with pytest.raises(GfResultsWithheldError):
        gfid._one_call_laddered(_one_way_filters(), gfid.GfTransport(mode="browser"))
    assert (len(fake.gets), len(chrome.gotos)) == (1, 1)


def test_doctor_reads_a_page_without_results_as_rejected() -> None:
    """Not retryable, since a later read of the URL returned the same page, and
    not "shape", since the parser is working."""
    error = GfResultsWithheldError("Google Flights served the search page without results")
    assert _doctor._classify(error) == ("rejected", str(error))
    assert "rejected" not in _doctor.RETRYABLE


# ───────────────────────── the page is read again ─────────────────────────

_THROTTLED = "<html><body>Our systems have detected unusual traffic</body></html>"
_SERVER_ERROR_PAUSE = gfid._SERVER_ERROR_PAUSES_S[0]


class _Clock:
    """`time`, recording each sleep rather than taking it. A sleep advances
    `monotonic` by its length, so every thread shares one timeline and the sum
    of the sleeps is the wall wait."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Named after `gf_session`, whose own stand-in this replaces: pytest sets
    fixtures up in the order a test names them."""
    recorder = _Clock()
    monkeypatch.setattr(gfid, "time", recorder)
    return recorder


def _http() -> gfid.Board[gfid.GFlightWithId]:
    return gfid._one_call_laddered(_one_way_filters(), gfid.HTTP_TRANSPORT)


def test_a_server_error_then_the_board_reads_the_board_after_a_pause(
    gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """Red at the base by its sleeps, `[]`: it read the page again at once, as
    one with no board."""
    fake = gf_session(_error_page(), _html("ds1_nyc_lon_token"))
    board = _http()
    assert (_shape(board), len(fake.gets), clock.sleeps) == ((300, 488.0), 2, [2.0])


def test_a_server_error_twice_then_the_board_pauses_longer_the_second_time(
    gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """Red at the base by its sleeps, `[]`."""
    fake = gf_session(_error_page(), _error_page(), _html("ds1_nyc_lon_token"))
    board = _http()
    assert (_shape(board), len(fake.gets), clock.sleeps) == ((300, 488.0), 3, [2.0, 6.0])


def test_a_server_error_throughout_is_refused_as_one_after_three_reads(
    gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """Red at the base, which refused it as `_BoardlessPageError` after three
    reads and no pause."""
    fake = gf_session(_error_page())
    with pytest.raises(GfSearchServerError) as caught:
        _http()
    assert (caught.value.code, len(fake.gets), clock.sleeps) == (13, 3, [2.0, 6.0])


@pytest.mark.parametrize(
    ("errors", "gets", "sleeps"), [(1, 4, [2.0]), (2, 5, [2.0, 6.0])], ids=["once", "twice"]
)
def test_a_re_read_that_meets_no_board_gets_its_own_three_reads(
    errors: int, gets: int, sleeps: list[float], gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """A guard, the figure `gf_request_budget.md` states: a re-read is a whole
    page read, so a page with no `ds:1` behind the error gets its three."""
    fake = gf_session(*[_error_page()] * errors, _NO_BOARD)
    with pytest.raises(gfid._BoardlessPageError):
        _http()
    assert (len(fake.gets), clock.sleeps) == (gets, sleeps)


def test_a_server_error_then_a_throttle_spends_no_more_than_the_ladder(
    gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """Red at the base, which spent 7 GETs: three reads of the page, then a
    ladder of its own. Each re-read is one of the call's wall attempts here."""
    fake = gf_session(_error_page(), _error_page(), _THROTTLED)
    with pytest.raises(GfThrottledError):
        _http()
    assert (len(fake.gets), clock.sleeps[:2]) == (5, [2.0, 6.0])


def test_a_server_error_spends_no_rung_of_the_shared_ladder(
    gf_session: Callable[..., Any], clock: _Clock
) -> None:
    """A guard, green at the base by behavior, which never brought this page
    to the ladder; red there on the type. The shared round is the per-IP
    wall's, and a server error on one page says nothing about it."""
    gf_session(_error_page())
    with gfid.shared_throttle_ladder():
        ladder = gfid._fanout_ladder.get()
        assert ladder is not None
        with pytest.raises(GfSearchServerError):
            _http()
        assert (ladder._wall.spent, ladder._wall.owner) == (0, None)
    assert clock.sleeps == [2.0, 6.0]


def test_a_server_error_frees_a_sibling_parked_on_the_throttle_round(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red while the arm kept the round through its pauses, where B read its
    board only after A's whole call. A owns the round, B parks on it, and A's
    re-read meets the server error: A is no longer probing the wall, so B is
    freed before A pauses."""
    gf_session(_html("ds1_nyc_lon_token"))
    board = _html("ds1_nyc_lon_token")
    pages = {"A": [_THROTTLED, _error_page(), _error_page(), board], "B": [_THROTTLED, board]}
    events: list[str] = []
    lock = threading.Lock()
    a_owns, b_throttled, b_served = threading.Event(), threading.Event(), threading.Event()

    def fetch(_filters: object, **_kw: object) -> PageFetch:
        me = threading.current_thread().name
        if me == "B":
            assert a_owns.wait(5)
        with lock:
            body = pages[me].pop(0)
            events.append(f"{me} GET {'board' if body is board else 'other'}")
        if me == "B":
            (b_served if body is board else b_throttled).set()
        return PageFetch(body, _URL, 200)

    class Clock(_Clock):
        @override
        def sleep(self, seconds: float) -> None:
            if threading.current_thread().name != "A":
                return
            if not a_owns.is_set():
                # A's throttle backoff: it owns the round, and B is let in.
                a_owns.set()
                assert b_throttled.wait(5)
            elif seconds == _SERVER_ERROR_PAUSE:
                b_served.wait(2)
            with lock:
                events.append(f"A slept {seconds}")

    monkeypatch.setattr(gfid, "_fetch_page", fetch)
    monkeypatch.setattr(gfid, "time", Clock())
    served: dict[str, int] = {}

    def run() -> None:
        served[threading.current_thread().name] = len(_http())

    with gfid.shared_throttle_ladder():
        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(run,), name=name)
            for name in ("A", "B")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    assert served == {"A": 300, "B": 300}
    assert events.index("B GET board") < events.index(f"A slept {_SERVER_ERROR_PAUSE}"), events


def test_auto_does_not_open_chrome_on_a_server_error(
    gf_session: Callable[..., Any], clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard, green at the base by behavior (no Chrome, after three reads):
    only a throttle moves `auto` to Chrome. Red at the base on the type."""
    opened: list[bool] = []

    def session(*, headed: bool) -> object:
        opened.append(headed)
        pytest.fail("auto opened Chrome on a server error")

    monkeypatch.setattr(_gf_browser, "session", session)
    fake = gf_session(_error_page())
    with pytest.raises(GfSearchServerError):
        gfid._one_call_laddered(_one_way_filters(), gfid.GfTransport(mode="auto"))
    assert (opened, len(fake.gets), clock.sleeps) == ([], 3, [2.0, 6.0])


def test_chrome_navigates_a_server_error_once_more_without_a_pause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, clock: _Clock
) -> None:
    """A guard, green at the base, which navigated again as for a page with no
    board: a navigation costs seconds, so rung 2 keeps its two."""
    chrome = _chrome(monkeypatch, tmp_path, _error_page(), _html("ds1_nyc_lon_curated"))
    board = _read_by_chrome()
    assert (_shape(board), len(chrome.gotos), clock.sleeps) == ((72, 679.0), 2, [])


def test_chrome_refuses_a_server_error_twice_as_that_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, clock: _Clock
) -> None:
    """Red at the base, which refused it as `_BoardlessPageError`."""
    chrome = _chrome(monkeypatch, tmp_path, _error_page())
    with pytest.raises(GfSearchServerError):
        _read_by_chrome()
    assert (len(chrome.gotos), clock.sleeps) == (2, [])


@pytest.mark.parametrize(
    "cabins", [(), ("--cabin", "economy,business")], ids=["one-cabin", "two-cabins"]
)
def test_a_search_pauses_at_most_eight_seconds_for_server_errors(
    cabins: tuple[str, ...],
    gf_session: Callable[..., Any],
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Red without the search's window, which paused 8 s for each page: the ten
    return pages of the round trip and its Cheapest tab, 88 s, and 96 s once a
    second cabin's outbound errs too. Green at the base, which paused for none;
    red there on the refusal it named."""
    fake = gf_session(_answered("ds1_nyc_lon_token"), _error_page())
    monkeypatch.setattr(cli, "_run_matrix_path", _no_matrix)
    argv = _search("--return", _RET.isoformat(), "--fast", *cabins)
    result = CliRunner().invoke(cli.app, argv)
    assert result.exit_code == 1, result.output
    assert sum(clock.sleeps) <= 8.0, (clock.sleeps, len(fake.gets))
    stderr = " ".join(result.stderr.split())
    assert "Google Flights answered with a server error (status 13)" in stderr, stderr
    assert "page shape" not in stderr


# ───────────────────────── the user is told ─────────────────────────

_NYC_LON = [*_SEARCH, "NYC", "LON", "--dep", _DEP.isoformat(), "--gf-transport", "http"]


def _run(
    argv: list[str], page: str, gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> Result:
    """`argv` with every Google page answering `page`, and both Matrix entry
    points stubbed: the weave's reads a capture, a hand-off runs nothing."""
    gf_session(page)

    async def matrix_into(state: dict[str, Any], *_args: object) -> None:
        state["matrix"] = SearchResult.from_api(json.loads(_MATRIX.read_text()))

    def matrix(**_kw: object) -> None:
        return None

    def offline(*_a: object) -> None:
        pytest.fail("the search reached the network")

    monkeypatch.setattr(cli, "_matrix_into", matrix_into)
    monkeypatch.setattr(cli, "_run_matrix_path", matrix)
    monkeypatch.setattr(socket.socket, "connect", offline)
    return CliRunner().invoke(cli.app, argv, env={"COLUMNS": "250"})


def _lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def test_the_envelope_hands_off_naming_the_server_error(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at the base, whose note read "Using Matrix: Google Flights' page
    shape changed.". The hand-off is otherwise the base's: exit 0, and the
    envelope's `backend` and `complete` as a page with no board leaves them."""
    argv = [*_NYC_LON, "--format", "envelope"]
    control = _run(argv, _NO_BOARD, gf_session, monkeypatch)
    result = _run(argv, _error_page(), gf_session, monkeypatch)
    assert (result.exit_code, control.exit_code) == (0, 0), result.output
    note = "Using Matrix: Google Flights answered with a server error (status 13)."
    assert note in _lines(result.stderr)
    assert "page shape" not in result.output
    env, base = json.loads(result.stdout), json.loads(control.stdout)
    assert note in env["notes"]
    assert (env["backend"], env["complete"]) == (base["backend"], base["complete"])


def test_the_default_table_names_the_server_error_beside_matrix(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at the base, which printed "Google Flights' page shape changed —
    showing Matrix only.", as a page with no board still does."""
    control = _run(_NYC_LON, _NO_BOARD, gf_session, monkeypatch)
    result = _run(_NYC_LON, _error_page(), gf_session, monkeypatch)
    assert (result.exit_code, control.exit_code) == (0, 0), result.output
    assert "Google Flights' page shape changed — showing Matrix only." in _lines(control.stdout)
    assert (
        "Google Flights answered with a server error (status 13) — showing Matrix only."
        in _lines(result.stdout)
    )
    assert "page shape" not in result.output


def test_google_alone_refuses_naming_the_server_error(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at the base, which refused as "Google Flights' page shape changed"
    at the same exit status."""
    argv = [*_NYC_LON, "--backend", "gflight", "--fast"]
    control = _run(argv, _NO_BOARD, gf_session, monkeypatch)
    result = _run(argv, _error_page(), gf_session, monkeypatch)
    assert (result.exit_code, control.exit_code) == (1, 1), result.output
    assert "Google Flights' page shape changed" in " ".join(control.stderr.split())
    assert _lines(result.stderr) == [
        "Google Flights answered with a server error (status 13). Retry later, or use "
        "--backend matrix."
    ]


def test_google_alone_refuses_naming_the_page_without_results(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at 0062f4c, which refused as "Google Flights' page shape changed"."""
    argv = [*_NYC_LON, "--backend", "gflight", "--fast"]
    result = _run(argv, _page(json.dumps(_STUB)), gf_session, monkeypatch)
    assert result.exit_code == 1, result.output
    assert _lines(result.stderr) == [
        "Google Flights served the page without results, which says nothing about the route. "
        "Use --backend matrix."
    ]


def test_the_default_search_names_the_page_without_results_beside_matrix(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at 0062f4c on the note, which said "page shape changed"."""
    result = _run(_NYC_LON, _page(json.dumps(_STUB)), gf_session, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "Google Flights served the page without results — showing Matrix only." in _lines(
        result.stdout
    )
    assert "page shape" not in result.output


@pytest.fixture(autouse=True)
def _fixed_timeout_and_width(monkeypatch: pytest.MonkeyPatch) -> None:  # pyright: ignore[reportUnusedFunction] - autouse pytest fixture
    """A 90 s limit shows on the clock only beside GETs of a known length, and an
    inherited `FLI_TIMEOUT` would change theirs. The consoles are rebuilt because
    Rich keeps the `COLUMNS` it finds when it builds one, and wraps to it."""
    monkeypatch.setattr(gfid, "REQUEST_TIMEOUT", REQUEST_TIMEOUT)
    monkeypatch.setattr(cli, "console", Console(emoji=False, width=250))
    monkeypatch.setattr(cli, "err", Console(stderr=True, emoji=False, width=250))


def test_a_google_that_never_answers_holds_the_merged_table_ninety_seconds(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every GET hangs until its own timeout; Matrix has answered."""
    clock = _Clock()

    class _Hung:
        def get(self, _url: str, *, timeout: float, **_kw: object) -> object:
            clock.now += timeout
            raise curl_exc.Timeout("no byte received")

    fake = gf_session("")
    monkeypatch.setattr(fake, "_session", _Hung)
    monkeypatch.setattr(gfid, "time", clock)

    async def matrix_into(state: dict[str, Any], *_args: object) -> None:
        state["matrix"] = SearchResult.from_api(json.loads(_MATRIX.read_text()))

    monkeypatch.setattr(cli, "_matrix_into", matrix_into)
    argv = [*_SEARCH, "JFK", "LHR", "--dep", _DEP.isoformat(), "--gf-transport", "http"]
    result = CliRunner().invoke(cli.app, argv, env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert "Google Flights was unreachable" in result.stdout
    assert "showing Matrix only" in result.stdout
    assert 60 < clock.now <= 100


def test_a_page_get_past_its_limit_is_not_sent_and_the_limit_ends_with_its_block(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    timeouts: list[float] = []

    class _Session:
        def get(self, _url: str, *, timeout: float, **_kw: object) -> object:
            timeouts.append(timeout)
            return None

    client = gf_session("")
    monkeypatch.setattr(client, "_session", _Session)
    monkeypatch.setattr(gfid, "time", clock)

    assert "page_get_limit" in vars(gfid)
    with vars(gfid)["page_get_limit"](20.0):
        gfid._get_search_page(client, _URL)
        clock.now = 19.9995
        with pytest.raises(GfTransportError) as refused:
            gfid._get_search_page(client, _URL)
    gfid._get_search_page(client, _URL)

    assert type(refused.value) is GfTransportError
    assert timeouts == [20.0, REQUEST_TIMEOUT]


@pytest.mark.parametrize(
    ("flags", "limited"), [((), True), (("--fast",), False), (("--format", "json"), False)]
)
def test_a_backend_gflight_search_has_the_limit_only_beside_matrix(
    flags: tuple[str, ...],
    limited: bool,
    gf_session: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `--backend gflight` searches the README tells apart. Every GET hangs."""
    clock = _Clock()

    def hang(_url: str, *, timeout: float, **_kw: object) -> object:
        clock.now += timeout
        raise curl_exc.Timeout("no byte received")

    async def matrix_into(state: dict[str, Any], *_args: object) -> None:
        state["matrix"] = SearchResult.from_api(json.loads(_MATRIX.read_text()))

    monkeypatch.setattr(gf_session(""), "_session", lambda: SimpleNamespace(get=hang))
    monkeypatch.setattr(gfid, "time", clock)
    monkeypatch.setattr(cli, "_matrix_into", matrix_into)
    argv = [*_SEARCH, "JFK", "LHR", "--dep", _DEP.isoformat(), "--gf-transport", "http"]
    result = CliRunner().invoke(cli.app, [*argv, "--backend", "gflight", *flags])
    assert ("showing Matrix only" in result.stdout) is limited, result.output
    assert (60 < clock.now <= 100) if limited else (clock.now >= 3 * REQUEST_TIMEOUT)


def test_a_page_get_whose_session_lookup_outlasts_the_limit_is_not_sent(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread's first lookup builds its session, which takes time of its own."""
    clock = _Clock()
    sent: list[float] = []

    def get(_url: str, *, timeout: float, **_kw: object) -> None:
        sent.append(timeout)

    def session() -> SimpleNamespace:
        clock.now += 0.005
        return SimpleNamespace(get=get)

    client = gf_session("")
    monkeypatch.setattr(client, "_session", session)
    monkeypatch.setattr(gfid, "time", clock)
    with gfid.page_get_limit(0.002), contextlib.suppress(GfTransportError):
        gfid._get_search_page(client, _URL)
    assert sent == []


def test_a_request_timeout_curl_reads_as_no_limit_sends_no_page_get_under_the_limit(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """fli accepts `FLI_TIMEOUT=0.0005`, which curl gets as 0 ms: no limit."""
    sent: list[float] = []

    def get(_url: str, *, timeout: float, **_kw: object) -> None:
        sent.append(timeout)

    client = gf_session("")
    monkeypatch.setattr(client, "_session", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(gfid, "REQUEST_TIMEOUT", 0.0005)
    with gfid.page_get_limit(20.0), contextlib.suppress(GfTransportError):
        gfid._get_search_page(client, _URL)
    assert sent == []


@pytest.fixture
def slow_build(
    gf_session: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[Any, list[int]]]:
    """fli's client on a real curl_cffi session that takes 0.5 s to build each
    request, and every timeout in milliseconds that session gives curl."""
    clock = _Clock()
    given_ms: list[int] = []
    impersonate, setopt = Curl.impersonate, Curl.setopt

    def slow(curl: Curl, *args: Any, **kwargs: Any) -> int:
        clock.now += 0.5
        return impersonate(curl, *args, **kwargs)

    def recorded(curl: Curl, option: CurlOpt, value: Any) -> int:
        if option == CurlOpt.TIMEOUT_MS:
            given_ms.append(value)
        return setopt(curl, option, value)

    client = gf_session("")
    monkeypatch.setattr(gfid, "time", clock)
    monkeypatch.setattr(Curl, "impersonate", slow)
    monkeypatch.setattr(Curl, "setopt", recorded)
    with cast("Any", Session()) as session:
        monkeypatch.setattr(client, "_session", lambda: session)
        yield client, given_ms


def test_a_page_get_built_past_the_limit_is_not_sent_and_leaves_nothing_for_the_next(
    slow_build: tuple[Any, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = slow_build
    agents: list[list[str]] = []

    class _Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            agents.append(self.headers.get_all("User-Agent", []))
            self.send_response(204)
            self.end_headers()

        @override
        def log_message(self, format: str, *args: Any) -> None:
            pass

    for name in ("http_proxy", "all_proxy", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with gfid.page_get_limit(0.25), contextlib.suppress(GfTransportError):
            gfid._get_search_page(client, url)
        sent_late = len(agents)
        gfid._get_search_page(client, url)
        server.shutdown()
    assert sent_late == 0
    assert agents == [[gfid._SEARCH_PAGE_UA]]


def test_curl_gets_the_time_left_once_the_page_get_is_built(
    slow_build: tuple[Any, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, given_ms = slow_build
    started_with: list[int] = []

    def perform(_curl: Curl) -> None:
        started_with.append(given_ms[-1])
        raise CurlError("no byte received", CurlECode.OPERATION_TIMEDOUT)

    monkeypatch.setattr(Curl, "perform", perform)
    with gfid.page_get_limit(20.0), contextlib.suppress(GfTransportError):
        gfid._get_search_page(client, "http://127.0.0.1:9/")
    with contextlib.suppress(GfTransportError):
        gfid._get_search_page(client, "http://127.0.0.1:9/")
    assert started_with == [19_500, int(REQUEST_TIMEOUT * 1000)]


def test_the_limit_tests_hold_whatever_fli_timeout_the_run_inherits(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fli reads `FLI_TIMEOUT` at import, so only a new process sees another one."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k no_such_test")
    limit_tests = [
        test_a_google_that_never_answers_holds_the_merged_table_ninety_seconds,
        test_a_page_get_past_its_limit_is_not_sent_and_the_limit_ends_with_its_block,
        test_a_backend_gflight_search_has_the_limit_only_beside_matrix,
    ]
    # The outer run's own pytest options would reselect the tests named here.
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    done = subprocess.run(  # noqa: S603 — this interpreter, on tests of this file
        [
            *(sys.executable, "-m", "pytest", "-p", "no:cacheprovider", f"--basetemp={tmp_path}/t"),
            *(f"{__file__}::{test.__name__}" for test in limit_tests),
        ],
        cwd=pathlib.Path(__file__).parents[1],
        env={**inherited, "FLI_TIMEOUT": "5", "COLUMNS": "45"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout
