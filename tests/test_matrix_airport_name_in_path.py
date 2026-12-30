"""An airport name or code goes to Matrix as one URL path segment, whatever
characters it holds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

import anyio
import httpx

from flight_cli import _http
from flight_cli.client import MatrixClient

if TYPE_CHECKING:
    import pytest

_KEY = "AIzaSy" + "k" * 33
_ROOT = Path(__file__).resolve().parent.parent
_NAMES = ["", "v1", "locationTypes", "CITIES_AND_AIRPORTS", "partialNames"]
_CODES = ["", "v1", "locationTypes", "airportOrMultiAirportCity", "locationCodes"]


def _sent_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    names: list[str],
    codes: list[str],
) -> list[list[str]]:
    """The decoded segments of each request path: `airports` for every name,
    then `airport` for every code."""
    monkeypatch.setenv("MATRIX_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FLIGHT_API_KEY", _KEY)
    sent: list[list[str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        raw = request.url.raw_path.split(b"?", 1)[0].decode("ascii")
        sent.append([unquote(segment) for segment in raw.split("/")])
        return httpx.Response(200, json={"locations": [], "code": "JFK"})

    def transport(**_kw: object) -> httpx.MockTransport:
        return httpx.MockTransport(answer)

    monkeypatch.setattr(_http, "AsyncCurlTransport", transport)

    async def ask(name: str | None, code: str | None) -> None:
        async with MatrixClient(cache_read=False, cache_write=False) as c:
            if name is not None:
                _ = await c.airports(name)
            if code is not None:
                _ = await c.airport(code)

    for name in names:
        anyio.run(ask, name, None)
    for code in codes:
        anyio.run(ask, None, code)
    return sent


def test_an_airport_name_stays_one_path_segment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    names = ["Dallas/Fort Worth", "Raleigh?Durham", "Terminal #1", "%41"]

    sent = _sent_paths(monkeypatch, tmp_path, names, ["a/b"])

    assert sent == [[*_NAMES, name, "locations"] for name in names] + [[*_CODES, "A/B"]]


def test_names_that_already_work_reach_matrix_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    names = ["JFK", "São Paulo", "100% Pure"]

    sent = _sent_paths(monkeypatch, tmp_path, names, ["jfk"])

    assert sent == [[*_NAMES, name, "locations"] for name in names] + [[*_CODES, "JFK"]]


def test_the_readme_shows_a_name_with_a_slash() -> None:
    readme = " ".join((_ROOT / "README.md").read_text(encoding="utf-8").split())

    assert (
        '# IATA autocomplete, or part of a name (a "/" in it is part of the name) '
        'flight airport LON flight airport "Dallas/Fort Worth"'
    ) in readme
