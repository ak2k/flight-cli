# pyright: reportPrivateUsage=false
"""A Google board whose page answered several airport pairs is never called
complete.

On the day the `rung_parity/` pages were read, NYC-LON listed 72 rows and none
of the TAP flights EWR-LGW alone listed, so a filter that empties such a board
has not shown that no flight matches.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from conftest import _answering, _page
from flight_cli import _gflight_ids as gfid
from flight_cli import cli
from flight_cli._gf_common import PageFetch
from test_envelope import _envelope_of
from test_gf_chunked_search import _DEP, _EAST, _flat, _Google, _search
from test_gf_rung_parity import _ds1

if TYPE_CHECKING:
    from collections.abc import Callable

_LINE = (
    "lists several airport pairs on one page, which can leave out some of their fares; "
    "a search of one pair at a time can list more."
)
_PAIRS = [("JFK", "LAX"), ("EWR", "LAX")]
_ENVELOPE = ("--backend", "gflight", "--fast", "--format", "envelope")


def _said(env: dict[str, Any]) -> list[str]:
    """The notes naming a combined page, without the text they share."""
    return [n.removesuffix(_LINE).strip() for n in env["notes"] if n.endswith(_LINE)]


def _replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rung 1's GET answering with the board Google served that search."""

    def one_call(filters: Any, *, currency: str = "USD", cheapest: bool = False) -> Any:
        del currency, cheapest
        leg = filters.flight_segments[0]
        name = "ds1_ewr_lgw_curated" if len(leg.departure_airport) == 1 else "ds1_nyc_lon_curated"
        ds1 = _answering(_ds1(name), origin=None, destination=None, date=leg.travel_date)
        return gfid._rows_from_page_html(PageFetch(_page(ds1), "https://www.google.com/", 200))

    monkeypatch.setattr(gfid, "_one_call", one_call)


@pytest.mark.parametrize(
    ("origin", "destination", "routing", "rows", "complete"),
    [
        ("NYC", "LON", ("--routing", "O:TP+"), 0, False),
        ("NYC", "LON", (), 72, False),
        ("EWR", "LGW", ("--routing", "O:TP+"), 6, True),
    ],
    ids=["filtered-to-none", "unfiltered", "one-pair"],
)
def test_a_search_over_several_pairs_is_not_complete(
    origin: str,
    destination: str,
    routing: tuple[str, ...],
    rows: int,
    complete: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Red at bbdf8f7 for NYC-LON: zero TAP rows and `complete` true, where
    EWR-LGW alone lists six."""
    _replay(monkeypatch)
    argv = ["search", "--cash-only", "--no-google-url", "--no-matrix-url", origin, destination]
    result = CliRunner().invoke(
        cli.app, [*argv, "--dep", _DEP.isoformat(), *routing, "-n", "300", *_ENVELOPE]
    )
    env = _envelope_of(result)
    assert sum(len(c["rows"]) for c in env["results"]) == rows
    assert (env["complete"], _said(env)) == (complete, [] if complete else ["Google Flights"])


_SURFACES: dict[str, tuple[bool, tuple[str, ...], list[str]]] = {
    "one-way": (False, (), ["Google Flights"]),
    "round-trip": (True, ("-n", "1"), ["Google Flights"]),
    "two-cabins": (
        False,
        ("--cabin", "economy,business"),
        ["Google Flights COACH", "Google Flights BUSINESS"],
    ),
    "split": (
        True,
        ("-n", "1", "--split"),
        ["Google Flights", "Google Flights outbound one-way", "Google Flights return one-way"],
    ),
}


@pytest.mark.parametrize("origin", ["JFK,EWR", "JFK"], ids=["two-pairs", "one-pair"])
@pytest.mark.parametrize("surface", list(_SURFACES))
def test_each_board_a_search_shows_names_its_own_combined_page(
    surface: str, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red at bbdf8f7 for two pairs, which printed no line and stayed complete."""
    ret, extra, boards = _SURFACES[surface]
    combined = origin != "JFK"
    google = _Google([*_PAIRS, *((d, o) for o, d in _PAIRS)])
    env = _envelope_of(_search(monkeypatch, google, origin, "LAX", *extra, *_ENVELOPE, ret=ret))
    assert (env["complete"], _said(env)) == (not combined, boards if combined else [])


@pytest.mark.parametrize("ret", [False, True], ids=["one-way", "round-trip"])
@pytest.mark.parametrize(
    ("origin", "destination", "combined"),
    [
        ("JFK", "BSL,MLH", False),
        ("JFK", "MLH,BSL", False),
        ("BSL,MLH", "JFK", False),
        ("JFK", "BSL,ZRH", True),
        ("JFK", "BSL,MLH,ZRH", True),
        ("JFK", "OKA,NAH", True),
    ],
)
def test_two_codes_google_reads_as_one_airport_are_one_pair(
    origin: str, destination: str, combined: bool, ret: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EuroAirport is BSL and MLH, and the page is asked for BSL either way. OKA
    and NAH share a name in fli's table and are two airports."""
    google = _Google([("JFK", "BSL"), ("BSL", "JFK"), ("JFK", "OKA")])
    argv = ("-n", "1", *_ENVELOPE)
    env = _envelope_of(_search(monkeypatch, google, origin, destination, *argv, ret=ret))
    assert (env["complete"], _said(env)) == (not combined, ["Google Flights"] if combined else [])


def test_a_board_merged_from_combined_pages_is_not_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Red at bbdf8f7. 12 origins are two pages of six pairs each."""
    google = _Google([(o, "LAX") for o in _EAST])
    env = _envelope_of(_search(monkeypatch, google, ",".join(_EAST), "LAX", *_ENVELOPE))
    assert (len(google.calls), env["complete"], _said(env)) == (2, False, ["Google Flights"])


def test_the_line_is_on_stderr_beside_every_other_format(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _search(monkeypatch, _Google(_PAIRS), "JFK,EWR", "LAX", *_ENVELOPE[:3])
    assert result.exit_code == 0, result.output
    assert _flat(result.stderr).count(_LINE) == 1, result.stderr
    assert _LINE not in _flat(result.stdout)


def test_a_combined_board_handed_to_matrix_is_not_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """The line describes Google's board, and Matrix's answer replaced it."""
    from flight_cli import _envelope

    def matrix(**_kw: object) -> None:
        _envelope.record_search(backend="matrix", cabin="COACH", rows=[])

    monkeypatch.setattr(cli, "_run_matrix_path", matrix)
    argv = ("--routing", "O:TP+", "--format", "envelope")
    env = _envelope_of(_search(monkeypatch, _Google(_PAIRS), "JFK,EWR", "LAX", *argv))
    assert (env["backend"], env["complete"], _said(env)) == ("matrix", True, [])


def test_an_open_jaws_tickets_from_a_combined_page_are_not_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Red at bbdf8f7. Matrix answers the trip, and the separate tickets beside
    it come from Google's one-way boards."""
    from test_open_jaw_search import _days, _matrix
    from test_open_jaw_search import _search as open_jaw

    _matrix(monkeypatch)
    monkeypatch.setattr(gfid, "_one_call", _Google([*_PAIRS, ("LGA", "LAX"), ("LAX", "BOS")]))
    out, back = _days()
    slices = (f"NYC-LAX:{out}", f"LAX-BOS:{back}")
    env = _envelope_of(open_jaw("--cash-only", "--split", "--format", "envelope", slices=slices))
    assert (env["backend"], env["complete"]) == ("matrix", False), env["notes"]
    assert _said(env) == ["Google Flights NYC→LAX one-way"]


def test_a_cross_check_calls_no_carrier_absent_from_a_combined_page(
    monkeypatch: pytest.MonkeyPatch, gf_rows: Callable[..., list[Any]]
) -> None:
    """Red at bbdf8f7: the carrier Matrix alone lists may fly on a fare the
    combined page left out."""
    from test_cross_check import _weave

    search = cli._gflight_results
    _weave(monkeypatch, gf_rows)
    monkeypatch.setattr(cli, "_gflight_results", search)
    argv = ("--enrich", "--format", "envelope")
    env = _envelope_of(_search(monkeypatch, _Google(_PAIRS), "JFK,EWR", "LAX", *argv))
    assert (env["complete"], _said(env)) == (False, ["Google Flights"])
    reasons = {r for row in env["cross_check"]["rows"] for r in row["reasons"]}
    assert "carrier_absent_google" not in reasons
