# pyright: reportPrivateUsage=false
"""The --awards-only table marks a basic-economy award and too few seats for the party."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

import flight_cli.pp.cli as pp_cli
from flight_cli.models import SearchResult
from flight_cli.providers.base import AwardFlight, CabinAward, LegQuery

if TYPE_CHECKING:
    import pytest

_README = Path(__file__).resolve().parents[2] / "README.md"


def _award(flight: str, *, basic: bool = False, seats: int | None = None) -> AwardFlight:
    cabin = CabinAward(
        cabin="Economy",
        miles=25_000,
        tax_usd=6.0,
        tax_currency="USD",
        is_basic_economy=basic,
        remaining_seats=seats,
    )
    return AwardFlight(
        provider="seats.aero",
        program="Aeroplan",
        flight_number=flight,
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T13:53:00",
        arrival="2026-08-16T01:10:00",
        num_connections=0,
        cabins=[cabin],
        funding_banks=["Amex"],
    )


def _awards() -> list[AwardFlight]:
    return [
        _award("UA1", basic=True, seats=1),
        _award("UA2", seats=2),
        _award("UA3", seats=4),
        _award("UA4"),
        _award("UA5", basic=True, seats=9),
    ]


def _capture(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    buf = io.StringIO()
    monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=200))
    return buf


def _marks(text: str) -> dict[str, tuple[list[str], list[str]]]:
    """The marks in each row's cabin and miles cells, by flight number."""
    rows = [
        [cell.strip() for cell in line.split("│")[1:-1]]
        for line in text.splitlines()
        if line.startswith("│")
    ]
    return {r[2]: (re.findall(r"\(.*?\)", r[6]), re.findall(r"\(.*?\)", r[7])) for r in rows}


def test_the_awards_only_table_marks_basic_economy_and_a_seat_shortfall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = _capture(monkeypatch)
    query = LegQuery("JFK", "LHR", "2026-08-15", 0, "JFK→LHR")
    pp_cli._deliver_awards(
        SearchResult.model_validate({}),
        [pp_cli._AwardLeg("JFK→LHR", 0, (query,), ())],
        [_awards()],
        pp_only=True,
        json_out=False,
        cabin_list=("Economy",),
        cash_per_cabin=None,
        num_passengers=4,
        bags_included=None,
    )
    assert _marks(buf.getvalue()) == {
        "UA1": (["(basic)"], ["(1 seat)"]),
        "UA2": ([], ["(2 seats)"]),
        "UA3": ([], []),
        "UA4": ([], []),
        "UA5": (["(basic)"], []),
    }


def test_the_awards_only_table_counts_a_party_of_one_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = _capture(monkeypatch)
    pp_cli._render_pp_only([*_awards(), _award("UA6", seats=0)])
    marks = _marks(buf.getvalue())
    assert marks["UA1"] == (["(basic)"], [])
    assert marks["UA2"] == ([], [])
    assert marks["UA6"] == ([], ["(0 seats)"])


def test_both_award_tables_word_the_seat_shortfall_in_one_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def one_note(seats: int | None, pax: int) -> str:
        return "SHARED"

    buf = _capture(monkeypatch)
    monkeypatch.setattr(pp_cli, "_seat_note", one_note, raising=False)
    pp_cli._render_pp_only([_award("UA1")])
    assert "25.0k SHARED" in buf.getvalue()
    assert pp_cli._fmt_award_cell([_award("UA1")], "Economy").endswith(" [yellow]SHARED[/]")


def test_readme_says_what_the_award_marks_mean() -> None:
    readme = " ".join(_README.read_text().split())
    assert (
        "In both tables `(basic)` marks a basic-economy award, and a count such as "
        "`(1 seat)` or `(2 seats)` marks an award with fewer seats left than the party."
    ) in readme
