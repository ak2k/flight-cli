# pyright: reportPrivateUsage=false
"""The --awards-only table names the currency of a tax that is not charged in USD."""

from __future__ import annotations

import io
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

import flight_cli.pp.cli as pp_cli
from flight_cli.providers.base import AwardFlight, CabinAward

if TYPE_CHECKING:
    import pytest

_README = Path(__file__).resolve().parents[2] / "README.md"


def _award(flight: str, tax: float, currency: str) -> AwardFlight:
    return AwardFlight(
        provider="PointsPath",
        program="Aeroplan",
        flight_number=flight,
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T13:53:00",
        arrival="2026-08-16T01:10:00",
        num_connections=0,
        cabins=[CabinAward(cabin="Economy", miles=25_000, tax_usd=tax, tax_currency=currency)],
        funding_banks=["Amex"],
    )


def _tax_cells(awards: list[AwardFlight], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The awards-only table's tax cell of each row, by flight number."""
    buf = io.StringIO()
    monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=200))
    pp_cli._render_pp_only(awards)
    rows = [
        [cell.strip() for cell in line.split("│")[1:-1]]
        for line in buf.getvalue().splitlines()
        if line.startswith("│")
    ]
    return {row[2]: row[8] for row in rows}


def test_the_awards_only_table_names_the_currency_of_a_tax_not_in_usd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    awards = [_award("AA100", 180.0, "CAD"), _award("BA178", 6.0, "USD"), _award("VS4", 7.0, "")]
    assert _tax_cells(awards, monkeypatch) == {"AA100": "180 CAD", "BA178": "$6", "VS4": "$7"}


def test_both_award_tables_format_a_tax_alike_and_escape_its_currency_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hostile = _award("AA100", 180.0, "[bold]X")
    # Literal text: not styled as markup, and not escaped a second time.
    assert _tax_cells([hostile], monkeypatch) == {"AA100": "180 [bold]X"}

    def one_formatter(tax: float, currency: str) -> str:
        return "SHARED"

    monkeypatch.setattr(pp_cli, "_fmt_tax", one_formatter)
    assert _tax_cells([hostile], monkeypatch) == {"AA100": "SHARED"}
    assert "+ SHARED" in pp_cli._fmt_award_cell([hostile], "Economy")


def test_readme_says_a_tax_not_in_usd_carries_its_currency_code() -> None:
    readme = " ".join(_README.read_text().split())
    assert (
        "A tax that is not charged in US dollars is printed with its currency code "
        "(`180 CAD`), in this table and in the `--awards-only` one."
    ) in readme
