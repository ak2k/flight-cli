"""Each seats.aero award states the tax currency its own program's item states."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

import anyio

from flight_cli.providers.base import LegQuery
from flight_cli.providers.seats_aero.models import CachedSearchResponse
from flight_cli.providers.seats_aero.provider import SeatsAeroProvider

if TYPE_CHECKING:
    from flight_cli.providers.seats_aero.client import SeatsAeroClient


def _item(source: str, currency: str, taxes_cents: int) -> dict[str, object]:
    return {
        "Date": "2026-11-04",
        "Route": {"OriginAirport": "JFK", "DestinationAirport": "LHR", "Source": source},
        "Source": source,
        "TaxesCurrency": currency,
        "AvailabilityTrips": [
            {
                "OriginAirport": "JFK",
                "DestinationAirport": "LHR",
                "DepartsAt": "2026-11-04T18:00:00Z",
                "ArrivesAt": "2026-11-05T06:00:00Z",
                "Cabin": "economy",
                "FlightNumbers": "BA112",
                "Carriers": "BA",
                "MileageCost": 30000,
                "TotalTaxes": taxes_cents,
                "RemainingSeats": 2,
                "Stops": 0,
                "Source": source,
            }
        ],
    }


class _StubClient:
    """Answers the one search with a fixed page; sends nothing."""

    async def search(self, **_kwargs: object) -> CachedSearchResponse:
        return CachedSearchResponse.model_validate(
            {
                "data": [
                    _item("aeroplan", "CAD", 7500),
                    _item("american", "USD", 560),
                    _item("virginatlantic", "GBP", 18000),
                    # A blank currency is USD, not the previous item's.
                    _item("flyingblue", "", 4200),
                ]
            }
        )


def test_each_programs_tax_keeps_the_currency_its_own_item_states() -> None:
    provider = SeatsAeroProvider(cast("SeatsAeroClient", _StubClient()))
    leg = LegQuery(
        origin="JFK",
        destination="LHR",
        date="2026-11-04",
        slice_index=0,
        label="outbound JFK→LHR 2026-11-04",
    )

    async def _search() -> dict[str, list[tuple[float, str]]]:
        awards = await provider.search_leg(leg, cabins=("Economy",))
        return {a.program: [(c.tax_usd, c.tax_currency) for c in a.cabins] for a in awards}

    assert anyio.run(_search) == {
        "Air Canada Aeroplan": [(75.0, "CAD")],
        "American Airlines": [(5.6, "USD")],
        "Virgin Atlantic Flying Club": [(180.0, "GBP")],
        "Flying Blue": [(42.0, "USD")],
    }


def test_the_readme_says_each_seats_aero_award_takes_its_own_programs_currency() -> None:
    readme = Path(__file__).parents[2] / "README.md"
    words = " ".join(readme.read_text(encoding="utf-8").split())
    assert "Each seats.aero award takes that currency from its own program." in words
