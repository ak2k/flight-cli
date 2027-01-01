"""`flight seatmap` reads the carrier off the flight number, digit codes included."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import click
import pytest
from rich.console import Console
from typer.main import get_command
from typer.testing import CliRunner

from flight_cli import cli

_TAIL = ["--date", "2026-10-14", "--no-fetch"]
_RECIPE = Path(__file__).resolve().parents[1] / "docs" / "memories" / "legroom_recipe.md"


def _asked(monkeypatch: pytest.MonkeyPatch, flight: str) -> tuple[str, str]:
    """The carrier and the flight number of the URL `seatmap` prints."""
    monkeypatch.setattr(cli, "console", Console(width=400, no_color=True, highlight=False))
    result = CliRunner().invoke(cli.app, ["seatmap", "JFK", "LAX", flight, *_TAIL])
    assert result.exit_code == 0, result.output
    query = parse_qs(urlsplit(result.stdout.strip()).query)
    return query["carrier"][0], query["flightno"][0]


@pytest.mark.parametrize(
    ("flight", "carrier", "number"),
    [
        ("B6123", "B6", "123"),
        ("F91234", "F9", "1234"),
        ("g43", "G4", "3"),
        ("3U8888", "3U", "8888"),
        ("9W12", "9W", "12"),
    ],
)
def test_a_carrier_code_with_a_digit_is_read_whole(
    monkeypatch: pytest.MonkeyPatch, flight: str, carrier: str, number: str
) -> None:
    assert _asked(monkeypatch, flight) == (carrier, number)


def test_a_carrier_code_of_letters_is_still_read(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, "aa100") == ("AA", "100")


def test_a_bare_flight_number_still_asks_for_the_carrier() -> None:
    result = CliRunner().invoke(cli.app, ["seatmap", "JFK", "LAX", "100", *_TAIL])
    assert (result.exit_code, result.stdout) == (2, "")
    assert "pass --carrier" in " ".join(result.stderr.split())


def test_the_carrier_help_names_the_code_at_the_front() -> None:
    group = get_command(cli.app)
    assert isinstance(group, click.Group)
    params = group.commands["seatmap"].params
    helps = [getattr(p, "help", None) for p in params if p.name == "carrier"]
    assert helps == ["Carrier IATA. Inferred from the code at the front of the flight number."]


def test_the_recipe_says_where_the_carrier_is_read_from() -> None:
    assert (
        "Without `--carrier`, the carrier is the code at the front of the flight number "
        "(`AA100`, `B6123`, `3U8888`), and a bare number is refused."
    ) in " ".join(_RECIPE.read_text().split())


def test_the_code_is_anchored_at_the_front_and_may_be_three_letters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _asked(monkeypatch, "aal100") == ("AAL", "AAL100")
    result = CliRunner().invoke(cli.app, ["seatmap", "JFK", "LAX", "100AA", *_TAIL])
    assert (result.exit_code, result.stdout) == (2, "")
