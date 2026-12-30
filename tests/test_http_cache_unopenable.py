# pyright: reportPrivateUsage=false
# DIVERGE: the MockTransport goes in through `_client`, as in test_http_cache.py;
# the constructor has no transport injection point.
"""A response cache that cannot be opened costs the cache, never the request."""

from __future__ import annotations

import pathlib
from typing import Any

import anyio
import httpx
from structlog.testing import capture_logs

from flight_cli._http import HttpTransport

_URL = "https://example.test/v1/search"
_ANSWER: dict[str, Any] = {"solutionList": {"solutions": []}}


async def _ask(cache_dir: pathlib.Path) -> tuple[list[dict[str, Any]], bool]:
    """Send a POST and a GET, forget both, and close."""
    t = HttpTransport(cache_dir=cache_dir, rps=1000.0)
    t._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=_ANSWER))
    )
    async with t:
        answers = [await t.post_json(_URL, {"q": 1}), await t.get_json(_URL)]
        await t.forget_post(_URL, {"q": 1})
        await t.forget_get(_URL)
    return answers, t._client.is_closed


def test_a_request_is_answered_when_the_cache_cannot_be_opened(tmp_path: pathlib.Path) -> None:
    # A regular file stands where each directory belongs, so opening fails for root too.
    root = tmp_path / "root-is-a-file"
    root.write_text("")
    under = tmp_path / "http-is-a-file"
    under.mkdir()
    (under / "http").write_text("")

    for cache_dir in (root, under):
        with capture_logs() as logs:
            try:
                got: object = anyio.run(_ask, cache_dir)
            except Exception as e:
                got = type(e).__name__
        assert got == ([_ANSWER, _ANSWER], True)
        assert [(e["event"], e["log_level"]) for e in logs] == [("cache_open_failed", "warning")]


def test_the_readme_says_a_command_runs_without_a_cache_it_cannot_open() -> None:
    readme = (pathlib.Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    assert "a cache that cannot be opened is warned about and not used" in " ".join(readme.split())
