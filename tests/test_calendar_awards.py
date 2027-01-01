# pyright: reportPrivateUsage=false
"""`calendar --awards K` searches award space on the K cheapest priced dates.

Matrix serves the live JFK-LAX fixture of `test_calendar_formats`; the award
providers are a stub that has space on October 31 only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from conftest import LITERAL_DATES_NOW
from flight_cli import _config, _envelope, cli
from flight_cli.providers import registry
from flight_cli.providers.base import AwardFlight, CabinAward, LegQuery, record_failure
from test_calendar_formats import _BODY, _ROUTE, _envelope_of, _run, _serve
from test_calendar_split import _pair_client, _result

pytestmark = pytest.mark.time_machine(LITERAL_DATES_NOW)

_ENVELOPE = ("--format", "envelope")


def _providers(
    monkeypatch: pytest.MonkeyPatch, *, configured: bool = True, seats: int | None = None
) -> list[str]:
    """Economy award space on 2026-10-31 alone; the dates asked are recorded."""
    asked: list[str] = []

    async def _gather(
        legs: list[LegQuery], **_kw: Any
    ) -> tuple[list[list[AwardFlight]], list[Any]]:
        asked.extend(f"{q.origin}-{q.destination} {q.date}" for q in legs)
        found = AwardFlight(
            origin="JFK",
            destination="LAX",
            departure="2026-10-31T08:00:00",
            arrival="2026-10-31T11:00:00",
            flight_number="AA1",
            program="American Airlines",
            cabins=[CabinAward("Economy", 12500, 5.6, "USD", remaining_seats=seats)],
        )
        return ([[found] if q.date == "2026-10-31" else [] for q in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: configured)
    return asked


def _calendar_awards() -> dict[str, Any]:
    result = _run(*_ROUTE, "--gf-transport", "http", "--awards", "2", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    return _envelope_of(result)


def test_the_cheapest_dates_are_searched_for_award_space(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, _BODY)
    asked = _providers(monkeypatch)
    env = _calendar_awards()
    # USD407 is the fixture's lowest fare, on four dates: the two earliest are asked.
    assert asked == ["JFK-LAX 2026-10-31", "JFK-LAX 2026-11-04"]
    assert env["awards"] == [
        {
            "departure": "2026-10-31",
            "return": "2026-11-07",
            "available": True,
            "programs": ["American Airlines"],
        },
        {"departure": "2026-11-04", "return": "2026-11-11", "available": False, "programs": []},
    ]
    assert not [n for n in env["notes"] if n.startswith("awards:")]


def test_awards_without_a_provider_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, _BODY)
    _providers(monkeypatch, configured=False)
    env = _calendar_awards()
    assert env["awards"] is None
    assert "awards: no award provider is configured" in env["notes"]


@pytest.mark.parametrize(
    ("extra", "seats", "available"),
    [
        pytest.param((), 1, True, id="one-seat-for-one"),
        pytest.param(("--cabin", "business"), None, False, id="economy-only-for-business"),
        pytest.param(("--adults", "3"), 1, False, id="one-seat-for-three"),
        pytest.param(("--adults", "3"), None, True, id="unreported-seats-for-three"),
    ],
)
def test_a_date_has_award_space_only_for_an_offer_that_seats_the_party_in_the_cabin(
    monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...], seats: int | None, available: bool
) -> None:
    _serve(monkeypatch, _BODY)
    _providers(monkeypatch, seats=seats)
    result = _run(*_ROUTE, "--gf-transport", "http", *extra, "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    [entry] = _envelope_of(result)["awards"]
    assert entry["departure"] == "2026-10-31"
    assert entry["available"] is available
    assert entry["programs"] == (["American Airlines"] if available else [])


@pytest.mark.parametrize(
    "spelling", ["premium", "premiumcoach", "premium_coach", "premium_economy", "Premium-Coach"]
)
def test_every_premium_spelling_asks_the_providers_for_premium_economy(
    monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    _serve(monkeypatch, _BODY)
    asked: list[tuple[str, ...]] = []

    async def _gather(
        legs: list[LegQuery], *, cabins: tuple[str, ...], **_kw: Any
    ) -> tuple[list[list[AwardFlight]], list[Any]]:
        asked.append(cabins)
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    cabin = ("--cabin", spelling)
    result = _run(*_ROUTE, "--gf-transport", "http", *cabin, "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert asked == [("Premium economy",)]


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(("--format", "json"), id="json"),
        pytest.param(("--format", "envelope", "--fast"), id="fast"),
    ],
)
def test_awards_under_json_or_fast_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    _serve(monkeypatch, _BODY)
    asked = _providers(monkeypatch)
    result = _run(*_ROUTE, "--gf-transport", "http", "--awards", "2", *extra)
    assert result.exit_code == 2
    assert "needs --format envelope" in result.output
    assert asked == []


def test_a_failed_award_query_keeps_the_calendar(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, _BODY)
    _providers(monkeypatch)

    async def _boom(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("seats down")

    monkeypatch.setattr(registry, "gather_awards", _boom)
    result = _run(*_ROUTE, "--gf-transport", "http", "--awards", "2", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert env["awards"] is None
    assert env["complete"] is False
    assert "awards: the award query failed" in env["notes"]
    assert env["results"]
    assert "--awards: award query failed: seats down" in result.output


def test_a_metro_calendar_asks_at_most_eight_airport_pairs_a_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, _BODY)
    asked = _providers(monkeypatch)
    route = ["calendar", "NYC", "LON", "--start", "2026-10-20", "--end", "2026-11-16", "-d", "7"]
    result = _run(*route, "--gf-transport", "http", "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert len(asked) == 8
    assert len({a.split()[0] for a in asked}) == 8
    assert "awards: asked the first 8 airport pairs" in _envelope_of(result)["notes"]


_OWN_PAIR_NOTE = (
    "asked 8 airport pairs a date: the first 8, or the one its fare is on and the first 7"
)
_METRO_PAIRS = [
    (o, d) for o in ("JFK", "LGA", "EWR") for d in ("LHR", "LGW", "STN", "LTN", "LCY", "SEN")
]
_METRO_ROUTE = ("calendar", "NYC", "LON", "--start", "2026-10-20", "--end", "2026-11-16", "-d", "7")


@pytest.mark.parametrize(
    ("cheap", "note"),
    [
        pytest.param(("EWR", "LHR"), _OWN_PAIR_NOTE, id="past-the-eighth"),
        pytest.param(("JFK", "LGW"), "asked the first 8 airport pairs", id="among-the-first"),
    ],
)
def test_a_metro_calendar_asks_the_airport_pair_its_cheapest_fare_is_on(
    monkeypatch: pytest.MonkeyPatch, cheap: tuple[str, str], note: str
) -> None:
    """A date is picked for the fare of one pair, so that pair is among the eight asked."""
    day = {p: "USD300.00" if p == cheap else "USD500.00" for p in _METRO_PAIRS}
    _pair_client(monkeypatch, {p: _result({10: {31: (v, 1, {7: v})}}) for p, v in day.items()})
    asked = _providers(monkeypatch)
    result = _run(*_METRO_ROUTE, "--gf-transport", "http", "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert len(asked) == len(set(asked)) == 8
    assert f"{cheap[0]}-{cheap[1]} 2026-10-31" in asked
    assert f"awards: {note}" in _envelope_of(result)["notes"]


def test_each_date_of_a_metro_calendar_asks_its_own_airport_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two dates priced by different pairs each ask their own eight, and each
    date's answer is read from its own eight queries."""
    fares = {p: {30: "USD500.00", 31: "USD500.00"} for p in _METRO_PAIRS}
    fares["EWR", "LHR"][30] = "USD300.00"
    fares["JFK", "LGW"][31] = "USD310.00"
    _pair_client(
        monkeypatch,
        {p: _result({10: {d: (v, 1, {7: v}) for d, v in f.items()}}) for p, f in fares.items()},
    )
    asked = _providers(monkeypatch)
    result = _run(*_METRO_ROUTE, "--gf-transport", "http", "--awards", "2", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    first = [f"{o}-{d}" for o, d in _METRO_PAIRS[:8]]
    assert asked == [f"{p} 2026-10-30" for p in ["EWR-LHR", *first[:7]]] + [
        f"{p} 2026-10-31" for p in first
    ]
    env = _envelope_of(result)
    # The stub has space on October 31 alone, the second date picked.
    assert [(e["departure"], e["available"]) for e in env["awards"]] == [
        ("2026-10-30", False),
        ("2026-10-31", True),
    ]
    assert f"awards: {_OWN_PAIR_NOTE}" in env["notes"]


def test_a_date_priced_on_no_listed_airport_pair_asks_the_first_eight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The combined query of a round trip can price a date, and it names the
    codes as typed, not one pair."""
    combined = ("NYC", "LON")
    fares = dict.fromkeys(_METRO_PAIRS, "USD500.00") | {combined: "USD300.00"}
    _pair_client(monkeypatch, {p: _result({10: {31: (v, 1, {7: v})}}) for p, v in fares.items()})
    asked = _providers(monkeypatch)
    result = _run(*_METRO_ROUTE, "--gf-transport", "http", "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    env = _envelope_of(result)
    assert [(r["row"]["origin"], r["row"]["destination"]) for r in env["results"]] == [combined]
    assert asked == [f"{o}-{d} 2026-10-31" for o, d in _METRO_PAIRS[:8]]
    assert "awards: asked the first 8 airport pairs" in env["notes"]


def test_the_award_search_asks_the_cabin_by_its_provider_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, _BODY)
    asked: list[tuple[str, ...]] = []

    async def _gather(
        legs: list[LegQuery], *, cabins: tuple[str, ...], **_kw: Any
    ) -> tuple[list[list[AwardFlight]], list[Any]]:
        asked.append(cabins)
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    result = _run(
        *_ROUTE, "--gf-transport", "http", "--cabin", "business", "--awards", "1", *_ENVELOPE
    )
    assert result.exit_code == 0, result.output
    assert asked == [("Business",)]


def test_the_award_search_asks_seats_for_the_whole_party(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, _BODY)
    seats: list[object] = []

    async def _gather(legs: list[LegQuery], **kw: Any) -> tuple[list[list[AwardFlight]], list[Any]]:
        seats.append(kw.get("num_passengers"))
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    party = ("--adults", "2", "--children", "1")
    result = _run(*_ROUTE, "--gf-transport", "http", *party, "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert seats == [3]


def test_the_docs_name_the_awards_option() -> None:
    root = Path(__file__).resolve().parent.parent
    readme = " ".join((root / "README.md").read_text().split())
    assert "`calendar --awards K`" in readme
    assert "`--awards K` answers in a block of lines under the table" in readme
    assert "deserves its own design" not in readme
    skill = (root / ".claude" / "skills" / "flight-search" / "SKILL.md").read_text()
    assert "`--awards K` (the table or `--format envelope`, not `--fast`" in skill


def test_the_readme_says_which_airport_pairs_a_date_is_asked() -> None:
    root = Path(__file__).resolve().parent.parent
    readme = " ".join((root / "README.md").read_text().split())
    assert (
        "one query per date and airport pair (at most 8 pairs a date: the first 8, or, "
        "when the date's cheapest fare is on a later pair, that pair and the first 7)."
    ) in readme


def test_an_award_provider_that_failed_narrows_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, _BODY)

    async def _gather(
        legs: list[LegQuery], **_kw: Any
    ) -> tuple[list[list[AwardFlight]], list[Any]]:
        record_failure("Seats.aero", "ReadTimeout")
        _envelope.narrow()
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    env = _calendar_awards()
    assert env["complete"] is False
    assert "Awards incomplete: Seats.aero failed (ReadTimeout)." in env["notes"]


def test_the_providers_are_asked_with_the_options_config_toml_sets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`calendar --awards` asks for the programs and airlines a search asks for."""
    (tmp_path / "config.toml").write_text(
        '[providers.sa]\nsources = ["aeroplan"]\n'
        '[providers.pp]\nairlines = ["United", "Delta"]\ncabins = ["Business"]\n'
    )
    monkeypatch.setenv("FLIGHT_CLI_CONFIG_DIR", str(tmp_path))
    _serve(monkeypatch, _BODY)
    asked: list[tuple[Any, Any]] = []
    cabins: list[Any] = []

    async def _gather(legs: list[LegQuery], **kw: Any) -> tuple[list[list[AwardFlight]], list[Any]]:
        asked.append((kw.get("seats_sources"), kw.get("pp_airlines")))
        cabins.append(kw.get("cabins"))
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    result = _run(*_ROUTE, "--gf-transport", "http", "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 0, result.output
    assert asked == [(("aeroplan",), ("United", "Delta"))]
    # The calendar's own cabin is the one asked, whatever config.toml lists.
    assert cabins == [("Economy",)]
    root = Path(__file__).resolve().parent.parent
    readme = " ".join((root / "README.md").read_text().split())
    assert (
        "`[providers.seats-aero] sources` and `[providers.pp] airlines` in config.toml apply "
        "as they do to `search`; `cabins` does not, as the calendar's own cabin is the one "
        "asked. A config.toml that does not load exits 2 before any request." in readme
    )


def test_a_config_toml_that_does_not_load_stops_only_an_award_calendar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--awards` alone reads the file, and refuses it as `search` does."""
    (tmp_path / "config.toml").write_text("[providers.pp\n")
    monkeypatch.setenv("FLIGHT_CLI_CONFIG_DIR", str(tmp_path))
    matrix = _serve(monkeypatch, _BODY)
    asked = _providers(monkeypatch)
    # Both given, so the calendar's own `[http]` settings need no read of the file.
    calendar = (*_ROUTE, "--gf-transport", "http", "--rps", "10", "--impersonate", "chrome")
    result = _run(*calendar, "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 2, result.output
    assert "Failed to load" in result.stderr
    assert result.stdout == ""
    assert (matrix, asked) == ([], [])
    plain = _run(*calendar, *_ENVELOPE)
    assert plain.exit_code == 0, plain.output
    assert matrix


def test_a_config_toml_nested_past_the_recursion_limit_stops_an_award_calendar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """tomllib raises RecursionError on it, which is neither an OSError nor a ValueError."""
    (tmp_path / "config.toml").write_text("a=" + "[" * 20_000 + "]" * 20_000)
    monkeypatch.setenv("FLIGHT_CLI_CONFIG_DIR", str(tmp_path))
    matrix = _serve(monkeypatch, _BODY)
    asked = _providers(monkeypatch)
    calendar = (*_ROUTE, "--gf-transport", "http", "--rps", "10", "--impersonate", "chrome")
    result = _run(*calendar, "--awards", "1", *_ENVELOPE)
    assert result.exit_code == 2, repr(result.exception)
    assert "Failed to load" in result.stderr
    assert result.stdout == ""
    assert (matrix, asked) == ([], [])


def test_a_config_toml_broken_while_the_calendar_runs_does_not_stop_the_award_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The award query follows config.toml as it was before the calendar was asked."""
    config = tmp_path / "config.toml"
    config.write_text('[cache]\nenabled = false\n[providers.sa]\nsources = ["aeroplan"]\n')
    monkeypatch.setenv("FLIGHT_CLI_CONFIG_DIR", str(tmp_path))
    _serve(monkeypatch, _BODY)
    answer = cli.MatrixClient.execute

    async def _execute(*args: Any, **kw: Any) -> Any:
        config.write_text("[providers.sa\n")
        return await answer(*args, **kw)

    monkeypatch.setattr(cli.MatrixClient, "execute", _execute)
    asked: list[tuple[Any, Any]] = []

    async def _gather(legs: list[LegQuery], **kw: Any) -> tuple[list[list[AwardFlight]], list[Any]]:
        asked.append((kw.get("seats_sources"), kw.get("refresh")))
        return ([[] for _ in legs], [])

    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    # Not `_run`: its --no-cache leaves the cache setting of config.toml unread.
    args = (*_ROUTE, "--gf-transport", "http", "--awards", "1", *_ENVELOPE)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, repr(result.exception)
    assert config.read_text() == "[providers.sa\n"
    assert asked == [(("aeroplan",), True)]


@pytest.mark.parametrize("enabled", [True, False])
def test_an_award_calendar_reads_its_cache_setting_with_the_provider_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool
) -> None:
    """One read of config.toml settles both, so a file that stops loading after it
    changes neither what Matrix nor what the providers are asked."""
    config = tmp_path / "config.toml"
    config.write_text(f"[cache]\nenabled = {str(enabled).lower()}\n")
    monkeypatch.setenv("FLIGHT_CLI_CONFIG_DIR", str(tmp_path))
    read = _config.load

    def _load() -> dict[str, Any]:
        found = read()
        config.write_text("[providers.sa\n")
        return found

    monkeypatch.setattr(_config, "load", _load)
    _serve(monkeypatch, _BODY)
    answer = cli.MatrixClient.execute
    cached: list[Any] = []

    async def _execute(*args: Any, **kw: Any) -> Any:
        cached.append(kw["cache"])
        return await answer(*args, **kw)

    async def _gather(legs: list[LegQuery], **kw: Any) -> tuple[list[list[AwardFlight]], list[Any]]:
        cached.append(not kw["refresh"])
        return ([[] for _ in legs], [])

    monkeypatch.setattr(cli.MatrixClient, "execute", _execute)
    monkeypatch.setattr(registry, "gather_awards", _gather)
    monkeypatch.setattr(registry, "has_any_configured", lambda: True)
    # Not `_run`: its --no-cache leaves the cache setting of config.toml unread.
    http = ("--gf-transport", "http", "--rps", "10", "--impersonate", "chrome")
    result = CliRunner().invoke(cli.app, (*_ROUTE, *http, "--awards", "1", *_ENVELOPE))
    assert result.exit_code == 0, repr(result.exception)
    assert cached == [enabled, enabled]
