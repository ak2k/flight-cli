"""An empty Matrix calendar points a one-date search at `flight search`.

`flight fare` is a deprecated alias that prints its own deprecation warning,
so the advice beside "Calendar empty." names the command a user should run. It
also names `flight calendar --fast`, Google's date grid, as the fallback."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from conftest import LITERAL_DATES_NOW
from flight_cli import cli
from flight_cli.models import CalendarResult

if TYPE_CHECKING:
    from flight_cli.domain import CalendarSearch

pytestmark = pytest.mark.time_machine(LITERAL_DATES_NOW)

_ROUTE = ["calendar", "JFK", "LAX", "--start", "2026-10-20", "--end", "2026-11-16", "-d", "7"]


def _serve_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Matrix:
        def __init__(self, **_kw: object) -> None: ...

        async def __aenter__(self) -> _Matrix:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def execute(self, search: CalendarSearch, *, cache: bool = True) -> CalendarResult:
            del search, cache
            return CalendarResult.from_api({"solutionCount": 0, "calendar": {"months": []}})

    monkeypatch.setattr(cli, "MatrixClient", _Matrix)


def test_an_empty_calendar_names_flight_search_for_a_single_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve_empty(monkeypatch)
    result = CliRunner().invoke(
        cli.app, [*_ROUTE, "--gf-transport", "http", "--no-cache"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.output
    advice = " ".join(result.stdout.split())
    assert "Calendar empty." in advice
    assert "flight fare" not in advice
    assert "flight search" in advice


def test_an_empty_calendar_offers_the_fast_google_grid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve_empty(monkeypatch)
    result = CliRunner().invoke(
        cli.app, [*_ROUTE, "--gf-transport", "http", "--no-cache"], env={"COLUMNS": "200"}
    )
    assert result.exit_code == 0, result.output
    advice = " ".join(result.stdout.split())
    assert "Calendar empty." in advice
    assert "flight calendar --fast" in advice


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(("--currency", "EUR"), id="currency"),
        pytest.param(("--routing", "[F* X F*]"), id="matrix-only-routing"),
        # A one-way, so `--gf-transport http` renders through the grid weave.
        pytest.param(("--one-way", "--no-airport-changes"), id="weave"),
    ],
)
def test_an_empty_calendar_offers_no_fast_grid_that_would_refuse_the_search(
    monkeypatch: pytest.MonkeyPatch, refused: tuple[str, ...]
) -> None:
    _serve_empty(monkeypatch)
    route = [*_ROUTE, *refused, "--no-cache"]
    fast = CliRunner().invoke(cli.app, [*route, "--fast"], env={"COLUMNS": "200"})
    assert fast.exit_code == 1, fast.output
    assert "Run without --fast for Matrix." in " ".join(fast.stderr.split())
    result = CliRunner().invoke(cli.app, [*route, "--gf-transport", "http"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    advice = " ".join(result.stdout.split())
    assert "Calendar empty." in advice
    assert "flight search" in advice
    assert "--fast" not in advice
    # Only the price graph, `--fast` by default, takes this filter: still offered over http.
    bounded = [*_ROUTE, "--ext", "MAXDUR 8:00", "--gf-transport", "http", "--no-cache"]
    offered = CliRunner().invoke(cli.app, bounded, env={"COLUMNS": "200"})
    assert "flight calendar --fast" in " ".join(offered.stdout.split()), offered.output
    memo = Path(__file__).parents[1] / "docs" / "memories" / "wire_format_quirks.md"
    said = "Where `flight calendar --fast` refuses the search, the message leaves the `--fast` "
    assert said + "clause out." in " ".join(memo.read_text().split())


def test_the_brownout_memo_quotes_the_fast_grid_advice() -> None:
    memo = Path(__file__).parents[1] / "docs" / "memories" / "wire_format_quirks.md"
    text = " ".join(memo.read_text().split())
    assert (
        "retry, use flight calendar --fast for Google's date grid, or flight search "
        "for a single date" in text
    )
