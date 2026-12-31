"""Idempotent structlog setup. Call `configure(level)` once at CLI startup.

Output goes through structlog.dev.ConsoleRenderer + stderr — readable for
a human running the CLI, structured under the hood so future debugging
glue (binding request IDs, piping to a file) is one line not a rewrite.
Terminal control bytes in an event's text are dropped before rendering.
"""

from __future__ import annotations

import inspect
import logging
import operator
import sys
import threading
from contextlib import suppress
from functools import partial
from itertools import chain
from types import FunctionType
from typing import TYPE_CHECKING, Any, NamedTuple, cast, override

import httpx
import stamina.instrumentation
import structlog

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from stamina.instrumentation import RetryDetails
    from structlog.stdlib import BoundLogger
    from structlog.typing import EventDict, Processor, WrappedLogger

LEVELS: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

# `_gflight_ids` logs through stdlib `logging`, not structlog (its own DIVERGE
# comment says why), and nothing else in the package configures the stdlib
# root. Without the handler below those records reach no handler at all: `-vv`
# prints none of them and a warning escapes only through `logging.lastResort`.
# It attaches to the `flight_cli` logger, never the root, so raising our own
# verbosity does not also switch on every third-party library that logs.
_STDLIB_ROOT = "flight_cli"
_HANDLER_NAME = "flight-cli-stderr"


# Bytes that drive a terminal rather than appear in it, dropped from every line
# this handler writes and from every string `_strip_drivers` hands the structlog
# renderer. Page text reaches these records — a refusal quotes the board it
# could not read — and stderr redirected to a file keeps every byte for whatever
# reads the file next.
#
# Its OWN table, deliberately not the console one: that helper also escapes rich
# markup, which is wrong here. This handler renders no markup, so a record
# mentioning `[bold]` should say `[bold]`, and a backslash added on the way out
# would be a byte the log did not contain. What the two share is only the
# principle, so they share no code.
#
# The whole formatted line, not just the message: the logger NAME goes through
# the format string too, and a record can be emitted on any name.
_DRIVERS = {
    **{c: None for c in range(0x20) if c not in (0x09, 0x0A)},  # C0, keeping tab and newline
    0x7F: None,  # DEL
    **{c: None for c in range(0x80, 0xA0)},  # C1, including the 8-bit CSI
    # `str.splitlines` breaks on these two as it does on `\n`. This handler
    # writes one record per line and a reader splits them back, so a page-derived
    # message carrying one arrives as TWO records — the second of them written by
    # whoever controlled the page. The console has the same pair for the same
    # reason; here the reader IS the point.
    0x2028: None,  # LINE SEPARATOR
    0x2029: None,  # PARAGRAPH SEPARATOR
    # Bidi. These reorder the run they sit in, so a record can be made to read
    # back as something it does not say. All three families are here because
    # they do it by the same algorithm: the marks reach only the neutral
    # characters beside them, a smaller effect of the same kind.
    0x061C: None,  # ARABIC LETTER MARK
    0x200E: None,  # LEFT-TO-RIGHT MARK
    0x200F: None,  # RIGHT-TO-LEFT MARK
    **{c: None for c in range(0x202A, 0x202F)},  # embeddings and overrides
    **{c: None for c in range(0x2066, 0x206A)},  # isolates
    # A lone surrogate has no utf-8 encoding, so one reaching a real stderr does
    # not mangle the record — it DROPS it, and stdlib prints "--- Logging error
    # ---" in its place. The diagnostic is lost exactly when it is needed, and a
    # StringIO accepts them, so no test on a captured stream can see it.
    **{c: None for c in range(0xD800, 0xE000)},
}


# The columns `ConsoleRenderer` renders with `str` rather than `repr`. Its
# `timestamp` column is the fourth, left out because `TimeStamper` overwrites
# that key with a string before this processor runs.
_STR_COLUMNS = frozenset({"event", "logger", "logger_name"})


class _StderrHandler(logging.Handler):
    """Writes to whatever `sys.stderr` is when the record is emitted.

    `logging.StreamHandler(sys.stderr)` captures the stream object at
    construction. This handler outlives one call — `configure()` installs it
    once and re-levels it thereafter — so a pinned stream means every record
    after the first replacement of stderr goes somewhere nobody reads."""

    @override
    def emit(self, record: logging.LogRecord) -> None:
        # stdlib's own contract, and the reason it is this wide: `self.format`
        # runs the caller's `%` interpolation, so a mismatched placeholder in a
        # `log.debug` raises TypeError from HERE. Logging must never be able to
        # end the command it was describing. RecursionError re-raises because
        # swallowing it would loop.
        try:
            sys.stderr.write(self.format(record).translate(_DRIVERS) + "\n")
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 — a log line cannot be allowed to fail a search
            # The recovery is as unfailable as the write it recovers. stdlib's
            # `handleError` writes its own report to `sys.stderr` and guards
            # only `OSError`, so the stream that just refused this record
            # refuses that report too — a CLOSED stream raises `ValueError` and
            # the failure this arm exists to absorb escapes it instead, ending a
            # command over a line that was only describing one. `_LiveStderr`
            # makes the same trade one stream over, for the same reason.
            with suppress(Exception):
                self.handleError(record)


def _strip_drivers(_logger: WrappedLogger, _method_name: str, event_dict: EventDict) -> EventDict:
    """Drop `_DRIVERS` from the event, its keys and every string value.

    `ConsoleRenderer` reprs a string only when it holds a space or a quote, so a
    remote body with an escape sequence in it is written raw at `-vv`. It reprs
    every other value type, which escapes what this drops from strings, except
    in the columns it renders with `str`: the event, `logger` and `logger_name`
    (`_STR_COLUMNS`). A non-string there is turned into its `str` first, so the
    same pass reaches what the renderer would have written raw. Keys are
    stripped before any value is converted: two keys that strip to one name keep
    the later value, and only the value the renderer will print is converted. It
    runs as the last processor before the renderer, so the renderer's own color
    codes are added after it and survive; stripping the stream instead would
    remove them too."""
    merged: EventDict = {raw_key.translate(_DRIVERS): raw for raw_key, raw in event_dict.items()}
    stripped: EventDict = {}
    for key, raw in merged.items():
        value = str(raw) if key in _STR_COLUMNS and not isinstance(raw, str) else raw
        stripped[key] = value.translate(_DRIVERS) if isinstance(value, str) else value
    return stripped


def _stderr_wants_colour() -> bool:
    """Whether to colour stderr, for a stderr that may not be a stream at all.

    `sys.stderr` is None under pythonw, and any program may rebind or close it,
    so asking it directly turns the CLI's own startup into an AttributeError
    before it has run anything. Anything that cannot answer is not a terminal."""
    try:
        return bool(sys.stderr.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _configure_stdlib(lvl: int) -> None:
    """Put a stderr handler on the `flight_cli` stdlib logger at `lvl`.

    Idempotent by handler name, so repeated `configure()` calls re-level the one
    handler instead of stacking duplicates that print each record twice.
    Propagation is deliberately left on: the root has no handler of its own, and
    pytest's `caplog` captures at the root."""
    logger = logging.getLogger(_STDLIB_ROOT)
    logger.setLevel(lvl)
    for existing in logger.handlers:
        if getattr(existing, "name", None) == _HANDLER_NAME:
            existing.setLevel(lvl)
            return
    handler = _StderrHandler()
    handler.name = _HANDLER_NAME
    handler.setLevel(lvl)
    handler.setFormatter(logging.Formatter("%(levelname)-8s [%(name)s] %(message)s"))
    logger.addHandler(handler)


class _LiveStderr:
    """The stream `PrintLogger` writes through: whatever `sys.stderr` is NOW.

    `PrintLogger` takes a file at construction, and `configure` caches the
    bound logger on first use, so passing `sys.stderr` itself pins whichever
    stream carried the first record — and an embedding host that then replaces
    it gets the diagnostic in a closed stream or in stdout, where the
    `--format json` document goes. Both failures are written up under **A
    diagnostic resolves its stream per write** in
    docs/memories/gf_request_budget.md. Resolving per write is
    what `_StderrHandler` does for the stdlib half of this module, for the same
    reason, and a stream that cannot be written to is written nowhere.

    Truthy and left that way deliberately: `PrintLogger.__init__` reads
    `file or stdout`, so a proxy that ever tested false would route the whole
    package's diagnostics into stdout."""

    def write(self, s: str) -> int:
        stream = sys.stderr
        if stream is None:
            return 0
        # A closed stream raises ValueError, a broken one OSError, and
        # `sys.stderr` can be rebound to something that is not a stream at all
        # — `_stderr_wants_colour` below already assumes as much. Broad because
        # that list is open-ended: a re-entered write raises RuntimeError and a
        # `write` of another shape raises TypeError, and either ends the command
        # the log line was only describing. `Exception` is the trade
        # `_StderrHandler.emit` makes one stream over, and it is the trade here.
        with suppress(Exception):
            stream.write(s)
        # What `print` would have written. It discards the count, and asking
        # the stream for its own would re-raise everything just suppressed.
        return len(s)

    def flush(self) -> None:
        stream = sys.stderr
        if stream is None:
            return
        with suppress(Exception):
            stream.flush()


# One proxy for the whole package, not one per logger. structlog keys its write
# lock on the file OBJECT it was handed (`structlog._output.WRITE_LOCKS`), so a
# fresh proxy per factory call gives every module logger a lock of its own and
# they stop excluding each other — two threads then interleave characters of
# two records on the one stream both are writing to. That table is a plain dict
# holding strong references and is never pruned, so a proxy per call is also a
# proxy kept for the life of the process.
_LIVE_STDERR = _LiveStderr()


def _stderr_logger_factory(*_args: object) -> structlog.PrintLogger:
    """A structlog logger writing to whatever `sys.stderr` is per record.

    structlog's default factory writes to STDOUT, which is the stream
    `--format json` writes its document to — a retry warning or a rate-limit
    pause there splices a diagnostic into a machine consumer's input. This
    module's docstring, `configure`'s, and the CLI's `-v` help all say stderr,
    so this is what makes them true.

    Resolved per write rather than captured here, for the same reason the
    stdlib handler resolves it per record: this process replaces `sys.stderr`."""
    # reportArgumentType: `PrintLogger` annotates `file` as `TextIO` but uses
    # only `write`/`flush`, through `print`. Being one fixed stream is the
    # property this proxy exists not to have, so the annotation is the thing
    # ignored rather than a shape we could satisfy.
    return structlog.PrintLogger(file=_LIVE_STDERR)  # pyright: ignore[reportArgumentType]


# The methods a structlog wrapper calls on the logger under it to write a line.
_WRITES = frozenset(
    {"critical", "debug", "err", "error", "exception", "failure"}
    | {"fatal", "info", "log", "msg", "warn", "warning"}
)


def _has_the_methods_of(base: type, logger: object) -> bool:
    """Whether each method a line passes through in stdlib `logging` is stdlib's.

    A host's override may refuse `stacklevel`, or fail on it after a handler wrote
    the line, and its own frame would make the count one short."""
    return isinstance(logger, base) and all(
        inspect.getattr_static(logger, name, None) is inspect.getattr_static(base, name, None)
        for name in (*_WRITES, "_log", "process")
    )


def _as_structlog[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """`function`, run under structlog's module name.

    structlog names a line's caller by stepping over the frames of modules named
    like its own. It reads the name in the function's globals, here a copy, so
    `function` sees no name this module binds later. `__module__` stays this
    module's, for pickle."""
    code = cast("FunctionType", function).__code__
    renamed = FunctionType(code, {**globals(), "__name__": "structlog"})
    renamed.__module__ = __name__
    return cast("Callable[P, R]", renamed)


@_as_structlog
def _count_frames(logger: WrappedLogger, _method: str, line: Any) -> Any:
    """The last processor of a line for stdlib: have its record name the caller.

    stdlib's search for the caller counts frames, so it stops at structlog's
    unless told how many to step over. structlog's own goes by module name, and
    would step over that many too many."""
    while _has_the_methods_of(logging.LoggerAdapter, logger):
        logger = logger.logger
    stops_here = False
    if _has_the_methods_of(logging.Logger, logger):
        with suppress(Exception):  # stdlib writes a line whose caller it cannot find
            stops_here = logger.findCaller(False, 1)[2] == "_count_frames"
    if not stops_here:
        return line
    # This frame and `_process_event` are gone when structlog calls the logger.
    depth, frame = -2, inspect.currentframe()
    while frame and str(frame.f_globals.get("__name__")).startswith("structlog"):
        depth, frame = depth + 1, frame.f_back
    args: tuple[object, ...] = ()
    kwargs: dict[str, Any] = {}
    match line:
        case str() | bytes() | bytearray():
            args = (line,)
        case dict():
            kwargs = cast("dict[str, Any]", line)
        case tuple():
            args, kwargs = cast("tuple[Any, Any]", line)
        case _:
            return line  # structlog refuses it
    return args, {**kwargs, "stacklevel": depth + kwargs.get("stacklevel", 1)}


class _Counted(list[Any]):
    """A host's processors as they are at each line, then `_count_frames`.

    structlog lets a host change its list in place, as `capture_logs` does."""

    def __init__(self, processors: Iterable[Any]) -> None:
        super().__init__([*processors, _count_frames])
        self._processors = processors

    @override
    def __iter__(self) -> Iterator[Any]:
        return chain(self._processors, (_count_frames,))


class _Kept(NamedTuple):
    config: dict[str, Any]
    logger: WrappedLogger
    bound: Any


def _same(config: dict[str, Any], other: dict[str, Any]) -> bool:
    return all(map(operator.is_, config.values(), other.values()))


class _Source:
    """Makes the bound logger behind one module's proxy.

    When structlog is configured to cache loggers, the proxy keeps its own, as
    structlog's does, but only for the configuration it was made under: the
    processors of one may not fit the logger of another."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._kept: _Kept | None = None
        # Reentrant: a host's signal handler or finalizer may log while it is held.
        self._lock = threading.RLock()

    @override
    def __reduce__(self) -> tuple[type[_Source], tuple[str]]:
        return type(self), (self._name,)

    @_as_structlog
    def __call__(self, *_args: object, **_kwargs: object) -> Any:
        # Read once: another thread may configure structlog while a processor runs,
        # and the new factory's logger may not take what the old renderer makes.
        config = structlog.get_config()
        caches = config["cache_logger_on_first_use"]
        kept = self._kept if caches else None
        if kept and _same(kept.config, config):
            return kept.bound
        factory = config["logger_factory"]
        if kept and kept.config["logger_factory"] is factory:
            logger = kept.logger
        else:
            logger = factory(self._name)
        processors = config["processors"]
        if isinstance(logger, (logging.Logger, logging.LoggerAdapter)):
            processors = _Counted(processors)
        context = config["context_class"]({})
        bound = config["wrapper_class"](logger, processors=processors, context=context)
        if caches:
            # Not held above, where a host's factory may wait for a thread that logs.
            # So another thread may have kept a logger since, or configured structlog.
            with self._lock:
                if self._kept and _same(self._kept.config, config):
                    return self._kept.bound
                if _same(structlog.get_config(), config):
                    self._kept = _Kept(config, logger, bound)
        return bound


@_as_structlog
def _log(source: _Source, method: str, /, *args: object, **kwargs: object) -> None:
    """Log one line as structlog would, or drop it.

    `configure()` installs a stream that drops a line it cannot write. A library
    caller never calls it: its lines go to structlog's default, stdout, or through
    a host's own processors and logger, and an error there would come out of the
    request the line was describing. So the guard is around all of it."""
    with suppress(Exception, structlog.DropEvent):
        getattr(source(), method)(*args, **kwargs)


def get_logger(name: str) -> BoundLogger:
    """A module's structlog logger, whose lines are dropped when they cannot be
    logged, whether or not `configure()` ran. It changes no structlog setting.

    Only a line logged on it directly is guarded: `bind` returns structlog's own
    bound logger."""
    source = _Source(name)
    # As the wrapper class, the source answers what is not a line too: a handler a
    # host adds goes to the logger that gets the lines. structlog itself caches
    # nothing, because it would for good, in an attribute that cannot be pickled.
    logger: BoundLogger = structlog.wrap_logger(
        source, wrapper_class=cast("Any", source), cache_logger_on_first_use=False
    )
    # An instance attribute comes before the proxy's `__getattr__`.
    vars(logger).update({method: partial(_log, source, method) for method in _WRITES})
    return logger


def error_text(error: Exception) -> str:
    """`str(error)` for a field of a log line, or the type's name when that fails.

    A line's fields are made before the logger is called, outside its guard."""
    try:
        return str(error)
    except Exception:  # noqa: BLE001 — an exception's own `__str__` may raise anything
        return type(error).__name__


def _retry_logged(details: RetryDetails) -> None:
    """Log a scheduled retry naming its cause by type, and by status for an HTTP
    status error. stamina's default hook logs `repr` of the exception, and
    httpx's status error quotes the request URL, which for Matrix carries the
    API key."""
    caused_by = type(details.caused_by).__name__
    if isinstance(details.caused_by, httpx.HTTPStatusError):
        caused_by = f"{caused_by} {details.caused_by.response.status_code:d}"
    get_logger("flight_cli.retry").warning(
        "retry_scheduled",
        callable=details.name,
        retry_num=details.retry_num,
        wait_for=round(details.wait_for, 2),
        caused_by=caused_by,
    )


def configure(level: str = "warning") -> None:
    """Configure structlog for human-readable stderr output, and give the one
    stdlib-logging module in the package somewhere for its records to go.

    Idempotent: safe to call multiple times (tests + app entry).
    """
    lvl = LEVELS.get(level.lower(), logging.WARNING)
    _configure_stdlib(lvl)
    stamina.instrumentation.set_on_retry_hooks([_retry_logged])
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="%H:%M:%S", utc=False),
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
        _strip_drivers,
        structlog.dev.ConsoleRenderer(colors=_stderr_wants_colour()),
    ]
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(lvl),
        logger_factory=_stderr_logger_factory,
        cache_logger_on_first_use=True,
    )
