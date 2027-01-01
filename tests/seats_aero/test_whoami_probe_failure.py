"""`auth seats-aero whoami` reports a probe that got no usable answer in one line."""

from __future__ import annotations

import os
import warnings
from functools import partial
from typing import TYPE_CHECKING

import httpcore
import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.pp import cli as pp_cli
from flight_cli.providers.seats_aero import auth

if TYPE_CHECKING:
    from collections.abc import Iterator

    from click.testing import Result

_UNREADABLE = "Probe failed: the answer was not one this CLI can read"


@pytest.fixture(autouse=True)
def no_inherited_client_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller's proxy or TLS settings can fail the client before a canned answer."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy") or name.startswith("SSL"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("no_proxy", "*")  # else macOS and Windows system proxies apply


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


def _whoami_answered_with(
    monkeypatch: pytest.MonkeyPatch, answer: bytes, key: str = "pro_fake"
) -> Result:
    """Run the command against raw bytes that httpx itself parses."""
    monkeypatch.setenv(auth.API_KEY_ENV, key)
    pool = partial(
        httpcore.AsyncConnectionPool, network_backend=httpcore.AsyncMockBackend([answer])
    )
    monkeypatch.setattr(httpcore, "AsyncConnectionPool", pool)
    return CliRunner().invoke(cli.app, ["auth", "seats-aero", "whoami"])


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (b"200 OK\r\nTransfer-Encoding: chunked\r\n\r\nSECRET\r\n", "illegal chunk header"),
        (b"503 Busy\r\nTransfer-Encoding: chunked\r\n\r\nSECRET\r\n", "illegal chunk header"),
        (b"200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nSECRET", "malformed chunk footer"),
        (b"200 OK\r\nSECRET\r\n\r\n", "illegal header line"),
        (b"SECRET\r\n\r\n", "illegal status line"),
    ],
)
def test_a_badly_framed_answer_is_not_quoted(
    monkeypatch: pytest.MonkeyPatch, answer: bytes, reason: str
) -> None:
    result = _whoami_answered_with(monkeypatch, b"HTTP/1.1 " + answer)

    assert result.exit_code == 1
    assert result.stderr == f"Probe failed: {reason}\n"


def test_an_answer_nested_past_the_json_decoders_limit_is_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _whoami_answered_with(monkeypatch, b"HTTP/1.1 200 OK\r\n\r\n" + b"[" * 200_000)

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert result.stderr == f"{_UNREADABLE} (RecursionError)\n"


def test_a_redirect_to_a_malformed_address_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _whoami_answered_with(
        monkeypatch, b"HTTP/1.1 302 Found\r\nLocation: https:login\r\n\r\n"
    )

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert result.stderr == f"{_UNREADABLE} (InvalidURL)\n"


@pytest.mark.parametrize(
    ("charset", "error"), [("base64", "AssertionError"), ("rot13", "TypeError")]
)
def test_an_answer_whose_charset_is_no_text_encoding_is_one_line(
    monkeypatch: pytest.MonkeyPatch, charset: str, error: str
) -> None:
    head = f"HTTP/1.1 503 Busy\r\nContent-Type: text/plain; charset={charset}\r\n\r\n"
    result = _whoami_answered_with(monkeypatch, head.encode() + b"SECRET")

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert result.stderr == f"{_UNREADABLE} ({error})\n"


def test_a_cookie_the_cookie_jar_cannot_parse_prints_no_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = b"HTTP/1.1 503 Busy\r\nSet-Cookie: session=SECRET; Max-Age\r\n\r\n"
    # The suite turns a warning into an error; a user's run prints it on stderr.
    with warnings.catch_warnings(record=True) as printed:
        warnings.simplefilter("always", UserWarning)
        result = _whoami_answered_with(monkeypatch, answer)

    assert [str(warning.message) for warning in printed] == []
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert result.stderr == "Probe failed: HTTP 503\n"


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("https_proxy", "socks://127.0.0.1:1080", "ValueError"),
        ("https_proxy", "http://me:SEC/RET@127.0.0.1:1080", "InvalidURL"),
        ("SSL_CERT_FILE", "/nonexistent.pem", "FileNotFoundError"),
    ],
)
def test_a_setting_the_http_client_refuses_is_one_line_without_its_value(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, error: str
) -> None:
    monkeypatch.setenv(auth.API_KEY_ENV, "pro_fake")
    monkeypatch.setenv("no_proxy", "")  # "*" would leave the proxy unread
    monkeypatch.setenv(name, value)
    # No request is due, so one that is sent fails here and not on the network.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", None)
    result = CliRunner().invoke(cli.app, ["auth", "seats-aero", "whoami"])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert result.stderr == (
        f"Probe failed: the HTTP client cannot use the key, proxy or TLS settings ({error})\n"
    )


def test_a_key_the_http_client_cannot_send_is_not_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _whoami_answered_with(monkeypatch, b"HTTP/1.1 200 OK\r\n\r\n", key="pro_SEC\nRET")

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1
    assert "SEC" not in result.stderr
    assert "RET" not in result.stderr
    assert result.stderr == (
        "No HTTP header can carry the Seats.aero API key: "
        "it holds a line break, a NUL or a non-ASCII character. "
        "Replace SEATS_AERO_API_KEY if it is set; "
        "otherwise run `flight auth seats-aero key <KEY>`.\n"
    )


@pytest.fixture(scope="class")  # set before any function-scoped fixture runs
def inherited_client_settings() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as caller:
        caller.setenv("all_proxy", "socks5://127.0.0.1:9")
        caller.setenv("SSL_CERT_FILE", "/nonexistent.pem")
        yield


@pytest.mark.usefixtures("inherited_client_settings")
def test_an_inherited_proxy_or_tls_setting_does_not_reach_these_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_a_probe_with_no_usable_answer_prints_one_line_and_exits_1(monkeypatch)
