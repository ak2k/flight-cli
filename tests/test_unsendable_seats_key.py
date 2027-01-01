# pyright: reportPrivateUsage=false
"""A seats.aero API key that no HTTP header can carry is refused where it is
read, in a sentence that never quotes it. The real httpx and h11 stack answers
from memory, so nothing reaches the network."""

from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path

import anyio
import httpcore
import pytest
from typer.testing import CliRunner

from flight_cli import _doctor, cli
from flight_cli.providers import registry
from flight_cli.providers.base import LegQuery, award_run
from flight_cli.providers.seats_aero import auth as seats_auth
from flight_cli.providers.seats_aero.client import SeatsAeroClient
from flight_cli.providers.seats_aero.provider import SeatsAeroProvider
from test_doctor import World, _by_id, _fails_as, _run, world

__all__ = ["world"]

_BAD = "pro_SEC\nRET"
_CANNOT = (
    "No HTTP header can carry the Seats.aero API key: "
    "it holds a line break, a NUL or a non-ASCII character."
)
_REFUSED = (
    f"{_CANNOT} Replace SEATS_AERO_API_KEY if it is set; "
    "otherwise run `flight auth seats-aero key <KEY>`."
)
_UNSENDABLE = [
    "pro_SEC\nRET",
    "pro_SEC\rRET",
    "pro_SEC\x00RET",
    "pro_SEC\x0bRET",
    "pro_SEC\x0cRET",
    "pro_SEC\u00e9RET",
]
_UNSENDABLE_IDS = ["lf", "cr", "nul", "vt", "ff", "non-ascii"]


@pytest.fixture
def real_stack(world: World, monkeypatch: pytest.MonkeyPatch) -> World:
    """`world`, with seats.aero asked through httpx and h11 themselves."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy") or name.startswith("SSL"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("no_proxy", "*")
    answer = b"HTTP/1.1 200 OK\r\n\r\n"
    pool = partial(
        httpcore.AsyncConnectionPool, network_backend=httpcore.AsyncMockBackend([answer])
    )
    monkeypatch.setattr(httpcore, "AsyncConnectionPool", pool)
    monkeypatch.setattr(_doctor, "SeatsAeroClient", SeatsAeroClient)
    return world


def _award_search_reasons() -> list[str]:
    leg = LegQuery(
        origin="JFK", destination="LHR", date="2026-08-15", slice_index=0, label="outbound"
    )

    async def go() -> list[str]:
        with award_run() as run:
            _, providers = await registry.gather_awards(
                [leg], cabins=("Economy",), provider_filter=("seats-aero",)
            )
            for p in providers:
                if isinstance(p, SeatsAeroProvider):
                    await p.aclose()
        return [f.reason for f in run.failures]

    return anyio.run(go)


def test_a_key_no_request_can_carry_is_refused_unquoted_by_doctor_and_an_award_search(
    real_stack: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(seats_auth.API_KEY_ENV, _BAD)
    said = {
        "doctor": _by_id(_run())["seats-aero"].detail,
        "award search": str(_award_search_reasons()),
    }
    assert said == {"doctor": _REFUSED, "award search": str([_REFUSED])}


@pytest.mark.parametrize("key", _UNSENDABLE, ids=_UNSENDABLE_IDS)
def test_a_stored_key_no_request_can_carry_fails_the_doctor_check_as_config(
    real_stack: World, key: str
) -> None:
    assert seats_auth.KEY_PATH.is_relative_to(real_stack.tmp)
    seats_auth.KEY_PATH.write_text(json.dumps({"api_key": key}))
    c = _fails_as(_run(), "seats-aero", "config")
    assert c.detail == _REFUSED


def test_a_refused_key_still_counts_as_configured(
    real_stack: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(seats_auth.API_KEY_ENV, _BAD)
    try:
        loaded = seats_auth.load_key()
    except seats_auth.SeatsAuthError:
        loaded = None
    assert (loaded, seats_auth.is_configured()) == (None, True)


def test_whoami_says_why_a_refused_key_cannot_be_used(
    real_stack: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(seats_auth.API_KEY_ENV, _BAD)
    result = CliRunner().invoke(cli.app, ["auth", "seats-aero", "whoami"])
    assert (result.exit_code, result.stderr) == (1, _REFUSED + "\n"), repr(result.exception)
    assert result.stdout == ""


@pytest.mark.parametrize("key", _UNSENDABLE, ids=_UNSENDABLE_IDS)
def test_a_key_no_request_can_carry_is_not_saved(real_stack: World, key: str) -> None:
    assert seats_auth.KEY_PATH.is_relative_to(real_stack.tmp)
    seats_auth.save_key("pro_kept")
    result = CliRunner().invoke(cli.app, ["auth", "seats-aero", "key", key])
    assert (result.exit_code, result.stderr) == (1, f"{_CANNOT} Nothing was saved.\n")
    assert result.stdout == ""
    assert json.loads(seats_auth.KEY_PATH.read_text()) == {"api_key": "pro_kept"}


@pytest.mark.parametrize("key", ["pro_a\tb", "pro_a\x01b", "pro_a\x7fb", "  pro_ab\n"])
def test_a_key_a_header_can_carry_still_saves_and_loads(real_stack: World, key: str) -> None:
    assert seats_auth.KEY_PATH.is_relative_to(real_stack.tmp)
    seats_auth.save_key(key)
    assert seats_auth.load_key() == key.strip()


def test_the_docs_say_a_key_no_header_can_carry_is_refused() -> None:
    root = Path(__file__).parent.parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    memo = (root / "docs/memories/doctor.md").read_text(encoding="utf-8")
    assert (
        "A seats.aero key that holds a line break, a NUL or a non-ASCII character "
        "fails that check with no request, and `flight auth seats-aero key` does not save it."
    ) in readme
    assert "a seats.aero key that no HTTP header can carry" in memo
