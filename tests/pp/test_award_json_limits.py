# pyright: reportPrivateUsage=false
"""The award JSON says which award is basic economy and how many seats are left."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import flight_cli.pp.cli as pp_cli
from flight_cli.models import Itinerary, ItineraryDetails
from flight_cli.pp.match import MatchedFare
from flight_cli.providers.base import AwardFlight, CabinAward
from flight_cli.providers.seats_aero.models import SeatsAvailabilityTrip
from flight_cli.providers.seats_aero.provider import _group_trips_to_awards

_ROOT = Path(__file__).resolve().parents[2]

# (is_basic_economy, remaining_seats); None is a provider saying nothing.
_STATED: list[tuple[bool | None, int | None]] = [(True, None), (False, 1), (None, None)]


def _award() -> AwardFlight:
    return AwardFlight(
        provider="PointsPath",
        program="Aeroplan",
        flight_number="AC1",
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T18:00:00",
        arrival="2026-08-16T06:00:00",
        num_connections=0,
        cabins=[
            CabinAward(
                cabin="Economy",
                miles=5_000,
                tax_usd=5.6,
                tax_currency="USD",
                is_basic_economy=basic,
                remaining_seats=seats,
            )
            for basic, seats in _STATED
        ],
    )


def _limits(award: dict[str, Any]) -> list[tuple[object, object]]:
    return [
        (cab.get("is_basic_economy", "absent"), cab.get("remaining_seats", "absent"))
        for cab in award["cabins"]
    ]


def test_both_award_documents_state_basic_economy_and_the_seats_left() -> None:
    leg = pp_cli._AwardLeg(label="outbound", slice_index=0, asked=(), not_asked=())
    fare = MatchedFare(
        itinerary=Itinerary(
            displayTotal="USD500.00", itinerary=ItineraryDetails(slices=[], carriers=[])
        ),
        awards=[_award()],
    )
    matched: Any = json.loads(pp_cli._serialize_matches_per_leg([[fare]], [leg]))
    awards_only: Any = json.loads(pp_cli._serialize_pp_only_per_leg([[_award()]], [leg]))
    for document in (matched[0]["matches"][0]["awards"], awards_only[0]["awards"]):
        got = _limits(document[0])
        assert got == _STATED
        assert repr(got) == repr(_STATED)  # False is not 0, as == would have it


def test_the_docs_name_both_keys_and_what_null_means() -> None:
    wire = " ".join((_ROOT / "docs/memories/wire_format_quirks.md").read_text().split())
    assert (
        "In either awards shape, each cabin entry also carries `is_basic_economy` and "
        "`remaining_seats` as the provider stated them; null means the provider did not "
        "say, not false and not 0."
    ) in wire
    readme = " ".join((_ROOT / "README.md").read_text().split())
    assert (
        "In `--format json` and `--format envelope`, each cabin of an award carries "
        "`is_basic_economy` and `remaining_seats` as the provider stated them, and null "
        "where it did not say."
    ) in readme


def test_a_seats_aero_count_of_0_is_null_and_both_docs_say_so() -> None:
    capture = _ROOT / "tests/fixtures/seats_aero/cached_search_with_trips.json"
    stated = json.loads(capture.read_text())["data"][0]["AvailabilityTrips"][0]
    trip = SeatsAvailabilityTrip.model_validate(stated | {"RemainingSeats": 0})
    [award] = _group_trips_to_awards([trip], tax_currency="USD")
    assert _limits(pp_cli._serialize_award(award)) == [(None, None)]
    for doc in ("docs/memories/wire_format_quirks.md", "README.md"):
        assert (
            "A seats.aero seat count of 0 is also written as null, because 0 there means "
            "the count is unknown or stale."
        ) in " ".join((_ROOT / doc).read_text().split()), doc
