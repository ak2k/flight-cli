# pyright: reportPrivateUsage=false
"""A printed link is one line at any console width.

Rich breaks a word wider than the console with a newline, and a console that is
not a terminal is 80 columns, so a folded link no longer opens when it is copied
or read by a script."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.domain import Leg, SearchOptions, SpecificDateSearch
from flight_cli.links import google_flights_url, matrix_deep_link
from flight_cli.models import SearchResult
from flight_cli.seatmap import seatmap_api_url
from test_open_jaw_search import _google, _matrix, _search

if TYPE_CHECKING:
    import pytest

_DAY = date.today() + timedelta(days=45)
_SEARCH = SpecificDateSearch(legs=(Leg.of(("JFK",), ("LHR",), _DAY),), options=SearchOptions())
_LONG = "https://example.invalid/" + "x" * 200


def _eighty_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "console", Console(width=80, no_color=True, emoji=False))


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines()]


def _seatmap_args() -> list[str]:
    return ["seatmap", "JFK", "LAX", "AA100", "--date", _DAY.isoformat()]


def _api_url() -> str:
    return seatmap_api_url(origin="JFK", dest="LAX", flight_number="100", carrier="AA", date=_DAY)


def test_the_search_links_are_not_folded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _eighty_columns(monkeypatch)
    cli._emit_urls(_SEARCH, matrix_url=True, google_url=True)
    printed = _lines(capsys.readouterr().out)
    links = (matrix_deep_link(_SEARCH), google_flights_url(_SEARCH))
    assert [link for link in links if link not in printed] == []


def test_the_pinned_search_links_are_not_folded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _eighty_columns(monkeypatch)

    def _pinned_matrix(*_a: object) -> str:
        return _LONG + "matrix"

    def _pinned_google(*_a: object) -> str:
        return _LONG + "google"

    monkeypatch.setattr(cli, "_try_pinned_matrix_url", _pinned_matrix)
    monkeypatch.setattr(cli, "_try_pinned_gflight_url", _pinned_google)
    result = SearchResult.model_validate(
        {"solutions": [{"displayTotal": "USD1.00", "itinerary": {"slices": []}}]}
    )
    cli._emit_urls(_SEARCH, matrix_url=True, google_url=True, result=result)
    printed = _lines(capsys.readouterr().out)
    links = (_LONG + "matrix", _LONG + "google")
    assert [link for link in links if link not in printed] == []


def test_an_open_jaws_ticket_links_are_not_folded(monkeypatch: pytest.MonkeyPatch) -> None:
    _eighty_columns(monkeypatch)
    _google(monkeypatch)
    _matrix(monkeypatch)
    built: list[str] = []
    real = cli._one_way_link

    def _recording(leg: Leg, row: Any, opts: SearchOptions) -> tuple[str, bool] | None:
        link = real(leg, row, opts)
        if link is not None:
            built.append(link[0])
        return link

    monkeypatch.setattr(cli, "_one_way_link", _recording)
    result = _search("--cash-only", "--google-url")
    assert result.exit_code == 0, result.output
    assert len(built) == 2
    printed = _lines(result.stdout)
    assert [link for link in built if link not in printed] == []


def test_the_seatmap_link_is_not_folded(monkeypatch: pytest.MonkeyPatch) -> None:
    _eighty_columns(monkeypatch)
    result = CliRunner().invoke(cli.app, [*_seatmap_args(), "--no-fetch"])
    assert result.exit_code == 0, result.output
    assert _lines(result.stdout) == [_api_url()]


def test_the_seatmap_lookups_links_are_not_folded(monkeypatch: pytest.MonkeyPatch) -> None:
    _eighty_columns(monkeypatch)

    def _fails(**_kw: object) -> str:
        raise RuntimeError("offline")

    def _none(**_kw: object) -> None:
        return None

    def _found(**_kw: object) -> str:
        return _LONG

    printed: list[list[str]] = []
    for lookup in (_fails, _none, _found):
        monkeypatch.setattr("flight_cli.seatmap.fetch_seatmap_url", lookup)
        printed.append(_lines(CliRunner().invoke(cli.app, _seatmap_args()).stdout))
    api_line = f"API URL: {_api_url()}"
    assert printed == [[api_line], [api_line], [_LONG]]


def test_the_readme_says_each_link_is_one_line() -> None:
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text()
    assert "Each link is printed on one unbroken line" in " ".join(readme.split())
