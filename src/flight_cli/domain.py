"""User-facing search-intent types.

Three frozen pydantic models, discriminated by `kind`, capture every Matrix
search variant we know. Adapters (in wire.py / links.py / fli_bridge.py)
match on the variant to produce backend-specific bytes.

Adding a new search mode = add a new variant + extend each adapter's match
block. Type checker (pyright/mypy) flags every adapter that forgot the
new case via `typing.assert_never`.
"""

from __future__ import annotations

import itertools
import math
import re

# resolves type hints at validation time and needs the symbol present in the
# module's runtime globals, even with `from __future__ import annotations`.
from datetime import date as _date  # noqa: TC003
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

if TYPE_CHECKING:
    from collections.abc import Iterable

# ──────────────────────────────── enums ────────────────────────────────────


class Cabin(StrEnum):
    COACH = "COACH"
    PREMIUM_COACH = "PREMIUM_COACH"
    BUSINESS = "BUSINESS"
    FIRST = "FIRST"


class TimeOfDay(StrEnum):
    """Preferred time-of-day filter. Captured from Matrix's wire format —
    do NOT change the (min, max) tuples without re-verifying via capture.

    Quirk: Early Morning uses zero-padded '00:00', everything else uses
    single-digit hour ('8:00' not '08:00')."""

    EARLY_MORNING = "early_morning"  # before 8:00
    MORNING = "morning"  # 8:00-11:00
    MIDDAY = "midday"  # 11:00-14:00
    AFTERNOON = "afternoon"  # 14:00-17:00
    EVENING = "evening"  # 17:00-21:00
    NIGHT = "night"  # after 21:00


_TIME_RANGE_FOR: dict[TimeOfDay, tuple[str, str]] = {
    TimeOfDay.EARLY_MORNING: ("00:00", "8:00"),
    TimeOfDay.MORNING: ("8:00", "11:00"),
    TimeOfDay.MIDDAY: ("11:00", "14:00"),
    TimeOfDay.AFTERNOON: ("14:00", "17:00"),
    TimeOfDay.EVENING: ("17:00", "21:00"),
    TimeOfDay.NIGHT: ("21:00", "23:59"),
}


_LAST_MINUTE = 23 * 60 + 59


class ClockWindow(BaseModel):
    """A time window to the minute: its first and last minute after midnight,
    both included."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    first: int = Field(ge=0, le=_LAST_MINUTE)
    last: int = Field(ge=0, le=_LAST_MINUTE)

    @model_validator(mode="after")
    def _first_before_last(self) -> ClockWindow:
        if self.first >= self.last:
            raise ValueError("a clock window's first minute must come before its last")
        return self


TimeWindow = TimeOfDay | ClockWindow


def _clock_text(minute: int, *, pad: bool) -> str:
    hours, minutes = divmod(minute, 60)
    return f"{hours:02d}:{minutes:02d}" if pad else f"{hours:d}:{minutes:02d}"


def time_range_for(t: TimeWindow) -> dict[str, str]:
    """Return the wire-format {min,max} dict for a TimeOfDay or a ClockWindow."""
    if isinstance(t, ClockWindow):
        return {"min": _clock_text(t.first, pad=False), "max": _clock_text(t.last, pad=False)}
    lo, hi = _TIME_RANGE_FOR[t]
    return {"min": lo, "max": hi}


def window_label(t: TimeWindow) -> str:
    """How a window reads to the user: a bucket's name, or `09:30-13:45`."""
    if isinstance(t, ClockWindow):
        return f"{_clock_text(t.first, pad=True)}-{_clock_text(t.last, pad=True)}"
    return t.value


def _clock_minutes(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def time_bounds(t: TimeWindow) -> tuple[int, int]:
    """A window's first and last minute after midnight, both included."""
    if isinstance(t, ClockWindow):
        return t.first, t.last
    lo, hi = _TIME_RANGE_FOR[t]
    return _clock_minutes(lo), _clock_minutes(hi)


def covers_one_window(buckets: Iterable[TimeWindow]) -> bool:
    """Whether `buckets` together cover one unbroken clock window. Neighbors
    share a bound ("11:00" ends morning and starts midday), so they join."""
    spans = sorted(time_bounds(b) for b in set(buckets))
    return all(lo <= prev_hi for (_, prev_hi), (lo, _) in itertools.pairwise(spans))


# ──────────────────────────────── shared ───────────────────────────────────


class Pax(BaseModel):
    """Passenger counts. Adults default to 1."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    adults: int = Field(default=1, ge=0, le=9)
    children: int = Field(default=0, ge=0, le=9)
    seniors: int = Field(default=0, ge=0, le=9)
    youth: int = Field(default=0, ge=0, le=9)
    infants_in_seat: int = Field(default=0, ge=0, le=9)
    infants_in_lap: int = Field(default=0, ge=0, le=9)

    @property
    def total(self) -> int:
        return (
            self.adults
            + self.children
            + self.seniors
            + self.youth
            + self.infants_in_seat
            + self.infants_in_lap
        )


class Bags(BaseModel):
    """The bags Google Flights is asked to price a fare with."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    checked: int = Field(default=0, ge=0)
    # Google's filter takes a carry-on as present or absent.
    carry_on: int = Field(default=0, ge=0, le=1)

    @model_validator(mode="after")
    def _asks_for_a_bag(self) -> Bags:
        if not (self.checked or self.carry_on):
            raise ValueError("asks for no bag: give at least one checked or carry-on bag")
        return self


class SearchOptions(BaseModel):
    """Shared search constraints across all modes."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    cabin: Cabin = Cabin.COACH
    pax: Pax = Pax()
    # At most N stops per direction, on every backend; 0 = nonstop only.
    # Matrix is sent `MAXSTOPS N` in each slice's commandLine, because its
    # `maxLegsRelativeToMin` (also sent as N) counts legs beyond the route's
    # own minimum and lets one-stop trips through 0 on a route with no
    # nonstop. None or negative = no limit.
    max_extra_stops: int | None = None
    allow_airport_changes: bool = True
    show_only_available: bool = True
    # SPA URL-state only — does NOT flow to the API request, only to the
    # Matrix deep-link in links._spa_options_block. None = mirror SPA's
    # derived default (-1 when stops constrained, 1 otherwise).
    extra_stops: int | None = None
    page_size: int = 25
    # ISO 4217 code to price in. None leaves the Matrix body without the key, so
    # Matrix prices in its own default, often the origin's currency (GBP from
    # LHR), while Google Flights prices in USD. A search that merges the two or
    # applies a price cap asks Matrix for USD instead.
    currency: str | None = None
    # Whole units of `currency` (USD when None), compared with the printed
    # price, which for a party is the total. Matrix has no input for a cap or
    # for bags: a cap is applied to its answer, and bags keep a search off it.
    max_price: int | None = Field(default=None, ge=1)
    bags: Bags | None = None
    # Google Flights only, and unchecked: no row marks a basic fare.
    exclude_basic: bool = False

    @field_validator("currency")
    @classmethod
    def _validate_currency(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"[A-Z]{3}", v):
            raise ValueError(f"Not a 3-letter ISO 4217 currency code: {v!r}")
        return v


def within_price_cap(
    amount: float | None, currency: str | None, *, cap: int, cap_currency: str
) -> bool:
    """Whether a fare may be shown under a price cap: priced, in the cap's
    currency, at or under it. An unpriced or non-finite fare, or one in another
    currency, cannot be shown to be under the cap."""
    return (
        amount is not None and math.isfinite(amount) and currency == cap_currency and amount <= cap
    )


_IATA_CODE_LEN = 3
_MAX_CAL_LEGS = 2  # calendar/followup support one-way (1) or round-trip (2)


def _iata(v: str) -> str:
    v = v.upper().strip()
    if not (len(v) == _IATA_CODE_LEN and v.isalpha()):
        raise ValueError(f"Not a 3-letter IATA code: {v!r}")
    return v


class Leg(BaseModel):
    """One segment of intent. Origins/destinations support multi-airport,
    each airport once, in the order given.

    Calendar-mode legs leave `date` unset; the calendar window owns dates
    at the search level. Specific-date and followup legs require date."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    origins: tuple[str, ...]
    destinations: tuple[str, ...]
    date: _date | None = None
    is_arrival_date: bool = False
    date_minus: int = Field(default=0, ge=0, le=3)
    date_plus: int = Field(default=0, ge=0, le=3)
    route_language: str | None = None  # 'LH+', 'BA AA', '[F* X F*]'
    extension: str | None = None  # 'MAXCONNECT 5:00', etc.
    # Empty = no preference. Matrix holds these to the departure, or to the
    # arrival on a leg with `is_arrival_date`.
    time_ranges: tuple[TimeWindow, ...] = ()
    # When the leg's last flight lands, local to its airport, beside a
    # departure date. Google Flights only: Matrix bounds one time a slice, so
    # an arrival-date leg carries its arrival window in `time_ranges` instead.
    arrival_ranges: tuple[TimeWindow, ...] = ()

    @field_validator("origins", "destinations")
    @classmethod
    def _validate_airports(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(_iata(c) for c in v))

    @classmethod
    def of(
        cls,
        origin: str | list[str] | tuple[str, ...],
        destination: str | list[str] | tuple[str, ...],
        dt: _date | None = None,
        *,
        is_arrival_date: bool = False,
        date_minus: int = 0,
        date_plus: int = 0,
        route_language: str | None = None,
        extension: str | None = None,
        time_ranges: tuple[TimeWindow, ...] = (),
        arrival_ranges: tuple[TimeWindow, ...] = (),
    ) -> Leg:
        """Convenience constructor — accepts a single IATA or list/tuple."""
        os = (origin,) if isinstance(origin, str) else tuple(origin)
        ds = (destination,) if isinstance(destination, str) else tuple(destination)
        return cls(
            origins=os,
            destinations=ds,
            date=dt,
            is_arrival_date=is_arrival_date,
            date_minus=date_minus,
            date_plus=date_plus,
            route_language=route_language,
            extension=extension,
            time_ranges=time_ranges,
            arrival_ranges=arrival_ranges,
        )


# ───────────────────────────── search variants ─────────────────────────────


class _SearchBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    legs: tuple[Leg, ...]
    options: SearchOptions = Field(default_factory=SearchOptions)


class SpecificDateSearch(_SearchBase):
    """1 leg = one-way. 2 = round-trip. 3+ = multi-city. Each leg has date."""

    kind: Literal["specific"] = "specific"

    @field_validator("legs")
    @classmethod
    def _legs_have_dates(cls, legs: tuple[Leg, ...]) -> tuple[Leg, ...]:
        if not legs:
            raise ValueError("at least one leg required")
        for i, leg in enumerate(legs):
            if leg.date is None:
                raise ValueError(f"SpecificDateSearch.legs[{i}] requires a date")
        return legs


class CalendarWindow(BaseModel):
    """Shared between CalendarSearch and CalendarFollowup."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    start: _date
    end: _date
    duration_min: int = Field(ge=0)
    duration_max: int = Field(ge=0)

    @field_validator("duration_max")
    @classmethod
    def _validate_duration_range(cls, m: int, info: ValidationInfo) -> int:
        d_min: int = info.data.get("duration_min", 0)
        if m < d_min:
            raise ValueError(f"duration_max ({m}) < duration_min ({d_min})")
        return m


class CalendarSearch(_SearchBase):
    """Lowest-fare grid across a date window. 1 leg = one-way calendar,
    2 legs = round-trip calendar. Legs are templates — no per-leg date;
    the calendar window owns dates."""

    kind: Literal["calendar"] = "calendar"
    window: CalendarWindow
    # Marks the combined query of a round trip whose airport pairs are asked
    # beside it. It is not sent to Matrix.
    beside_pairs: bool = False

    @field_validator("legs")
    @classmethod
    def _legs_no_dates(cls, legs: tuple[Leg, ...]) -> tuple[Leg, ...]:
        if not (1 <= len(legs) <= _MAX_CAL_LEGS):
            raise ValueError("calendar search supports 1 or 2 legs")
        for i, leg in enumerate(legs):
            if leg.date is not None:
                raise ValueError(
                    f"CalendarSearch.legs[{i}].date must be None (window owns the dates)"
                )
        return legs


class CalendarFollowup(_SearchBase):
    """Phase-2: itineraries for a date picked from a calendar grid. Legs
    have dates; preserves window context for the API."""

    kind: Literal["followup"] = "followup"
    window: CalendarWindow

    @field_validator("legs")
    @classmethod
    def _legs_have_dates(cls, legs: tuple[Leg, ...]) -> tuple[Leg, ...]:
        if not (1 <= len(legs) <= _MAX_CAL_LEGS):
            raise ValueError("followup search supports 1 or 2 legs")
        for i, leg in enumerate(legs):
            if leg.date is None:
                raise ValueError(f"CalendarFollowup.legs[{i}] requires a date")
        return legs


Search = Annotated[
    SpecificDateSearch | CalendarSearch | CalendarFollowup,
    Field(discriminator="kind"),
]
"""Tagged union of every search variant. Adapters dispatch on `kind` (or via
`match` on the runtime type). Use `TypeAdapter(Search).validate_python(d)`
to round-trip serialized state."""
