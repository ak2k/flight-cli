# pyright: reportPrivateUsage=false
"""A PointsPath answer is used when its cache file cannot be written.

A full disk, a read-only home or a path of the wrong kind must cost the next
run a request, not this run its awards."""

from __future__ import annotations

import json
import pathlib
from typing import Literal, assert_never

import anyio
import httpx
import pytest
from structlog.testing import capture_logs

from flight_cli.pp import client as client_mod
from flight_cli.pp.auth import Tokens
from flight_cli.pp.client import API_BASE, PPClient

_BODY = json.dumps(
    {
        "featureFlags": {"enableDelta": 1},
        "pricingInfos": [{"airline": "Delta", "milesToCashRatio": 0.012}],
    }
)


@pytest.mark.parametrize("blocked", ["directory", "file"])
@pytest.mark.parametrize("endpoint", ["pricing", "ext"])
def test_an_answer_is_returned_when_its_cache_cannot_be_written(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: Literal["pricing", "ext"],
    blocked: Literal["directory", "file"],
) -> None:
    path = tmp_path / "cache" / "answer.json"
    match blocked:
        case "directory":  # a file stands where the directory belongs: mkdir fails
            path.parent.write_text("")
        case "file":  # a directory stands where the file belongs: the write fails
            path.mkdir(parents=True)
        case _:
            assert_never(blocked)
    monkeypatch.setattr(client_mod, "PRICING_CACHE", path)
    monkeypatch.setattr(client_mod, "EXT_CONFIG_CACHE", path)

    async def go() -> list[str] | str:
        pp = PPClient(
            Tokens(
                access_token="TOKEN",  # noqa: S106 — dummy test value, not a real credential
                refresh_token="REFRESH",  # noqa: S106 — dummy test value, not a real credential
                expires_at=9999999999,
            )
        )
        pp._client = httpx.AsyncClient(
            base_url=API_BASE,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text=_BODY)),
        )
        try:
            match endpoint:
                case "pricing":
                    return [p.airline for p in (await pp.pricing_info()).pricingInfos]
                case "ext":
                    return list((await pp.extension_config())["featureFlags"])
                case _:
                    assert_never(endpoint)
        except OSError as e:
            return type(e).__name__
        finally:
            await pp.aclose()

    with capture_logs() as logs:
        got = anyio.run(go)
    assert got == (["Delta"] if endpoint == "pricing" else ["enableDelta"])
    assert [e["log_level"] for e in logs if e["event"] == "pp_cache_write_failed"] == ["debug"]


def test_the_readme_says_an_answer_that_cannot_be_cached_is_still_used() -> None:
    readme = (pathlib.Path(__file__).parents[2] / "README.md").read_text()
    section = readme.split("### How PointsPath airline selection works")[1].split("\n### ")[0]
    assert "an answer whose cache file cannot be written is still used" in section
