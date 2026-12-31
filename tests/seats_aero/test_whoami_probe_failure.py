"""`auth seats-aero whoami` reports a probe that got no usable answer in one line."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from rich.console import Console
from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.pp import cli as pp_cli
from flight_cli.providers.seats_aero import auth

if TYPE_CHECKING:
    import pytest

_UNREADABLE = "Probe failed: the answer was not one this CLI can read"


def test_a_probe_with_no_usable_answer_prints_one_line_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = "[bold]Connection refused\nby the proxy between this host and the partner API"
    cases: list[tuple[httpx.Response | Exception, str]] = [
        (
            httpx.ConnectError(refused),
            "Probe failed: " + refused.replace("\n", " "),
        ),
        (httpx.ReadTimeout(""), "Probe failed: ReadTimeout"),
        (httpx.Response(200, html="<html>Sign in</html>"), f"{_UNREADABLE} (JSONDecodeError)"),
        (httpx.Response(200, json={"data": "none"}), f"{_UNREADABLE} (ValidationError)"),
        (httpx.Response(503, text="busy"), "Probe failed: HTTP 503"),
    ]
    monkeypatch.setenv(auth.API_KEY_ENV, "pro_fake")
    # Narrower than the reasons, so a wrapped line shows.
    monkeypatch.setattr(pp_cli, "err", Console(stderr=True, emoji=False, width=40))

    for answer, line in cases:

        async def _send(
            _transport: httpx.AsyncHTTPTransport,
            _request: httpx.Request,
            answer: httpx.Response | Exception = answer,
        ) -> httpx.Response:
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _send)
        result = CliRunner().invoke(cli.app, ["auth", "seats-aero", "whoami"])

        assert isinstance(result.exception, SystemExit), repr(result.exception)
        assert result.exit_code == 1
        assert result.stderr == line + "\n"
