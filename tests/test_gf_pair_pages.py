# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false
"""A one-way search over 2 to 18 airport pairs also reads one page per pair.

Google's page for several airports leaves out itineraries its page for one pair
lists. `test_gf_chunked_search._Google` answers by the airports each request
asks for, so a pair page can hold a row the combined page lacks."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from flight_cli._metro import METRO_MEMBERS
from test_gf_chunked_search import (
    _DEP,
    Page,
    _Google,
    _no_backoff,  # pyright: ignore[reportUnusedImport] - autouse fixture
    _numbers,
    _row,
    _search,
)

if TYPE_CHECKING:
    import pytest

    from flight_cli import _gflight_ids as gfid

_NYC, _LON = METRO_MEMBERS["NYC"], METRO_MEMBERS["LON"]
_PAIRS = [(o, d) for o in _NYC for d in _LON]
_JSON = ("--backend", "gflight", "--fast", "--format", "json", "-n", "200")


def test_an_itinerary_only_its_pair_page_holds_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    def extra(page: Page) -> list[gfid.GFlightWithId]:
        return [_row(999, _DEP, "EWR", "LCY", 90.0)] if page == (("EWR",), ("LCY",)) else []

    result = _search(monkeypatch, _Google(_PAIRS, added=extra), "NYC", "LON", *_JSON)
    assert result.exit_code == 0, result.output
    assert 999 in _numbers(json.loads(result.stdout))
