"""`flight seatmap` takes a flight number as it is printed, spaces and all."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import httpx
from rich.console import Console
from typer.testing import CliRunner

from flight_cli import cli

if TYPE_CHECKING:
    import pytest

_RECIPE = Path(__file__).resolve().parents[1] / "docs" / "memories" / "legroom_recipe.md"

# (argument, further options) and the (carrier, flightno) that AA100 asks for.
_CASES: list[tuple[str, tuple[str, ...], tuple[str, str]]] = [
    ("AA 100", (), ("AA", "100")),
    (" aa100 ", (), ("AA", "100")),
    ("B6\t123", (), ("B6", "123")),
    ("A A 100", ("--carrier", "AA"), ("AA", "100")),
    ("DL 1", ("--carrier", "KL"), ("KL", "DL1")),
]


class _Answer:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, str]:
        return {"seatmap_url": "airlines/example"}


def _asked(url: str) -> tuple[str, str]:
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    return query["carrier"][0], query["flightno"][0]


def test_a_space_in_the_flight_number_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    def _get(url: str, **_kw: object) -> _Answer:
        sent.append(url)
        return _Answer()

    monkeypatch.setattr(httpx, "get", _get)
    monkeypatch.setattr(cli, "console", Console(width=400, no_color=True, highlight=False))
    printed: dict[str, object] = {}
    looked_up: dict[str, object] = {}
    for flight, options, _ in _CASES:
        argv = ["seatmap", "JFK", "LAX", flight, "--date", "2026-10-14", *options]
        shown = CliRunner().invoke(cli.app, [*argv, "--no-fetch"])
        printed[flight] = _asked(shown.stdout.strip()) if shown.exit_code == 0 else shown.exit_code
        sent.clear()
        CliRunner().invoke(cli.app, argv)
        looked_up[flight] = [_asked(url) for url in sent]

    assert printed == {flight: want for flight, _, want in _CASES}
    assert looked_up == {flight: [want] for flight, _, want in _CASES}


def test_the_recipe_says_spaces_are_dropped() -> None:
    assert (
        "Spaces in the flight number argument are dropped first, so `AA 100` is read as `AA100`."
    ) in " ".join(_RECIPE.read_text().split())
