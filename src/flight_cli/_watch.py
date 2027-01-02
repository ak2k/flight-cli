"""`flight watch add|list|rm|run`: saved watch specs, and a one-shot price check of each;
`run` sends nothing, saves each priced watch's lowest fare in `watches-seen.json` and
names the change since each watch was last priced, and nothing notifies yet.

The store is `watches.json` in the config directory: `FLIGHT_CLI_CONFIG_DIR` (the
override `_config.py` honors), else `$XDG_CONFIG_HOME/flight-cli`, else
`~/.config/flight-cli`. The path is resolved per call so a moved variable moves it.
`watches-seen.json` sits beside it (mode 0600): for each watch id, the watch it was
priced for and its lowest fare, so a re-used id is not compared with the old watch.
`add` and `rm` hold an exclusive `flock` on that directory while they read, change and
rewrite the store, so two overlapping commands each keep their change (not on Windows).
"""

from __future__ import annotations

import math
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Final, Literal, Self, get_args

import typer
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from ._console_text import CTRL

if TYPE_CHECKING:
    from collections.abc import Generator

Cabin = Literal["economy", "premium", "business", "first"]
CABINS: Final = get_args(Cabin)
_IATA = r"^[A-Z]{3}$"
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _digits(value: float) -> str:
    """`value` with every digit it holds, so a printed ceiling and fare compare as
    the verdict compared them: `:g` keeps six (1221407 reads back as 1221410),
    and a fixed point alone rounds a sub-cent amount."""
    fixed = f"{value:.2f}".removesuffix(".00")
    return fixed if float(fixed) == value else repr(value)


class Watch(BaseModel):
    # Strict: lax parsing would read a stored "yes" as true and "400" as a number.
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    id: int
    origin: str = Field(pattern=_IATA)
    destination: str = Field(pattern=_IATA)
    dep_from: date | None
    dep_to: date | None
    # JSON has no infinity, so an infinite ceiling would be saved as null.
    below: float | None = Field(gt=0, allow_inf_nan=False)
    cabin: Cabin
    award: bool

    @field_validator("dep_from", "dep_to", mode="before")
    @classmethod
    def _day(cls, value: object) -> object:
        """pydantic reads a string of digits as Unix time even in strict JSON
        (`--dep 0` would be 1970-01-01), and strict Python takes no string."""
        if not isinstance(value, str):
            return value
        if not _DAY.fullmatch(value):
            raise ValueError("a date is YYYY-MM-DD")
        return date.fromisoformat(value)

    @model_validator(mode="after")
    def _window(self) -> Self:
        if (self.dep_from is None) != (self.dep_to is None):
            raise ValueError("--from and --to go together")
        if self.dep_from and self.dep_to and self.dep_to < self.dep_from:
            raise ValueError("--to is before --from")
        return self

    def describe(self) -> str:
        when = "any date"
        if self.dep_from and self.dep_to:
            when = f"{self.dep_from}" + (f"..{self.dep_to}" if self.dep_to != self.dep_from else "")
        parts = [f"{self.origin}-{self.destination}", when, self.cabin]
        if self.below is not None:
            parts.append(f"below {_digits(self.below)}")
        return "  ".join([*parts, "award"] if self.award else parts)


class _Seen(BaseModel):
    """The lowest fare a watch's line printed when it was last priced."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    watch: Watch
    amount: float = Field(allow_inf_nan=False)
    currency: str
    day: date


_WATCHES = TypeAdapter(list[Watch])
_SEEN = TypeAdapter(dict[str, _Seen])


def watches_path() -> Path:
    override = os.environ.get("FLIGHT_CLI_CONFIG_DIR")
    if override:
        return Path(override) / "watches.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "flight-cli" / "watches.json"


def seen_path() -> Path:
    return watches_path().with_name("watches-seen.json")


def _write(path: Path, payload: bytes) -> None:
    """A 0600 temp file renamed into place: no reader sees half a file, and no
    moment has the store readable by others. `mkstemp` picks a name no other
    writer holds, so the cleanup only ever removes this call's own file."""
    # 0700 applies only to the leaf this call creates: an existing directory keeps its mode.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            _ = fh.write(payload)
        _ = tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _save(watches: list[Watch]) -> None:
    _write(watches_path(), _WATCHES.dump_json(watches, indent=2))


@contextmanager
def _locked() -> Generator[None]:
    """Serialize read-modify-write cycles: a command that loaded the store before
    another saved would otherwise write back a list without that change. The lock
    sits on the config directory's own descriptor, so no file joins `watches.json`
    there; closing the descriptor releases it."""
    directory = watches_path().parent
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as e:
        raise _fail(f"{directory!s} cannot be created: {e.strerror}", 1) from e
    if sys.platform == "win32":
        yield
        return
    import fcntl  # noqa: PLC0415 - the module does not exist on Windows

    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError as e:
        raise _fail(f"{directory!s} cannot be locked: {e.strerror}", 1) from e
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# The currency and the exception name are remote text, and a reader of stdout takes
# each line as one watch, so the newline CTRL keeps would split a record in two. A
# failure line is one record too: the store path comes from the environment.
_ONE_LINE: Final = {**CTRL, ord("\n"): " "}


def _fail(message: str, code: int) -> typer.Exit:
    """The store path comes from the environment and a key in an unusable store
    from the file, so either can carry characters a terminal acts on."""
    typer.echo(message.translate(_ONE_LINE), err=True)
    return typer.Exit(code)


def _problems(e: ValidationError) -> str:
    """Field names and rules only: pydantic's `input` is the user's raw text,
    which a terminal would act on."""
    return "; ".join(f"{'.'.join(map(str, p['loc'])) or 'watch'}: {p['msg']}" for p in e.errors())


def _load() -> list[Watch]:
    path = watches_path()
    if not path.exists():
        return []
    try:
        return _WATCHES.validate_json(path.read_bytes())
    except (OSError, ValidationError) as e:
        why = _problems(e) if isinstance(e, ValidationError) else e.strerror
        raise _fail(f"{path} is unusable and was left untouched: {why}", 1) from e


def _load_seen() -> dict[str, _Seen]:
    """The fare each watch had when last priced. A file that cannot be read or does
    not validate is no history: the next run that prices a watch replaces it."""
    try:
        return _SEEN.validate_json(seen_path().read_bytes())
    except (OSError, ValidationError):
        return {}


def _remember(fares: dict[str, _Seen]) -> None:
    """Merge `fares` into the file under the lock, so overlapping runs each keep theirs.
    The file is derived state, so a lock or a write that fails is named and `run` goes on."""
    path = seen_path()
    try:
        with _locked():
            merged = {**_load_seen(), **fares}
            _write(path, _SEEN.dump_json(merged, indent=2))
    except OSError as e:
        typer.echo(f"{path} was not saved: {e.strerror}".translate(_ONE_LINE), err=True)
    except typer.Exit:
        # `_locked` has already named the directory and why it refused.
        typer.echo(f"{path} was not saved".translate(_ONE_LINE), err=True)


watch_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Saved route watches; `run` prices each once and names the change since last priced.",
)


@watch_app.command("add")
def watch_add(
    origin: Annotated[str, typer.Argument(help="Origin IATA")],
    destination: Annotated[str, typer.Argument(help="Destination IATA")],
    dep: Annotated[str | None, typer.Option("--dep", help="Departure date YYYY-MM-DD")] = None,
    dep_from: Annotated[str | None, typer.Option("--from", help="Window start; needs --to")] = None,
    dep_to: Annotated[str | None, typer.Option("--to", help="Window end; needs --from")] = None,
    below: Annotated[float | None, typer.Option("--below", help="Price ceiling in USD")] = None,
    cabin: Annotated[str, typer.Option("--cabin", help=f"One of: {', '.join(CABINS)}")] = "economy",
    award: Annotated[bool, typer.Option("--award", help="Watch award space")] = False,
) -> None:
    """Save a watch; no date means any date."""
    if dep is not None and (dep_from is not None or dep_to is not None):
        raise _fail("--dep excludes --from and --to", 2)
    try:
        draft = Watch.model_validate(
            {
                "id": 0,
                "origin": origin.upper(),
                "destination": destination.upper(),
                "dep_from": dep_from if dep is None else dep,
                "dep_to": dep_to if dep is None else dep,
                "below": below,
                "cabin": cabin.lower(),
                "award": award,
            }
        )
    except ValidationError as e:
        raise _fail(_problems(e), 2) from e
    with _locked():
        stored = _load()
        new = draft.model_copy(update={"id": max((w.id for w in stored), default=0) + 1})
        _save([*stored, new])
    typer.echo(f"Added {new.id}: {new.describe()}")


@watch_app.command("list")
def watch_list() -> None:
    """Print the saved watches."""
    stored = _load()
    for w in stored:
        typer.echo(f"{w.id}  {w.describe()}")
    if not stored:
        typer.echo("No watches saved.")


def _window(w: Watch) -> tuple[date, date] | str:
    """The dates `w` is priced over, or why it is skipped."""
    if w.award:
        return "award watches are not polled yet"
    if w.dep_from is None or w.dep_to is None:
        return "a watch with no dates is not polled yet"
    return w.dep_from, w.dep_to


def _poll(w: Watch, last: _Seen | None) -> tuple[str, _Seen | None]:
    """One line for `w`: its lowest priced date now, against its ceiling and the fare
    `last` saw, and that fare to save (none for a skipped, failed or unpriced line)."""
    from .cli import lowest_fare_rows  # noqa: PLC0415 - cli imports this module

    head = f"{w.id}  {w.describe()}"
    window = _window(w)
    if isinstance(window, str):
        return f"{head}: skipped, {window}", None
    start, end = window
    try:
        rows = lowest_fare_rows(w.origin, w.destination, start=start, end=end, cabin=w.cabin)
    except Exception as e:  # noqa: BLE001 - one watch's failure must not hide the others
        return f"{head}: lookup failed, {type(e).__name__}", None
    priced = [
        (r.price, r.departure, r.currency)
        for r in rows
        if r.price is not None and r.departure is not None
    ]
    if not priced:
        return f"{head}: no priced date", None
    price, day, currency = min(priced, key=lambda p: (p[0], p[1]))
    verdict = ""
    if w.below is not None and currency != "USD":
        verdict = ", no verdict: the ceiling is in USD"
    elif w.below is not None:
        verdict = ", under the ceiling" if price < w.below else ", over the ceiling"
    unit = currency or ""
    amount = f"{unit} {_digits(price)}".strip()
    change = ""
    if last is not None and last.watch == w and last.currency == unit and math.isfinite(price):
        if price == last.amount:
            change = ", same as when last priced"
        else:
            before = f"{unit} {_digits(last.amount)}".strip()
            change = f", {'down' if price < last.amount else 'up'} from {before} when last priced"
    fare = _Seen(watch=w, amount=price, currency=unit, day=day) if math.isfinite(price) else None
    return f"{head}: lowest {amount} on {day}{verdict}{change}", fare


@watch_app.command("run")
def watch_run() -> None:
    """Price each saved watch once and print a line each, with the change since last priced.

    The lowest fares are saved in `watches-seen.json`; nothing is sent.
    """
    stored = _load()
    seen = _load_seen() if stored else {}
    fares: dict[str, _Seen] = {}
    if any(not isinstance(_window(w), str) for w in stored):
        # A setting every lookup reads fails here once, with exit 2: inside `_poll`
        # its exit would read as one failed lookup per watch.
        from .cli import (  # noqa: PLC0415 - cli imports this module
            _resolve_impersonate,  # pyright: ignore[reportPrivateUsage] - the lookup's own resolver
            _resolve_rps,  # pyright: ignore[reportPrivateUsage] - the lookup's own resolver
        )

        _resolve_rps(None)
        _resolve_impersonate(None)
    for w in stored:
        line, fare = _poll(w, seen.get(str(w.id)))
        typer.echo(line.translate(_ONE_LINE))
        if fare is not None:
            fares[str(w.id)] = fare
    if fares:
        _remember(fares)
    if not stored:
        typer.echo("No watches saved.")


@watch_app.command("rm")
def watch_rm(watch_id: Annotated[int, typer.Argument(metavar="ID", help="Id from `list`")]) -> None:
    """Delete one saved watch."""
    if not watches_path().parent.is_dir():
        raise _fail(f"no watch with id {watch_id}", 1)
    with _locked():
        stored = _load()
        gone = next((w for w in stored if w.id == watch_id), None)
        if gone is None:
            raise _fail(f"no watch with id {watch_id}", 1)
        _save([w for w in stored if w is not gone])
    typer.echo(f"Removed {watch_id}: {gone.describe()}")
