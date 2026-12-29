"""A GET helper on `MatrixClient` (`airports`, `airport`, `currencies`) that
Matrix answers with HTTP 200 and an error object raises `MatrixApiError`, as a
POST answered that way does. Read as data, the error object holds no
locations, so `flight airport` printed "No matches." and exited 0."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest
import stamina
from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.client import MatrixApiError, MatrixClient, MatrixShapeError
from flight_cli.domain import Leg, SpecificDateSearch

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_KEY = "AIzaSyTestKeyNotReal0123456789"
_ENVELOPE: dict[str, Any] = {
    "error": {"code": 500, "message": "Internal error encountered.", "status": "INTERNAL"}
}


def _client(tmp_path: Path) -> MatrixClient:
    """A client whose transport answers every request with 200 and `_ENVELOPE`."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ENVELOPE)

    c = MatrixClient(api_key=_KEY, cache_dir=str(tmp_path), rebootstrap=False)
    c._http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # pyright: ignore[reportPrivateUsage]
    return c


def _outcome(tmp_path: Path, call: Callable[[MatrixClient], Awaitable[object]]) -> str:
    """What the helper did: the Matrix error it raised, or what it returned."""

    async def go() -> object:
        async with _client(tmp_path) as c:
            return await call(c)

    try:
        with stamina.set_testing(True, attempts=1):
            answer = anyio.run(go)
    except MatrixApiError as e:
        return f"{type(e).__name__} ({e.kind}): {e}"
    except MatrixShapeError as e:
        return f"{type(e).__name__}: {e}"
    return f"answered {answer!r}"


@pytest.mark.parametrize("helper", ["airports", "airport", "currencies"])
def test_a_get_helper_answered_with_an_error_object_raises_a_matrix_api_error(
    tmp_path: Path, helper: str
) -> None:
    calls: dict[str, Callable[[MatrixClient], Awaitable[object]]] = {
        "airports": lambda c: c.airports("JFK"),
        "airport": lambda c: c.airport("JFK"),
        "currencies": lambda c: c.currencies(),
    }

    assert _outcome(tmp_path, calls[helper]) == (
        "MatrixApiError (INTERNAL): Internal error encountered."
    )


def test_the_airport_command_fails_on_an_error_object_instead_of_printing_no_matches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def build(**_kw: object) -> MatrixClient:
        return _client(tmp_path)

    monkeypatch.setattr(cli, "MatrixClient", build)

    with stamina.set_testing(True, attempts=1):
        result = CliRunner().invoke(cli.app, ["airport", "JFK"], env={"COLUMNS": "200"})

    shown = " ".join(result.output.split())
    assert (result.exit_code, "No matches." in shown) == (1, False), shown
    assert "Internal error encountered." in shown, shown


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        ("backend [/x] busy", "MatrixApiError (unknown): backend [/x] busy"),
        ({"details": []}, "MatrixApiError (unknown): unknown error"),
        ({}, "MatrixApiError (unknown): unknown error"),
    ],
    ids=["string", "object-without-message-or-code", "empty-object"],
)
def test_an_error_that_is_not_a_well_formed_object_raises_a_matrix_api_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, method: str, error: object, outcome: str
) -> None:
    search = SpecificDateSearch(legs=(Leg.of("JFK", "LHR", date(2027, 3, 1)),))
    calls: dict[str, Callable[[MatrixClient], Awaitable[object]]] = {
        "get": lambda c: c.airports("JFK"),
        "post": lambda c: c.execute(search),
    }
    monkeypatch.setitem(_ENVELOPE, "error", error)
    assert _outcome(tmp_path, calls[method]) == outcome
    # A null error is no error: the answer is read as it was.
    monkeypatch.setitem(_ENVELOPE, "error", None)
    assert _outcome(tmp_path, calls[method]).startswith("answered ")


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (["busy"], "MatrixApiError (unknown): unknown error"),
        (503, "MatrixApiError (unknown): unknown error"),
        (False, "MatrixApiError (unknown): unknown error"),
        ("", "MatrixApiError (unknown): unknown error"),
        ({"type": "input"}, "MatrixApiError (input): unknown error"),
    ],
    ids=["list", "number", "boolean", "empty-string", "object-with-a-type-alone"],
)
def test_any_other_non_null_error_raises_a_matrix_api_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: object, outcome: str
) -> None:
    monkeypatch.setitem(_ENVELOPE, "error", error)
    assert _outcome(tmp_path, lambda c: c.airports("JFK")) == outcome


def test_the_client_docstrings_say_what_an_error_answer_raises() -> None:
    lookup = " ".join((MatrixClient.airport.__doc__ or "").split())
    assert "an answer with a non-null `error` is a `MatrixApiError`" in lookup, lookup
    get = " ".join((MatrixClient._get_once.__doc__ or "").split())  # pyright: ignore[reportPrivateUsage]  # the docstring is what is pinned
    assert "any non-null `error` is a `MatrixApiError`" in get, get


@pytest.mark.parametrize(
    ("note", "sentence"),
    [
        (
            "validation_through_errors.md",
            "It raises for every `error` that is not null, whatever its shape.",
        ),
        (
            "wire_format_quirks.md",
            "It raises for every `error` that is not null, a string or an empty object included.",
        ),
    ],
    ids=["validation-through-errors", "wire-format-quirks"],
)
def test_the_notes_say_every_non_null_error_raises(note: str, sentence: str) -> None:
    text = (Path(__file__).parents[1] / "docs" / "memories" / note).read_text()
    assert sentence in " ".join(text.split())


def test_the_cache_test_says_which_error_the_client_lets_through() -> None:
    text = (Path(__file__).parent / "test_http_cache.py").read_text()
    assert "own raiser fires on any `error` but a null" in " ".join(text.split())
