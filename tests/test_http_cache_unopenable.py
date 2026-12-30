# pyright: reportPrivateUsage=false
# DIVERGE: the MockTransport goes in through `_client`, as in test_http_cache.py;
# the constructor has no transport injection point.
"""A response cache that cannot be opened costs the cache, never the request."""

from __future__ import annotations

import io
import pathlib
import sqlite3
import sys
from typing import Any, override

import anyio
import httpx
import pytest
from structlog.testing import capture_logs

from flight_cli import _http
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


@pytest.mark.parametrize(
    "error",
    [PermissionError(13, "Permission denied"), sqlite3.DatabaseError("file is not a database")],
    ids=["unwritable", "corrupt"],
)
def test_a_request_is_answered_whatever_error_opening_the_store_raises(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    # A stub raises it, because a read-only directory does not stop root.
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(_http.diskcache, "Cache", refuse)
    with capture_logs() as logs:
        try:
            got: object = anyio.run(_ask, tmp_path)
        except Exception as e:
            got = type(e).__name__
    assert got == ([_ANSWER, _ANSWER], True)
    assert [(e["event"], e["log_level"], e["error"]) for e in logs] == [
        ("cache_open_failed", "warning", str(error))
    ]


class _FullDisk(io.StringIO):
    """A stdout redirected to a disk with no room left."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = ""

    @override
    def write(self, s: str) -> int:
        self.refused += s
        raise OSError(28, "No space left on device")


def test_a_request_is_answered_when_the_warning_cannot_be_written(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the CLI configures structlog. For any other caller the line goes to stdout.
    root = tmp_path / "root-is-a-file"
    root.write_text("")
    stdout = _FullDisk()
    monkeypatch.setattr(sys, "stdout", stdout)
    try:
        got: object = anyio.run(_ask, root)
    except Exception as e:
        got = type(e).__name__
    assert got == ([_ANSWER, _ANSWER], True)
    assert "cache_open_failed" in stdout.refused
