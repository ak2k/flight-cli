# pyright: reportPrivateUsage=false
"""The funded-by cell names the banks of the award the row shows, and no other."""

from __future__ import annotations

from flight_cli.pp.cli import _fmt_award_cell, _fmt_funding
from flight_cli.providers.base import AwardFlight, CabinAward


def _award(program: str, miles: int, bank: str, *, basic: bool) -> AwardFlight:
    return AwardFlight(
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T18:00:00",
        arrival="2026-08-16T06:00:00",
        flight_number="AA100",
        num_connections=0,
        provider="PointsPath",
        program=program,
        miles_to_cash_ratio=0.0125,
        funding_banks=[bank],
        cabins=[
            CabinAward(
                cabin="Economy",
                miles=miles,
                tax_usd=6.0,
                tax_currency="USD",
                is_basic_economy=basic,
            ),
        ],
    )


def test_funding_leaves_out_the_banks_of_a_basic_award_the_row_does_not_show() -> None:
    """A cheaper basic-economy award is hidden behind an unrestricted one, so
    its bank cannot buy what the row shows."""
    awards = [
        _award("American", 5000, "Bilt", basic=True),
        _award("Aeroplan", 9500, "Amex", basic=False),
    ]
    assert "Aeroplan" in _fmt_award_cell(awards, "Economy")
    assert _fmt_funding(awards, ("Economy",)) == "Amex"


def test_funding_names_the_banks_of_a_basic_award_the_row_shows() -> None:
    """With no unrestricted award the row shows the basic one, and its bank."""
    awards = [_award("American", 5000, "Bilt", basic=True)]
    assert "(basic)" in _fmt_award_cell(awards, "Economy")
    assert _fmt_funding(awards, ("Economy",)) == "Bilt"
