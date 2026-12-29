"""`flight search --dry-run` prints the Matrix query it would send, and sends nothing.

The Matrix runner is replaced by one that raises, so a request leaving the
process fails the test; nothing reaches the network."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import click
import pytest
import typer
from typer.testing import CliRunner

from flight_cli import _config, cli
from flight_cli.client import SEARCH_URL
from flight_cli.providers import registry
from flight_cli.providers.pointspath import provider as pp_provider
from flight_cli.providers.seats_aero import auth as seats_auth
from flight_cli.wire import to_wire

if TYPE_CHECKING:
    from click.testing import Result

    from flight_cli.domain import SpecificDateSearch

_DEP = (date.today() + timedelta(days=60)).isoformat()
_RET = (date.today() + timedelta(days=67)).isoformat()
_BASE = ["search", "JFK", "LHR", "--dep", _DEP]
_MATRIX = [*_BASE, "--backend", "matrix"]
_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def no_send(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*_a: object, **_kw: object) -> NoReturn:
        raise AssertionError("--dry-run sent a Matrix request")

    monkeypatch.setattr(cli, "_run", _raise)


def _invoke(*args: str) -> Result:
    # At 80 columns a refusal line Rich wraps would show as two.
    return CliRunner().invoke(cli.app, list(args), env={"COLUMNS": "80"})


def _body(text: str) -> dict[str, Any]:
    """The JSON object that follows `Wire body:` in the table form."""
    _, _, rest = text.partition("Wire body:\n")
    body: dict[str, Any] = json.loads(rest)
    return body


def test_dry_run_prints_the_matrix_query_without_sending_it() -> None:
    result = _invoke(*_MATRIX, "--routing", "LH+", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Backend: matrix" in result.stdout
    assert "Endpoint: POST " + SEARCH_URL in result.stdout
    assert "LH+" in json.dumps(_body(result.stdout))


def test_dry_run_json_is_one_document() -> None:
    result = _invoke(*_MATRIX, "--format", "json", "--dry-run")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["backend"] == "matrix"
    assert doc["endpoint"] == SEARCH_URL
    assert doc["reason"] == "--backend matrix"
    assert isinstance(doc["wire_body"], dict)


def test_dry_run_names_a_matrix_only_flag_as_the_reason() -> None:
    result = _invoke(*_BASE, "--routing", "BA AA", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Backend: matrix (auto: this search uses a Matrix-only flag)" in result.stdout


def test_dry_run_body_carries_the_cap_currency() -> None:
    """A capped search is asked in USD by default, as the real search asks it."""
    result = _invoke(*_MATRIX, "--max-price", "900", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "USD" in json.dumps(_body(result.stdout))


@pytest.mark.parametrize(
    ("extra", "route"),
    [
        (["--backend", "gflight"], "Google Flights"),
        ([], "Google Flights"),
        (["--backend", "matrix", "--cabin", "economy,business"], "multi-cabin"),
        (["--backend", "matrix", "--format", "csv"], "--format csv"),
    ],
)
def test_dry_run_refuses_a_route_on_one_stderr_line(extra: list[str], route: str) -> None:
    result = _invoke(*_BASE, *extra, "--dry-run")
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert route in result.stderr


def test_dry_run_refuses_slice_searches_on_one_stderr_line() -> None:
    result = _invoke(
        "search",
        "--slice",
        "JFK-LHR:" + _DEP,
        "--slice",
        "LHR-CDG:" + _DEP,
        "--backend",
        "gflight",
        "--dry-run",
    )
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert "--slice" in result.stderr


@pytest.mark.parametrize(
    ("args", "route"),
    [
        ([*_BASE, "--routing", "BA AA", "--cabin", "economy,business"], "multi-cabin"),
        ([*_BASE, "--routing", "BA AA", "--format", "csv"], "--format csv"),
        (["search", "--slice", "JFK-LHR:" + _DEP, "--slice", "LHR-CDG:" + _DEP], "--slice"),
    ],
    ids=["multi-cabin", "csv", "slice"],
)
def test_dry_run_refusal_on_auto_matrix_is_the_only_stderr_line(
    args: list[str], route: str
) -> None:
    """Auto picks Matrix for these, and the refusal is not preceded by the
    picker's "Using Matrix" note: a search that never starts announces nothing."""
    result = _invoke(*args, "--dry-run")
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert route in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        [*_BASE, "--backend", "gflight"],
        [*_BASE, "--routing", "BA AA", "--cabin", "economy,business"],
    ],
    ids=["google-flights", "auto-matrix-multi-cabin"],
)
def test_dry_run_refusal_beside_json_is_the_only_stderr_line(args: list[str]) -> None:
    """The deprecated --json spelling adds no note before the refusal."""
    result = _invoke(*args, "--json", "--dry-run")
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert "--dry-run does not cover" in result.stderr


@pytest.mark.parametrize(
    "extra", [[], ["--format", "json"], ["--fare-rules", "--format", "json"]], ids=str
)
def test_dry_run_reads_no_award_config_or_credentials(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    """Nothing is sent, so no award provider is asked: a config.toml that would
    not load and the providers' credential checks are never reached."""

    def _read(*_a: object, **_kw: object) -> NoReturn:
        raise AssertionError("--dry-run read award-provider credentials")

    _config.DEFAULT_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ = _config.DEFAULT_CONFIG_PATH.write_text("x = = 1\n")
    monkeypatch.setattr(registry, "has_any_configured", _read)
    monkeypatch.setattr(pp_provider, "is_configured", _read)
    monkeypatch.setattr(seats_auth, "is_configured", _read)
    result = _invoke(*_MATRIX, *extra, "--dry-run")
    assert result.exit_code == 0, result.output
    assert SEARCH_URL in result.stdout


@pytest.mark.parametrize("extra", [[], ["--format", "json"]], ids=str)
def test_dry_run_ignores_awards_only_beside_fare_rules(extra: list[str]) -> None:
    """--awards-only conflicts with --fare-rules only over what the two print,
    and a dry run prints neither: the query is the one --fare-rules sends."""
    result = _invoke(*_MATRIX, "--fare-rules", "--awards-only", *extra, "--dry-run")
    assert result.exit_code == 0, result.output
    assert SEARCH_URL in result.stdout


def test_dry_run_refuses_sellers_as_the_matrix_search_does() -> None:
    result = _invoke(*_MATRIX, "--sellers", "--dry-run")
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "--sellers needs a Google Flights result" in result.stderr


def test_readme_names_dry_run() -> None:
    assert "--dry-run" in (_ROOT / "README.md").read_text()


@pytest.mark.parametrize(
    "args",
    [
        [*_BASE, "--return", _RET, "--routing", "BA+", "--routing-ret", "AA+"],
        ["search", "--slice", "JFK-LHR:" + _DEP, "--slice", "CDG-JFK:" + _RET],
    ],
    ids=["round-trip", "slices"],
)
def test_dry_run_prints_every_slice_of_the_query_the_matrix_search_sends(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """The body is compared with the one the same search hands the Matrix runner."""
    asked: list[SpecificDateSearch] = []

    def _record(search: SpecificDateSearch, *_a: object, **_kw: object) -> NoReturn:
        asked.append(search)
        raise typer.Exit(0)

    dry = _invoke(*args, "--backend", "matrix", "--dry-run")
    assert dry.exit_code == 0, dry.output
    monkeypatch.setattr(cli, "_run", _record)
    _ = _invoke(*args, "--backend", "matrix", "--cash-only")
    assert [to_wire(search).as_json() for search in asked] == [_body(dry.stdout)]
    assert len(_body(dry.stdout)["inputs"]["slices"]) == 2


def test_dry_run_refusal_names_the_one_cabin_query_it_prints() -> None:
    result = _invoke(*_BASE, "--backend", "gflight", "--dry-run")
    assert result.stderr.strip() == (
        "--dry-run does not cover Google Flights searches yet; it prints a one-cabin Matrix query."
    )
    doc = cli._dry_run_matrix.__doc__  # pyright: ignore[reportPrivateUsage] — the pinned docstring
    assert (doc or "").startswith(
        "`search --dry-run`: print the one-cabin Matrix query without sending it."
    )


def test_dry_run_help_names_what_it_covers() -> None:
    group = typer.main.get_command(cli.app)
    assert isinstance(group, click.Group)
    (option,) = [p for p in group.commands["search"].params if "--dry-run" in p.opts]
    assert getattr(option, "help", None) == (
        "Print the resolved Matrix query (backend, endpoint, wire body) and "
        "exit without sending it. A one-cabin Matrix search only, and --slice "
        "needs --backend matrix; --format table or json."
    )


def test_readme_says_what_dry_run_covers() -> None:
    assert (
        "- `--dry-run` (`search`) — print the Matrix query a one-cabin Matrix search would "
        "send, a round trip's included (backend, endpoint, wire body; `--format json` for one "
        "document) and exit without sending it. Google Flights and multi-cabin searches, a "
        "`--slice` search without `--backend matrix`, and a `--format` other than `table` or "
        "`json`, are refused with exit 2 for now. A `--rps` that is not a usable rate is "
        "refused with exit 2, as the search refuses it.\n"
    ) in (_ROOT / "README.md").read_text(encoding="utf-8")


def test_dry_run_refuses_a_request_rate_the_matrix_search_refuses() -> None:
    """The query is not printed as good to send with a flag that ends the real search."""
    for rate in ("0", "-1", "nan"):
        sent = _invoke(*_MATRIX, "--rps", rate)
        assert (sent.exit_code, "Bad rps configuration" in sent.stderr) == (2, True), sent.output
        for form in ([], ["--format", "json"]):
            dry = _invoke(*_MATRIX, *form, "--rps", rate, "--dry-run")
            assert (dry.exit_code, dry.stdout, dry.stderr) == (2, "", sent.stderr), (rate, form)
    assert _invoke(*_MATRIX, "--rps", "0.5", "--dry-run").exit_code == 0


def test_dry_run_refuses_an_uncovered_route_before_its_request_rate() -> None:
    result = _invoke(*_BASE, "--backend", "gflight", "--rps", "0", "--dry-run")
    assert result.exit_code == 2, result.output
    assert "does not cover Google Flights searches" in result.stderr
    assert "Bad rps configuration" not in result.stderr
