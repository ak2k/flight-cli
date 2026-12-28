# pyright: reportPrivateUsage=false
"""A PointsPath access token with no refresh token beside it."""

from __future__ import annotations

from typing import cast

import anyio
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
    "The PointsPath access token is blank or holds a space, a control character or a "
    "non-ASCII character. Replace PP_ACCESS_TOKEN if it is set; otherwise run "
    "`flight auth pp login`."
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
    ["head\ntail", "head tail", "head\x1btail", "head\u00e9tail", "\n"],
    ids=["lf-inside", "space-inside", "escape", "non-ascii", "blank"],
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
