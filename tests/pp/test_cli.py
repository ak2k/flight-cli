# pyright: reportPrivateUsage=false
"""Tests for the small parsing/normalization helpers in pp.cli."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from flight_cli.models import Itinerary, ItineraryDetails, Slice, SliceEndpoint
from flight_cli.pp.cli import (
    _basic_economy_award_for_cabin,
    _best_award_for_cabin,
    _fmt_award_cell,
    _fmt_funding,
    _fmt_iso_compact,
    _fmt_stops,
    _normalize_cabin,
    _parse_cash,
    _parse_csv,
    _render_pp_only,
    _serialize_matches,
)
from flight_cli.pp.match import MatchedFare
from flight_cli.providers.base import AwardFlight, CabinAward

# ───────────────────────────── _parse_cash ─────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("USD530.00", 530.0),  # Matrix's normal format
        ("$1,078", 1078.0),  # Dollar prefix, comma thousand-sep
        ("1,078 USD", 1078.0),  # Currency suffix
        ("USD 530.00", 530.0),  # With space
        ("USD12345.67", 12345.67),  # Long number
        ("$0.50", 0.5),  # Sub-dollar
        ("EUR250", 250.0),  # Foreign currency
        ("530", 530.0),  # Bare number
    ],
)
def test_parse_cash_recognises_common_formats(raw: str, expected: float) -> None:
    assert _parse_cash(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "—", "-", "no price"])
def test_parse_cash_returns_none_for_empty_or_unparseable(raw: str | None) -> None:
    assert _parse_cash(raw) is None


# ──────────────────────────── _normalize_cabin ─────────────────────────────


@pytest.mark.parametrize(
    "alias,expected",
    [
        ("y", "Economy"),
        ("Y", "Economy"),
        ("economy", "Economy"),
        ("Economy", "Economy"),
        ("coach", "Economy"),
        ("Main", "Economy"),
        ("j", "Business"),
        ("Business", "Business"),
        ("business", "Business"),
        ("BUSINESS", "Business"),
        ("first", "First"),
        ("F", "First"),
        ("premium", "Premium economy"),
        ("premium-economy", "Premium economy"),
        ("Premium Economy", "Premium economy"),
    ],
)
def test_normalize_cabin_canonicalizes_aliases(alias: str, expected: str) -> None:
    assert _normalize_cabin(alias) == expected


def test_normalize_cabin_passes_through_unknown() -> None:
    """Unknown values pass through verbatim — the API call will silently
    return 0 results rather than crashing on a typo."""
    assert _normalize_cabin("Cargo") == "Cargo"


# ──────────────────────────────── _parse_csv ───────────────────────────────


def test_parse_csv_strips_whitespace() -> None:
    assert _parse_csv(" a , b , c ", ()) == ("a", "b", "c")


def test_parse_csv_drops_empty_entries() -> None:
    assert _parse_csv("a,,b,", ()) == ("a", "b")


def test_parse_csv_returns_default_when_none() -> None:
    assert _parse_csv(None, ("default",)) == ("default",)


def test_parse_csv_returns_default_when_empty_string():
    assert _parse_csv("", ("default",)) == ("default",)


# ────────────── _best_award_for_cabin + _fmt_award_cell ────────────────────


def _award(
    cabin: str,
    miles: int,
    tax: float = 0.0,
    program: str = "Test",
    *,
    currency: str = "USD",
    basic: bool = False,
) -> AwardFlight:
    """Minimal AwardFlight for cabin-cell tests. Other fields aren't read by
    the render helpers under test, so we leave them at sensible defaults."""
    return AwardFlight(
        provider="test",
        program=program,
        flight_number="AA100",
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T09:00",
        arrival="2026-08-15T20:00",
        cabins=[
            CabinAward(
                cabin=cabin,
                miles=miles,
                tax_usd=tax,
                tax_currency=currency,
                is_basic_economy=basic,
            )
        ],
        funding_banks=[],
    )


def test_best_award_for_cabin_returns_none_when_absent():
    awards = [_award("Business", 100_000)]
    assert _best_award_for_cabin(awards, "Economy") is None


def test_best_award_for_cabin_picks_cheapest_in_miles():
    awards = [
        _award("Economy", 50_000, program="Expensive"),
        _award("Economy", 30_000, program="Cheap"),
        _award("Economy", 40_000, program="Mid"),
    ]
    best = _best_award_for_cabin(awards, "Economy")
    assert best is not None
    miles, _tax, program, _banks, _ccy, _seats = best
    assert (miles, program) == (30_000, "Cheap")


def _taxed(tax: float, currency: str, miles: int = 30_000, *, basic: bool = False) -> AwardFlight:
    """An Economy award whose program names its tax, so a winner is identifiable."""
    name = f"{currency or 'blank'}{tax:.0f}"
    return _award("Economy", miles, tax, name, currency=currency, basic=basic)


def _winners(*offers: AwardFlight, basic: bool = False) -> list[str]:
    """The winning program under each of the two provider orders."""
    pick = _basic_economy_award_for_cabin if basic else _best_award_for_cabin
    picks = [pick(list(order), "Economy") for order in (offers, offers[::-1])]
    return [best[2] for best in picks if best is not None]


def test_equal_miles_awards_compare_taxes_only_within_one_currency() -> None:
    gbp, usd = _taxed(100, "GBP"), _taxed(120, "USD")
    assert _fmt_award_cell([gbp, usd], "Economy") == "30.0k USD120 + $120"
    assert _winners(gbp, usd) == ["USD120", "USD120"]
    # No rate between two other currencies either: code order, not the figures.
    assert _winners(gbp, _taxed(120, "CAD")) == ["CAD120", "CAD120"]
    # "" is USD: it ranks ahead of another currency and beside "USD" by amount.
    assert _winners(gbp, _taxed(500, "")) == ["blank500", "blank500"]
    assert _winners(_taxed(500, ""), usd) == ["USD120", "USD120"]
    assert _winners(gbp, _taxed(90, "GBP")) == ["GBP90", "GBP90"]
    assert _winners(usd, _taxed(100, "GBP", 25_000)) == ["GBP100", "GBP100"]


def test_equal_miles_basic_economy_awards_compare_taxes_only_within_one_currency() -> None:
    gbp, usd = _taxed(100, "GBP", basic=True), _taxed(120, "USD", basic=True)
    assert _winners(gbp, usd, basic=True) == ["USD120", "USD120"]


def test_the_readme_says_which_of_two_equal_mile_awards_a_row_shows() -> None:
    readme = Path(__file__).resolve().parents[2] / "README.md"
    assert (
        "Of two awards for the same miles, the lower tax wins only when both taxes are "
        "in one currency. No exchange rate is known, so a US dollar tax comes ahead of "
        "any other, and other currencies go in code order."
    ) in " ".join(readme.read_text(encoding="utf-8").split())


def test_fmt_award_cell_without_cash_omits_cpm_line():
    awards = [_award("Economy", 36_000, tax=164.0, program="VirginAtlantic")]
    cell = _fmt_award_cell(awards, "Economy")
    assert cell == "36.0k VirginAtlantic + $164"


def test_fmt_award_cell_with_cash_appends_cpm_line():
    # 36k miles + $164 tax for $794 cash → (794 - 164) / 36000 * 100 = 1.75¢/mi
    awards = [_award("Economy", 36_000, tax=164.0, program="VirginAtlantic")]
    cell = _fmt_award_cell(awards, "Economy", cash_usd=794.0)
    head, _, cpm_line = cell.partition("\n")
    assert head == "36.0k VirginAtlantic + $164"
    assert "1.8¢/mi" in cpm_line  # rounded one decimal


def test_fmt_award_cell_missing_award_returns_dash_only():
    """No award in this cabin → just '—', no ¢/mi line even if cash is known."""
    awards = [_award("Business", 100_000)]
    assert _fmt_award_cell(awards, "Economy", cash_usd=794.0) == "—"


# ───────────────────────────────── _fmt_stops ──────────────────────────────


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "nonstop"),
        (-1, "nonstop"),  # defensive: never render a negative count
        (1, "1 stop"),
        (2, "2 stops"),
        (3, "3 stops"),
    ],
)
def test_fmt_stops(n: int, expected: str) -> None:
    assert _fmt_stops(n) == expected


# ─────────────────────────────── _fmt_iso_compact ──────────────────────────


def test_fmt_iso_compact_formats_datetime() -> None:
    assert _fmt_iso_compact("2026-08-15T13:53:00") == "Aug15 13:53"
    assert _fmt_iso_compact("2026-08-15T13:53") == "Aug15 13:53"


def test_fmt_iso_compact_passes_through_unparseable() -> None:
    assert _fmt_iso_compact("garbage") == "garbage"


# ─────────────────────── _render_pp_only (behavioral) ───────────────────────


def _award_with_stops(num_connections: int, program: str) -> AwardFlight:
    return AwardFlight(
        provider="PointsPath",
        program=program,
        flight_number="AA100",
        origin="MSY",
        destination="MCO",
        departure="2026-08-15T13:53:00",
        arrival="2026-08-15T17:10:00",
        num_connections=num_connections,
        cabins=[CabinAward(cabin="Economy", miles=25_000, tax_usd=5.6, tax_currency="USD")],
        funding_banks=["Amex", "Chase"],
    )


def _render_to_text(awards: list[AwardFlight], monkeypatch: pytest.MonkeyPatch) -> str:
    """Render the award-availability table to a wide string buffer so column
    truncation doesn't hide content from the assertions."""
    import io

    from rich.console import Console

    import flight_cli.pp.cli as pp_cli

    buf = io.StringIO()
    monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=200))
    _render_pp_only(awards)
    return buf.getvalue()


def test_award_table_shows_stops_indicator(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _render_to_text(
        [_award_with_stops(0, "American Airlines"), _award_with_stops(1, "United")],
        monkeypatch,
    )
    assert "stops" in text  # the column header exists
    assert "nonstop" in text  # the 0-connection award
    assert "1 stop" in text  # the 1-connection award


def test_award_table_does_not_truncate_program_name(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _render_to_text([_award_with_stops(0, "American Airlines")], monkeypatch)
    # Full program name visible (folded, not ellipsized to 'Ameri…').
    assert "American Airlines" in text
    # Compact, unambiguous departure time (not raw '2026-08-15T13:53').
    assert "Aug15 13:53" in text


# ───────── renderer: a cell must be a true statement about its row ─────────


def _ra(
    program: str,
    miles: int,
    tax: float = 6.0,
    *,
    cabin: str = "Economy",
    basic: bool | None = None,
    banks: list[str] | None = None,
) -> AwardFlight:
    return AwardFlight(
        origin="JFK",
        destination="LHR",
        departure="2026-08-15T18:00:00",
        arrival="2026-08-16T06:00:00",
        flight_number="AA100",
        num_connections=0,
        provider="PointsPath",
        program=program,
        miles_to_cash_ratio=0.0125,
        funding_banks=banks or ["Chase"],
        cabins=[
            CabinAward(
                cabin=cabin,
                miles=miles,
                tax_usd=tax,
                tax_currency="USD",
                is_basic_economy=basic,
            ),
        ],
    )


def test_equal_miles_tie_breaks_on_cash_out_of_pocket() -> None:
    """Ranking on miles alone let provider order decide between a 30k + $500
    offer and an identical 30k + $6 one."""
    cell = _fmt_award_cell([_ra("Pricey", 30000, 500.0), _ra("Cheap", 30000, 6.0)], "Economy")
    assert "Cheap" in cell
    assert "$6" in cell


def test_basic_economy_is_not_rendered_as_unrestricted_economy() -> None:
    """A basic-economy award carries different seat, bag and change rights, so
    showing it under the plain Economy heading overstates what is bought."""
    unrestricted = _fmt_award_cell([_ra("Real", 9500)], "Economy")
    assert "(basic)" not in unrestricted

    basic_only = _fmt_award_cell([_ra("American", 9500, basic=True)], "Economy")
    assert "(basic)" in basic_only


def test_unrestricted_award_wins_over_a_cheaper_basic_one() -> None:
    """The cheaper basic fare must not silently displace a real one."""
    cell = _fmt_award_cell([_ra("Cheap", 5000, basic=True), _ra("Real", 9500)], "Economy")
    assert "Real" in cell
    assert "(basic)" not in cell


def test_funding_column_describes_only_the_displayed_award() -> None:
    """Unioning banks across every attached award implied that programs
    funding hidden, costlier offers also funded the winning one."""
    awards = [_ra("Amex", 30000, banks=["Amex"]), _ra("Chase", 40000, banks=["Chase"])]
    assert _fmt_funding(awards, ("Economy",)) == "Amex"


def test_json_return_leg_describes_the_return_slice() -> None:
    """`_serialize_matches` hardcoded slices[0], so the `--json` return leg
    reported the OUTBOUND flight number and route beside the return leg's
    awards, under a label saying "return"."""
    it = Itinerary(
        displayTotal="USD500.00",
        itinerary=ItineraryDetails(
            slices=[
                Slice(
                    flights=["AA100"],
                    departure="2026-08-15T18:00:00",
                    origin=SliceEndpoint(code="JFK"),
                    destination=SliceEndpoint(code="LHR"),
                ),
                Slice(
                    flights=["BA200"],
                    departure="2026-08-22T10:00:00",
                    origin=SliceEndpoint(code="LHR"),
                    destination=SliceEndpoint(code="JFK"),
                ),
            ],
            carriers=[],
        ),
    )
    payload: Any = json.loads(_serialize_matches([MatchedFare(itinerary=it, awards=[])], 1))
    assert payload[0]["flight"] == "BA200"
    assert payload[0]["origin"] == "LHR"
    assert payload[0]["destination"] == "JFK"


def test_non_usd_tax_is_labelled_and_suppresses_cpm() -> None:
    """A EUR tax printed as "$" both misstates the amount and invites adding it
    to a USD fare. ¢/mi nets tax off USD cash, so a foreign tax would subtract
    the wrong magnitude — suppressed rather than converted, since there is no
    rate source and a wrong valuation is worse than a missing one."""
    usd = _fmt_award_cell([_ra("American", 30000, 6.0)], "Economy", 500.0)
    assert "$6" in usd
    assert "¢/mi" in usd

    eur = AwardFlight(
        origin="JFK",
        destination="LHR",
        departure="d",
        arrival="a",
        flight_number="AA100",
        num_connections=0,
        provider="X",
        program="American",
        miles_to_cash_ratio=0.0125,
        funding_banks=["Chase"],
        cabins=[CabinAward(cabin="Economy", miles=30000, tax_usd=180.0, tax_currency="EUR")],
    )
    cell = _fmt_award_cell([eur], "Economy", 500.0)
    assert "180 EUR" in cell
    assert "$" not in cell
    assert "¢/mi" not in cell


def test_a_fare_for_several_slices_gives_an_award_no_cents_per_mile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fare buys every slice and the miles buy one, so their ratio values
    neither. The rows keep their order, and the dearer of two that share a leg
    still drops."""
    import io

    from rich.console import Console

    import flight_cli.pp.cli as pp_cli

    def _fare(price: str, *flights: str) -> MatchedFare:
        slices = [
            Slice(
                flights=[flight],
                departure=f"2026-08-{15 + 7 * i}T18:00:00",
                origin=SliceEndpoint(code="LHR" if i else "JFK"),
                destination=SliceEndpoint(code="JFK" if i else "LHR"),
            )
            for i, flight in enumerate(flights)
        ]
        it = Itinerary(displayTotal=price, itinerary=ItineraryDetails(slices=slices, carriers=[]))
        return MatchedFare(itinerary=it, awards=[_ra("American", 30000, 0.0)])

    def _rows(matches: list[MatchedFare], slice_index: int) -> list[str]:
        buf = io.StringIO()
        monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=200))
        cash = {id(m.itinerary): {"Economy": 900.0} for m in matches}
        pp_cli._render_matches(matches, ("Economy",), slice_index=slice_index, cash_per_cabin=cash)
        return [
            " ".join(line.replace("│", " ").split())
            for line in buf.getvalue().splitlines()
            if "│" in line
        ]

    round_trips = [
        _fare("USD900.00", "BA1", "BA2"),
        _fare("USD950.00", "BA1", "BA4"),
        _fare("USD990.00", "BA3", "BA2"),
    ]
    award = "30.0k American + $0 Chase"
    assert _rows([_fare("USD900.00", "BA1")], 0) == [f"BA1 nonstop USD900.00 {award}", "3.0¢/mi"]
    assert _rows(round_trips, 0) == [
        f"BA1 nonstop USD900.00 {award}",
        f"BA3 nonstop USD990.00 {award}",
    ]
    assert _rows(round_trips, 1) == [
        f"BA2 nonstop USD900.00 {award}",
        f"BA4 nonstop USD950.00 {award}",
    ]


def test_the_readme_says_a_fare_for_several_slices_gets_no_cents_per_mile() -> None:
    readme = " ".join((Path(__file__).resolve().parents[2] / "README.md").read_text().split())
    assert (
        "The cents-per-mile valuation is for a one-way fare. A round-trip or multi-city row "
        "prints none, because its fare covers more than the leg."
    ) in readme


def test_a_multi_city_fare_gives_an_award_no_cents_per_mile_on_any_leg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one-slice fare keeps its line, so its absence on the longer fares is
    the slice count's doing."""
    import io

    from rich.console import Console

    import flight_cli.pp.cli as pp_cli

    for count in (1, 3, 4):
        slices = [
            Slice(flights=[f"BA{leg}"], departure=f"2026-08-{15 + leg}T18:00:00")
            for leg in range(count)
        ]
        it = Itinerary(displayTotal="USD900.00", itinerary=ItineraryDetails(slices=slices))
        match = MatchedFare(itinerary=it, awards=[_ra("American", 30000, 0.0)])
        cash = {id(it): {"Economy": 900.0}}
        for leg in range(count):
            buf = io.StringIO()
            monkeypatch.setattr(pp_cli, "console", Console(file=buf, width=200))
            pp_cli._render_matches([match], ("Economy",), slice_index=leg, cash_per_cabin=cash)
            text = buf.getvalue()
            assert f"BA{leg} " in text
            assert "30.0k American" in text
            assert ("¢/mi" in text) == (count == 1)
