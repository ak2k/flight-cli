# pyright: reportPrivateUsage=false
"""The --awards-only table marks a basic-economy award and too few seats for the party."""

from __future__ import annotations

import io
import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

import flight_cli.pp.cli as pp_cli
from flight_cli.models import SearchResult
from flight_cli.providers.base import AwardFlight, CabinAward, LegQuery

if TYPE_CHECKING:
    import pytest

_README = Path(__file__).resolve().parents[2] / "README.md"


def _award(
    flight: str,
    *,
    basic: bool = False,
    seats: int | None = None,
    cabin_name: str = "Economy",
    miles: int = 25_000,
) -> AwardFlight:
    cabin = CabinAward(
        cabin=cabin_name,
        miles=miles,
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


def _capture(monkeypatch: pytest.MonkeyPatch, width: int = 200) -> io.StringIO:
    buf = io.StringIO()
    monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=width))
    return buf


def _rows(text: str) -> dict[str, list[str]]:
    """Each award's cells by flight number, the lines a cell wraps onto joined."""
    rows: dict[str, list[str]] = {}
    flight = ""
    for line in text.splitlines():
        if not line.startswith("│"):
            continue
        assert line.endswith("│"), f"the table runs off the console: {line}"
        cells = [cell.strip() for cell in line.split("│")[1:-1]]
        flight = cells[2] or flight
        above = rows.get(flight, [""] * len(cells))
        rows[flight] = [f"{a} {b}".strip() for a, b in zip(above, cells, strict=True)]
    return rows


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


def test_the_awards_only_table_keeps_its_marks_whole_on_a_narrow_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    awards = [*_awards(), _award("UA6", seats=2, cabin_name="Business", miles=125_000)]
    for width in (80, 60, 95, 120):
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only(awards, num_passengers=4)
        assert {flight: row[6:8] for flight, row in _rows(buf.getvalue()).items()} == {
            "UA1": ["Economy (basic)", "25.0k (1 seat)"],
            "UA2": ["Economy", "25.0k (2 seats)"],
            "UA3": ["Economy", "25.0k"],
            "UA4": ["Economy", "25.0k"],
            "UA5": ["Economy (basic)", "25.0k"],
            "UA6": ["Business", "125.0k (2 seats)"],
        }, width


def test_the_awards_only_table_cuts_no_other_column_to_keep_its_marks_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    award = _award("UA1234", basic=True, seats=2, cabin_name="Business", miles=125_000)
    buf = _capture(monkeypatch, 80)
    pp_cli._render_pp_only([award], num_passengers=4)
    assert list(_rows(buf.getvalue()).values()) == [
        [
            "seats.aero",
            "Aeroplan",
            "UA1234",
            "JFK→LHR",
            "nonstop",
            "Aug15 13:53",
            "Business (basic)",
            "125.0k (2 seats)",
            "$6",
            "Amex",
        ]
    ]


def test_the_awards_only_table_keeps_its_padding_where_every_word_fits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = _capture(monkeypatch, 110)
    pp_cli._render_pp_only([_award("UA1234", basic=True, seats=2)], num_passengers=4)
    assert "│ UA1234 │" in buf.getvalue()


def test_the_awards_only_table_prints_the_miles_figure_whole_on_a_narrow_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for width in (80, 60):
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only([_award("UA1", cabin_name="Business", miles=1_250_000)])
        assert _rows(buf.getvalue())["UA1"][7] == "1250.0k", width


def test_the_awards_only_table_cuts_no_word_on_a_console_that_holds_each_columns_longest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wordy = replace(
        _award("UA1234/UA5678", seats=1, cabin_name="Premium Economy"),
        program="Virgin Atlantic Flying Club",
        funding_banks=["Amex", "Capital One", "Chase"],
    )
    # The narrowest console that holds the awards' longest words and the borders.
    for awards, narrowest in ((_awards(), 73), ([*_awards(), wordy], 86)):
        buf = _capture(monkeypatch)
        pp_cli._render_pp_only(awards, num_passengers=4)
        whole = _rows(buf.getvalue())
        for width in range(narrowest, 200):
            buf = _capture(monkeypatch, width)
            pp_cli._render_pp_only(awards, num_passengers=4)
            assert _rows(buf.getvalue()) == whole, width
            assert "…" not in buf.getvalue(), width  # a header word


def test_a_seat_mark_cuts_no_tax_of_another_award_on_a_narrow_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unmarked = _award("AA4671", seats=9, cabin_name="Business")
    unmarked.cabins[0].tax_usd = 738.0
    awards = [unmarked, _award("BA180", seats=2, cabin_name="Premium-Economy")]
    for width in range(50, 110, 5):
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only(awards, num_passengers=4)
        for whole in ("$738", "Aug15", "13:53"):
            assert whole in buf.getvalue(), width


def _columns(text: str) -> list[str]:
    """Each column read down the whole table, without the blanks of wrapped cells."""
    lines = [line for line in text.splitlines() if line[0] in "│┃"]
    assert all(line[-1] in "│┃" for line in lines), f"the table runs off the console: {text}"
    cells = [re.split("[│┃]", line)[1:-1] for line in lines]
    return ["".join("".join(column).split()) for column in zip(*cells, strict=True)]


def test_the_awards_only_table_loses_no_character_on_a_narrow_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two awards on one flight, which a check by flight number would merge.
    awards = [*_awards(), _award("UA1", seats=2, cabin_name="Premium-Economy", miles=125_000)]
    buf = _capture(monkeypatch)
    pp_cli._render_pp_only(awards, num_passengers=4)
    whole = _columns(buf.getvalue())
    for width in range(21, 110, 4):  # from one character and a border for each column
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only(awards, num_passengers=4)
        assert _columns(buf.getvalue()) == whole, width


def test_the_awards_only_table_does_not_fail_on_a_console_too_narrow_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for width in range(21):
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only(_awards(), num_passengers=4)
        assert all(len(line) <= width for line in buf.getvalue().splitlines()), width


def test_the_awards_only_table_keeps_each_seat_mark_on_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    awards = [*_awards(), _award("UA6", seats=2, cabin_name="Business", miles=125_000)]
    for width in range(50, 110, 5):
        buf = _capture(monkeypatch, width)
        pp_cli._render_pp_only(awards, num_passengers=4)
        assert re.findall(r"\(\d seats?\)", buf.getvalue()) == [
            "(1 seat)",
            "(2 seats)",
            "(2 seats)",
        ], width


def test_the_awards_only_table_folds_no_header_word_that_fits_beside_a_seat_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    award = replace(_award("VS4", seats=2), program="Virgin Atlantic", funding_banks=[])
    award.cabins[0].tax_usd, award.cabins[0].tax_currency = 250.0, "GBP"
    buf = _capture(monkeypatch, 81)  # the longest words, headers included, and the borders
    pp_cli._render_pp_only([award], num_passengers=4)
    for whole in ("(2 seats)", "flight", "departs", "funded"):
        assert whole in buf.getvalue(), whole
