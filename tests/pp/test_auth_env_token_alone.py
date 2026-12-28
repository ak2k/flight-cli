# pyright: reportPrivateUsage=false
"""A PointsPath access token with no refresh token beside it."""

from __future__ import annotations

from typing import cast

import anyio
import h11
import httpx
import pytest

from flight_cli.pp import auth as auth_mod
from flight_cli.pp import client as client_mod


def test_an_access_token_from_the_environment_needs_no_refresh_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PP_ACCESS_TOKEN", "access")
    try:
        got = auth_mod.get_valid_tokens().access_token
    except auth_mod.PPAuthError as e:
        got = str(e)
    assert got == "access"

    # PointsPath judges the token: a 401 ends in the refresh's own refusal.
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["authorization"])
        return httpx.Response(401, text="expired")

    async def go() -> None:
        c = client_mod.PPClient(auth_mod.get_valid_tokens())
        c._client = httpx.AsyncClient(
            transport=httpx.MockTransport(answer), base_url=client_mod.API_BASE
        )
        try:
            _ = await c._request("GET", "/api/pricing-info")
        finally:
            await c.aclose()

    with pytest.raises(auth_mod.PPAuthError, match="No refresh_token"):
        anyio.run(go)
    assert sent == ["Bearer access"]


def test_a_stored_token_past_its_expiry_with_no_refresh_token_is_refused() -> None:
    auth_mod.save_tokens(auth_mod.Tokens("access", "", expires_at=1))

    with pytest.raises(auth_mod.PPAuthError, match="No refresh_token"):
        _ = auth_mod.get_valid_tokens()


def _token_or_refusal() -> str:
    try:
        return auth_mod.get_valid_tokens().access_token
    except auth_mod.PPAuthError as e:
        return str(e)


_REFUSAL = (
    "No HTTP header can carry the PointsPath access token: it is blank, ends in whitespace, "
    "or holds a line break, a NUL or a non-ASCII character. Replace PP_ACCESS_TOKEN if it is "
    "set; otherwise run `flight auth pp login`."
)


@pytest.mark.parametrize(
    "token",
    ["access\n", "access\r\n", "access ", "access\t", " access"],
    ids=["lf", "crlf", "space", "tab", "leading-space"],
)
def test_whitespace_around_an_environment_access_token_is_dropped(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("PP_ACCESS_TOKEN", token)
    assert _token_or_refusal() == "access"


@pytest.mark.parametrize(
    "token",
    ["head\ntail", "head\u00e9tail", "\n"],
    ids=["lf-inside", "non-ascii", "blank"],
)
def test_an_environment_access_token_no_header_can_carry_is_refused_unquoted(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("PP_ACCESS_TOKEN", token)
    assert _token_or_refusal() == _REFUSAL


@pytest.mark.parametrize("token", ["headtail\n", "head\ntail"], ids=["lf", "lf-inside"])
def test_a_stored_access_token_no_header_can_carry_is_refused_unquoted(token: str) -> None:
    auth_mod.save_tokens(auth_mod.Tokens(token, "", expires_at=4_000_000_000))
    assert _token_or_refusal() == _REFUSAL


def test_a_stored_null_access_token_is_left_to_pointspath() -> None:
    null = cast("str", None)
    auth_mod.save_tokens(auth_mod.Tokens(null, "", expires_at=4_000_000_000))
    assert auth_mod.get_valid_tokens().access_token == null


@pytest.mark.parametrize("token", [None, 123, False, ["access"]], ids=repr)
def test_a_stored_login_holding_no_token_and_no_expiry_is_refused(token: object) -> None:
    auth_mod.save_tokens(auth_mod.Tokens(cast("str", token), "", expires_at=0))
    assert "No refresh_token" in str(_token_or_refusal())


# Whitespace or a control character a header can carry, so PointsPath answers 401.
@pytest.mark.parametrize("token", [" access", "\taccess", "head tail", "head\x1btail"], ids=repr)
def test_a_stored_token_a_header_can_carry_is_refreshed_after_a_401(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    auth_mod.save_tokens(auth_mod.Tokens(token, "refresh", expires_at=4_000_000_000))

    def refreshed(_stale: auth_mod.Tokens) -> auth_mod.Tokens:
        return auth_mod.Tokens("fresh", "refresh", expires_at=4_000_000_000)

    monkeypatch.setattr(client_mod, "refresh_tokens", refreshed)

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.headers["authorization"] == "Bearer fresh" else 401)

    async def go() -> int | str:
        try:
            c = client_mod.PPClient(auth_mod.get_valid_tokens())
        except auth_mod.PPAuthError as e:
            return str(e)
        c._client = httpx.AsyncClient(
            transport=httpx.MockTransport(answer), base_url=client_mod.API_BASE
        )
        try:
            return (await c._request("GET", "/api/pricing-info")).status_code
        finally:
            await c.aclose()

    assert anyio.run(go) == 200


def test_a_stored_token_is_refused_exactly_when_no_header_can_carry_it() -> None:
    def carried(token: str) -> bool:
        try:
            raw = httpx.Headers({"host": "x", "authorization": f"Bearer {token}"}).raw
            _ = h11.Request(method="GET", target="/", headers=raw)
        except (UnicodeEncodeError, h11.LocalProtocolError):
            return False
        return True

    tokens = ["", *(t for c in map(chr, range(256)) for t in (c, c + "a", "a" + c, f"a{c}a"))]
    wrong: list[str] = []
    for token in tokens:
        auth_mod.save_tokens(auth_mod.Tokens(token, "", expires_at=4_000_000_000))
        if (_token_or_refusal() == token) != carried(token):
            wrong.append(token)
    assert wrong == []
