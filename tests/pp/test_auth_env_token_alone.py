# pyright: reportPrivateUsage=false
"""A PointsPath access token with no refresh token beside it."""

from __future__ import annotations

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
