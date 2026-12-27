# pyright: reportPrivateUsage=false
"""The matched award table keeps each connection that shares a first flight."""

from __future__ import annotations

import io
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

from flight_cli.models import Itinerary, ItineraryDetails, Slice, SliceEndpoint
from flight_cli.pp import cli as pp_cli
from flight_cli.pp.match import MatchedFare
from flight_cli.providers.base import AwardFlight, CabinAward

if TYPE_CHECKING:
    import pytest


def _fare(flights: list[str], price: str, awards: list[AwardFlight]) -> MatchedFare:
    cash = Itinerary(
        displayTotal=price,
        itinerary=ItineraryDetails(
            slices=[
                Slice(
                    flights=flights,
                    departure="2026-11-04T18:00:00",
                    origin=SliceEndpoint(code="JFK"),
                    destination=SliceEndpoint(code="LHR"),
                )
            ]
        ),
    )
    return MatchedFare(itinerary=cash, awards=awards)


def _award_30k() -> AwardFlight:
    return AwardFlight(
        origin="JFK",
        destination="LHR",
        departure="2026-11-04T18:00:00",
        arrival="",
        flight_number="AA1444",
        provider="seats.aero",
        program="American",
        cabins=[CabinAward(cabin="Economy", miles=30000, tax_usd=5.6, tax_currency="USD")],
    )


def test_connections_sharing_a_first_flight_each_keep_their_row_and_award(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = io.StringIO()
    monkeypatch.setattr(
        pp_cli, "console", Console(file=buf, width=200, force_terminal=False, no_color=True)
    )

    # The last fare is the first one's flights again, spelled loosely and dearer:
    # it folds into the first row, so every flight of the chain is normalized.
    pp_cli._render_matches(
        [
            _fare(["AA1444", "BA216"], "USD500.00", []),
            _fare(["AA1444", "AA100"], "USD600.00", [_award_30k()]),
            _fare(["aa1444", "ba 216"], "USD700.00", []),
        ],
        ("Economy",),
    )

    lines = [
        [c.strip() for c in ln.strip().strip("│").split("│")]
        for ln in buf.getvalue().splitlines()
        if ln.startswith("│")
    ]
    rows = [[c[0], c[2], c[3]] for c in lines]
    assert rows == [
        ["AA1444/BA216", "USD500.00", "—"],
        ["AA1444/AA100", "USD600.00", "30.0k American + $6"],
    ], buf.getvalue()


def test_the_airport_set_note_says_a_row_is_one_flight_chain() -> None:
    note = Path(__file__).parents[2] / "docs" / "memories" / "award_airport_sets.md"
    assert (
        "The matched table keeps one row per flight chain, date and pair of "
        "airports (`_dedupe_per_leg`)"
    ) in " ".join(note.read_text(encoding="utf-8").split())
