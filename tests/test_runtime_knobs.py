# pyright: reportPrivateUsage=false, reportUnusedFunction=false
"""Tests for env-var + config.toml resolution of rps/impersonate/no-cache.

Order of precedence: explicit CLI flag (None sentinel means "fall through")
> env var > config.toml > hard-coded default. These tests pin the resolver
helpers and the underlying _config functions independently.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import typer
from typer.testing import CliRunner

from flight_cli import _config, cli
from flight_cli import _gflight_ids as gfid
from flight_cli.cli import (
    MatrixClient,
    _resolve_impersonate,
    _resolve_no_cache,
    _resolve_rps,
    app,
)
from flight_cli.domain import Cabin
from test_gf_full_board import _boards_per_cabin, _matrix_multi, _multi_cabin, _partial

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch


@pytest.fixture
def _config_dir(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    # A value exported in the shell would win over the test's config.toml.
    for name in (_config.RPS_ENV, _config.IMPERSONATE_ENV, _config.NO_CACHE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(_config.CONFIG_DIR_ENV, str(tmp_path))
    return tmp_path


def test_a_setting_exported_in_the_shell_does_not_reach_these_tests(
    monkeypatch: MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setenv(_config.RPS_ENV, "3")
    monkeypatch.setenv(_config.IMPERSONATE_ENV, "safari")
    monkeypatch.setenv(_config.NO_CACHE_ENV, "1")
    _ = request.getfixturevalue("_config_dir")
    assert _resolve_rps(None) == _config.DEFAULT_RPS
    assert _resolve_impersonate(None) == _config.DEFAULT_IMPERSONATE
    assert _resolve_no_cache(False) is False


# ─────────────────────────── rps resolution ─────────────────────────────


def test_rps_default_when_nothing_set(_config_dir: Path) -> None:
    assert _resolve_rps(None) == _config.DEFAULT_RPS


def test_rps_explicit_flag_wins_over_env(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(_config.RPS_ENV, "5.0")
    assert _resolve_rps(2.0) == 2.0


def test_rps_env_wins_over_config(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    (_config_dir / "config.toml").write_text("[http]\nrps = 3.0\n")
    monkeypatch.setenv(_config.RPS_ENV, "7.5")
    assert _resolve_rps(None) == 7.5


def test_rps_config_wins_over_default(_config_dir: Path) -> None:
    (_config_dir / "config.toml").write_text("[http]\nrps = 4.0\n")
    assert _resolve_rps(None) == 4.0


def test_rps_bad_env_raises(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(_config.RPS_ENV, "not-a-number")
    with pytest.raises(typer.Exit):
        _resolve_rps(None)


# ─────────────────────────── impersonate resolution ─────────────────────


def test_impersonate_default(_config_dir: Path) -> None:
    assert _resolve_impersonate(None) == _config.DEFAULT_IMPERSONATE


def test_impersonate_explicit_flag_wins(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(_config.IMPERSONATE_ENV, "firefox")
    assert _resolve_impersonate("safari") == "safari"


def test_impersonate_env_wins_over_config(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    (_config_dir / "config.toml").write_text('[http]\nimpersonate = "edge"\n')
    monkeypatch.setenv(_config.IMPERSONATE_ENV, "safari")
    assert _resolve_impersonate(None) == "safari"


def test_impersonate_config(_config_dir: Path) -> None:
    (_config_dir / "config.toml").write_text('[http]\nimpersonate = "firefox"\n')
    assert _resolve_impersonate(None) == "firefox"


def test_an_unknown_impersonate_is_refused_before_a_request_naming_where_it_was_set(
    _config_dir: Path, monkeypatch: MonkeyPatch
) -> None:
    sent: list[str] = []

    def _stub(_search: object, _rps: float, impersonate: str, _no_cache: bool) -> None:
        sent.append(impersonate)
        raise typer.Exit(1)

    monkeypatch.setattr(cli, "_run", _stub)
    dep = (date.today() + timedelta(days=60)).isoformat()
    search = ["search", "JFK", "LHR", "--dep", dep, "--backend", "matrix", "--cash-only"]

    def _invoke(*args: str) -> tuple[int, str, str, list[str]]:
        sent.clear()
        # At 80 columns a refusal line Rich wraps would show as two.
        result = CliRunner().invoke(cli.app, [*search, *args], env={"COLUMNS": "80"})
        return result.exit_code, result.stdout, result.stderr, list(sent)

    def _refused(said: str) -> tuple[int, str, str, list[str]]:
        line = f"Bad impersonate configuration: {said} is not a browser curl_cffi can impersonate\n"
        return 2, "", line, []

    flag = _refused("--impersonate='chrome999'")
    assert _invoke("--impersonate", "chrome999") == flag
    assert _invoke("--impersonate", "chrome999", "--dry-run") == flag

    # Bytes that are no UTF-8 reach Python as surrogates, which curl cannot encode.
    assert _invoke("--impersonate", "chrome\udcff") == _refused("--impersonate='chrome\\udcff'")

    # An alias curl_cffi expands, and the empty name, which impersonates no browser.
    assert _invoke("--impersonate", "chrome")[3] == ["chrome"]
    assert _invoke("--impersonate", "")[3] == [""]

    (_config_dir / "config.toml").write_text('[http]\nimpersonate = "chrome998"\n')
    assert _invoke() == _refused("[http].impersonate='chrome998'")

    monkeypatch.setenv(_config.IMPERSONATE_ENV, "chrome997")
    assert _invoke() == _refused("FLIGHT_IMPERSONATE='chrome997'")

    # A dry run reads neither the variable nor config.toml.
    code, out, errout, calls = _invoke("--dry-run")
    assert (code, errout, calls) == (0, "", [])
    assert "Wire body:" in out

    # `flight doctor` calls the resolver directly, to report what is set.
    assert _config.http_impersonate() == "chrome997"


@pytest.mark.parametrize(
    "config",
    ["[http\n", "a=" + "[" * 20_000 + "]" * 20_000, None],
    ids=["malformed", "nested-too-deep", "a-directory"],
)
def test_a_config_that_does_not_load_is_not_reported_as_a_bad_browser_name(
    _config_dir: Path, capsys: pytest.CaptureFixture[str], config: str | None
) -> None:
    path = _config_dir / "config.toml"
    path.mkdir() if config is None else path.write_text(config)
    # The file is at fault, not the name, whether the load error or an exit ends the run.
    with pytest.raises((OSError, ValueError, RecursionError, typer.Exit)):
        _resolve_impersonate(None)
    assert "Bad impersonate configuration" not in capsys.readouterr().err


def test_a_refused_hand_off_names_the_cabins_google_had_rows_for(
    _config_dir: Path, monkeypatch: MonkeyPatch
) -> None:
    had = "Google Flights had rows for COACH; --backend gflight shows them."
    matrix = _matrix_multi(monkeypatch)

    def _invoke(*args: str) -> tuple[int, int, bool]:
        matrix.clear()
        result = CliRunner().invoke(cli.app, _multi_cabin(*args))
        return result.exit_code, len(matrix), had in " ".join(result.stderr.split())

    _partial(monkeypatch, business_dropped=7)
    assert _invoke("--impersonate", "chrome999") == (2, 0, True)
    assert _invoke("--rps", "0") == (2, 0, True)
    assert _invoke("--impersonate", "chrome") == (0, 1, False)

    # Google had no rows in either cabin, so there are none to name.
    emptied: list[Any] = gfid.Board(dropped=7)
    _boards_per_cabin(monkeypatch, {Cabin.COACH: emptied, Cabin.BUSINESS: emptied})
    result = CliRunner().invoke(cli.app, _multi_cabin("--impersonate", "chrome999"))
    assert (result.exit_code, "had rows" in result.stderr) == (2, False)


# ─────────────────────────── no-cache resolution ────────────────────────


def test_no_cache_default(_config_dir: Path) -> None:
    assert _resolve_no_cache(False) is False


def test_no_cache_flag_forces_true(_config_dir: Path) -> None:
    assert _resolve_no_cache(True) is True


def test_no_cache_env_truthy(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(_config.NO_CACHE_ENV, "1")
    assert _resolve_no_cache(False) is True


def test_no_cache_env_false(_config_dir: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv(_config.NO_CACHE_ENV, "false")
    assert _resolve_no_cache(False) is False


@pytest.mark.parametrize("val", ["1", "true", "yes", "on", "TRUE", "Yes"])
def test_no_cache_env_truthy_variants(
    _config_dir: Path, monkeypatch: MonkeyPatch, val: str
) -> None:
    monkeypatch.setenv(_config.NO_CACHE_ENV, val)
    assert _resolve_no_cache(False) is True


def test_no_cache_config_disabled(_config_dir: Path) -> None:
    (_config_dir / "config.toml").write_text("[cache]\nenabled = false\n")
    assert _resolve_no_cache(False) is True


def test_no_cache_config_enabled(_config_dir: Path) -> None:
    (_config_dir / "config.toml").write_text("[cache]\nenabled = true\n")
    assert _resolve_no_cache(False) is False


def test_a_config_toml_that_does_not_load_exits_2_whichever_setting_reads_it(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Each unloadable file, with each of rps, impersonate and the cache setting as the
    first to read it: a flag settles the ones before it."""
    for name in (_config.RPS_ENV, _config.IMPERSONATE_ENV, _config.NO_CACHE_ENV):
        monkeypatch.delenv(name, raising=False)
    # A relative config dir keeps the path short enough that the line prints all of it.
    monkeypatch.chdir(tmp_path)
    sent: list[object] = []

    async def _execute(*args: object, **_: object) -> None:
        sent.append(args)

    monkeypatch.setattr(MatrixClient, "execute", _execute)
    calendar = ("calendar", "JFK", "LHR", "--start", "2030-06-01", "--end", "2030-06-30")
    readers: dict[str, tuple[str, ...]] = {
        "rps": (),
        "impersonate": ("--rps", "10"),
        "cache": ("--rps", "10", "--impersonate", "chrome"),
    }
    broken = {"syntax": "[providers.pp\n", "nested": "a=" + "[" * 20_000 + "]" * 20_000}
    found: dict[tuple[str, str], tuple[int, bool, int, str]] = {}
    kinds = ("syntax", "nested", "directory", "unsearchable")
    for kind in kinds:
        config = tmp_path / kind / "config.toml"
        config.parent.mkdir()
        if kind in broken:
            config.write_text(broken[kind])
        elif kind == "directory":
            config.mkdir()
        else:
            # The look for the file fails, before any open.
            config.parent.chmod(0)
        monkeypatch.setenv(_config.CONFIG_DIR_ENV, kind)
        for first, flags in readers.items():
            result = CliRunner().invoke(app, (*calendar, "--gf-transport", "http", *flags))
            # The console wraps a long path, so compare with the whitespace removed.
            line = "".join(result.stderr.split())
            found[kind, first] = (
                result.exit_code,
                line.startswith("Failedtoload"),
                line.count("config.toml"),
                result.stdout,
            )
    (tmp_path / "unsearchable").chmod(0o700)
    assert found == {(kind, first): (2, True, 1, "") for kind in kinds for first in readers}
    assert sent == []
