"""`calendar` refuses a window whose --end is before its --start, before any backend."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from typer.testing import CliRunner

from flight_cli import cli

if TYPE_CHECKING:
    import pytest

_SKILL = Path(__file__).parents[1] / ".claude" / "skills" / "flight-search" / "SKILL.md"
_README = Path(__file__).parents[1] / "README.md"


def test_an_end_before_the_start_is_refused_before_any_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_load(*_a: object, **_k: object) -> object:
        raise AssertionError("a refusal loads nothing")

    monkeypatch.setattr(cli, "_run_fast_calendar_grid", _no_load)
    monkeypatch.setattr(cli, "_run_fast_browser_grid", _no_load)
    start = date.today() + timedelta(days=60)
    end = start - timedelta(days=5)
    args = ["calendar", "JFK", "LAX", "--start", start.isoformat(), "--end", end.isoformat()]
    result = CliRunner().invoke(
        cli.app, [*args, "--no-cache", "--fast", "--gf-transport", "http", "-d", "5-7"]
    )
    err = " ".join(result.stderr.split())
    assert (result.exit_code, result.stdout) == (2, "")
    assert f"--end '{end.isoformat()}' is before --start '{start.isoformat()}'" in err
    assert "An `--end` before `--start` exits 2 before any backend is asked." in _SKILL.read_text()


def test_detail_refuses_a_window_that_ends_before_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The window is the calendar's, so `detail` refuses it in `calendar`'s words."""
    sent: list[object] = []

    def _answer(search: object, *_a: object) -> object:
        sent.append(search)
        raise typer.Exit(0)

    monkeypatch.setattr(cli, "_run", _answer)
    start = date.today() + timedelta(days=60)
    end = start - timedelta(days=5)
    args = ["detail", "JFK", "LAX", "--dep", start.isoformat(), "--no-cache"]
    refused = CliRunner().invoke(cli.app, [*args, "--end", end.isoformat()])
    err = " ".join(refused.stderr.split())
    assert (refused.exit_code, refused.stdout, sent) == (2, "", [])
    assert f"--end '{end.isoformat()}' is before --start '{start.isoformat()}'" in err
    one_day = CliRunner().invoke(cli.app, [*args, "--end", start.isoformat()])
    assert (one_day.exit_code, len(sent)) == (0, 1), one_day.output
    assert "# detail exits 2 on an --end before --start (default: --dep)." in _README.read_text()


def test_detail_compares_the_end_with_a_typed_start_not_with_dep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[object] = []

    def _answer(search: object, *_a: object) -> object:
        sent.append(search)
        raise typer.Exit(0)

    monkeypatch.setattr(cli, "_run", _answer)
    dep = date.today() + timedelta(days=60)
    start, end = dep + timedelta(days=10), dep + timedelta(days=5)
    args = ["detail", "JFK", "LAX", "--dep", dep.isoformat(), "--no-cache"]
    window = ["--start", start.isoformat(), "--end", end.isoformat()]
    result = CliRunner().invoke(cli.app, [*args, *window])
    err = " ".join(result.stderr.split())
    assert (result.exit_code, result.stdout, sent) == (2, "", [])
    assert f"--end '{end.isoformat()}' is before --start '{start.isoformat()}'" in err


def test_a_default_end_past_the_last_date_is_refused_without_a_traceback() -> None:
    for start in (["calendar", "JFK", "LAX", "--start"], ["detail", "JFK", "LAX", "--dep"]):
        result = CliRunner().invoke(cli.app, [*start, "9999-12-15", "--no-cache"])
        err = " ".join(result.stderr.split())
        assert (result.exit_code, result.stdout) == (2, ""), (start, result.exception)
        assert "the default --end, 30 days after '9999-12-15', is past 9999-12-31" in err
