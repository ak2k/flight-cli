# pyright: reportPrivateUsage=false
"""`log.configure()` and the one module that logs through stdlib `logging`.

`_gflight_ids` classifies every Google Flights refusal, and its `log.debug` /
`log.warning` lines are the only record of a board it read as empty or a row
block it found in the wrong place. Nothing in the package configures the stdlib
root, so those records reached no handler at all: `-vv` printed none of them and
a warning surfaced only through `logging.lastResort`. What is under test is that
`configure()` gives them somewhere to go, and that it does so WITHOUT turning on
every third-party library that logs.
"""

from __future__ import annotations

import copy
import importlib
import io
import json
import logging
import pickle
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast, override

import anyio
import httpx
import pytest
import structlog

from flight_cli import log as log_mod

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from structlog.typing import EventDict, Processor

_MODULE_LOGGER = "flight_cli._gflight_ids"


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """`configure()` mutates process-wide logging state. Left set, its level
    would silently decide what every later test in the session captures."""
    logger = logging.getLogger("flight_cli")
    level, handlers = logger.level, list(logger.handlers)
    yield
    logger.setLevel(level)
    logger.handlers[:] = handlers


def test_debug_makes_the_module_logger_reachable() -> None:
    """`-vv` maps to this call. Before it, the module's debug lines were
    unreachable no matter what the user asked for."""
    log_mod.configure("debug")
    assert logging.getLogger(_MODULE_LOGGER).isEnabledFor(logging.DEBUG)


def test_the_default_level_leaves_debug_off() -> None:
    log_mod.configure()
    assert not logging.getLogger(_MODULE_LOGGER).isEnabledFor(logging.DEBUG)
    assert logging.getLogger(_MODULE_LOGGER).isEnabledFor(logging.WARNING)


def test_the_handler_is_scoped_to_this_package() -> None:
    """Raising our own verbosity must not switch on httpx, urllib3 and curl_cffi
    — which is what setting the level on the root logger would do."""
    log_mod.configure("debug")
    assert logging.getLogger().handlers == [] or all(
        getattr(h, "name", None) != log_mod._HANDLER_NAME for h in logging.getLogger().handlers
    )
    assert not logging.getLogger("httpx").isEnabledFor(logging.DEBUG)


def test_repeated_configuration_does_not_stack_handlers() -> None:
    """The CLI entrypoint calls this once, tests call it many times; a duplicate
    handler prints every record twice."""
    for _ in range(3):
        log_mod.configure("info")
    ours = [
        h
        for h in logging.getLogger("flight_cli").handlers
        if getattr(h, "name", None) == log_mod._HANDLER_NAME
    ]
    assert len(ours) == 1
    assert ours[0].level == logging.INFO


def test_a_module_record_reaches_the_handler(capsys: pytest.CaptureFixture[str]) -> None:
    """The whole point, end to end: a debug line written by the transport
    module comes out on stderr."""
    log_mod.configure("debug")
    logging.getLogger(_MODULE_LOGGER).debug("ds:1 carried no row block at %s", [2, 3])
    assert "ds:1 carried no row block at [2, 3]" in capsys.readouterr().err


def test_a_record_carrying_terminal_control_bytes_reaches_the_stream_without_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Page text reaches these records, so remote bytes reach this stream.

    A refusal names the board it could not read, and the classifier quotes what
    it found. Today every such call spells the payload with `%r`, which is why
    nothing has escaped — but that is a habit held at each call site, and one
    `%s` written later undoes it silently. Pinned at the handler instead, where
    it holds for calls nobody has written yet.

    The C1 byte matters as much as the ESC: a single 0x9b IS a control sequence
    introducer on a terminal that reads eight-bit sequences, and it survives
    every rule written about `\x1b[`."""
    log_mod.configure("debug")
    logging.getLogger(_MODULE_LOGGER).debug("ds:1 refused: %s", "\x1b[2Jcleared\x9b31mred\x07bell")
    err = capsys.readouterr().err
    assert "cleared" in err and "red" in err and "bell" in err, err
    for driver in ("\x1b", "\x9b", "\x07"):
        assert driver not in err, f"{driver!r} reached the terminal: {err!r}"


def test_structlog_records_go_to_stderr_so_json_stdout_stays_parseable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """structlog's default factory writes to STDOUT, which is where
    `--format json` puts its document.

    A retry warning or a rate-limit pause therefore landed in the middle of a
    machine consumer's input — not corrupting a table a human reads, but
    breaking `json.load` for the one output format that promises to be
    parseable. Every docstring in this package says these go to stderr."""
    log_mod.configure("warning")
    structlog.get_logger().warning("gflight throttled", backoff=1.5)
    print(json.dumps({"solutions": []}))  # the JSON document the CLI writes to stdout

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"solutions": []}, captured.out
    assert "gflight throttled" in captured.err, captured.err


def test_a_cached_structlog_logger_writes_to_the_stderr_of_the_moment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`configure()` caches each logger on first use, so a factory that hands
    over `sys.stderr` itself pins whichever stream was installed when the first
    record was emitted.

    A host's own logger outlives any one call. A host that replaces and closes
    the stream it started with then gets `ValueError: I/O operation on closed
    file` out of its next log line, which is the one thing this module's stdlib
    half already refuses to do."""
    from flight_cli import _http

    for logger in (structlog.get_logger("host"), _http.log):
        first = io.StringIO()
        monkeypatch.setattr(sys, "stderr", first)
        log_mod.configure("warning")
        logger.warning("the record that caches the logger")
        assert "the record that caches the logger" in first.getvalue()

        second = io.StringIO()
        monkeypatch.setattr(sys, "stderr", second)
        first.close()
        logger.warning("the record after the stream was replaced")
        assert "the record after the stream was replaced" in second.getvalue()


def test_a_record_with_no_stderr_to_reach_never_falls_back_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`sys.stderr` is None under pythonw and under any host that took it away.
    structlog's `PrintLogger` reads `file or stdout`, so a None stream there
    does not silence the record — it moves it to STDOUT, which is where
    `--format json` writes its document. A diagnostic is worth less than a
    parseable answer, so a record with no stream goes nowhere."""
    monkeypatch.setattr(sys, "stderr", None)
    log_mod.configure("warning")
    structlog.get_logger("flight_cli.nowhere").warning("a diagnostic with nowhere to go")
    print(json.dumps({"solutions": []}))  # the JSON document the CLI writes to stdout

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"solutions": []}, captured.out


def test_a_record_survives_a_real_stream_whatever_the_page_put_in_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On a REAL utf-8 stream, not the StringIO a captured one hands back.

    The difference decides the test. A StringIO accepts a lone surrogate
    silently; an encoding stream raises, stdlib swallows it and prints
    "--- Logging error ---" instead, and the whole record is gone — the
    diagnostic lost precisely when a page has drifted far enough to produce
    one. A line separator is the other half: this handler writes one record per
    line, so a message carrying one arrives at a reader as two records, the
    second written by whoever controlled the page."""
    path = tmp_path / "err.log"
    with path.open("w", encoding="utf-8") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        log_mod.configure("debug")
        logging.getLogger(_MODULE_LOGGER).debug(
            "ds:1 refused: %s",
            "head\u2028forged\u2029split\ud800\u202ereversed\u2069tail\u200fmarked\u061cend",
        )
    written = path.read_text(encoding="utf-8")

    assert "--- Logging error ---" not in written, written
    for readable in ("head", "forged", "split", "reversed", "tail", "marked", "end"):
        assert readable in written, written
    for hostile in ("\u2028", "\u2029", "\ud800", "\u202e", "\u2069", "\u200f", "\u061c"):
        assert hostile not in written, f"{hostile!r} reached the stream: {written!r}"
    assert written.count("\n") == 1, f"one record must be one line: {written!r}"


def test_the_handler_keeps_the_whitespace_a_log_line_is_made_of(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Stripping is for bytes that drive a terminal, not for layout. A tab
    inside a quoted payload is content, and the newline the handler itself adds
    is what makes a line a line."""
    log_mod.configure("debug")
    logging.getLogger(_MODULE_LOGGER).debug("a\tb")
    err = capsys.readouterr().err
    assert "a\tb" in err, err
    assert err.endswith("\n")


def _record(msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord(_MODULE_LOGGER, logging.DEBUG, __file__, 1, msg, args, None)


def test_a_bad_format_string_does_not_kill_the_command() -> None:
    """`Handler.format` runs the caller's own `%` interpolation, so a mismatched
    placeholder raises from inside emit. Logging describes the work; it must
    never be able to end it.

    Driven at the handler rather than through the logger tree on purpose:
    pytest installs its own capture handler that deliberately RE-RAISES
    formatting errors, so a logger-level call would fail on pytest's handler
    and prove nothing about ours."""
    handler = log_mod._StderrHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.handle(_record("served %d rows", "not-an-int"))  # must not raise


def test_a_missing_stderr_does_not_kill_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """`sys.stderr` is None under pythonw and can be replaced by anything at
    all mid-run. A log line is not worth a crash.

    `configure()` is called too, not just the handler: it asks stderr whether it
    is a terminal to decide on colour, so the CLI's very first line of work
    raised an AttributeError before anything had a chance to log."""
    log_mod.configure()
    handler = log_mod._StderrHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(sys, "stderr", None)
    log_mod.configure()  # must not raise
    handler.handle(_record("a warning nobody can read"))  # must not raise


@pytest.mark.parametrize(
    "stderr",
    [
        pytest.param(None, id="pythonw-has-no-stderr"),
        pytest.param(object(), id="something-that-is-not-a-stream"),
    ],
)
def test_configure_survives_a_stderr_that_cannot_say_whether_it_is_a_tty(
    monkeypatch: pytest.MonkeyPatch, stderr: object
) -> None:
    """Colour is a presentation choice. Nothing about it is worth ending the
    command on, so anything that cannot answer is simply not a terminal."""
    monkeypatch.setattr(sys, "stderr", stderr)
    log_mod.configure("debug")
    assert log_mod._stderr_wants_colour() is False


def test_a_recursion_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one exception stdlib re-raises: swallowing it would loop, because
    `handleError` writes to the same stream that just overflowed.

    `raiseExceptions` is turned off first, so the guard is the only thing that
    can produce this. Left on — pytest's default — `handleError` re-raises from
    the fake stream itself and the test passes with the guard deleted."""

    class _Recursing:
        def write(self, _s: str) -> int:
            raise RecursionError

    handler = log_mod._StderrHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(sys, "stderr", _Recursing())
    monkeypatch.setattr(logging, "raiseExceptions", False)
    with pytest.raises(RecursionError):
        handler.handle(_record("boom"))


def test_every_module_logger_writes_under_one_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """structlog keys its write lock on the FILE OBJECT it was handed, so which
    proxy the factory returns decides whether the package's loggers exclude each
    other at all.

    One proxy per logger is one lock per logger, which is no mutual exclusion:
    two threads writing at once then interleave characters of two records on the
    stream both are writing to, and a record can be lost outright. The table is
    a plain dict that is never pruned, so a proxy per call is also a proxy kept
    for as long as the process runs."""
    from structlog._output import WRITE_LOCKS

    monkeypatch.setattr(sys, "stderr", io.StringIO())
    log_mod.configure("warning")
    WRITE_LOCKS.clear()
    structlog.get_logger("flight_cli.one").warning("a record from one module")
    structlog.get_logger("flight_cli.two").warning("a record from another")

    assert len({id(lock) for lock in WRITE_LOCKS.values()}) == 1, WRITE_LOCKS


def test_a_stderr_that_raises_anything_at_all_costs_only_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A log line is not worth ending the command it was describing, and the
    ways a stream can refuse one are not a list anybody here can close.

    A closed stream raises `ValueError` and a broken one `OSError`, but a
    re-entered write raises `RuntimeError` — what CPython says when a buffered
    writer is re-entered — and a `write` of another shape raises `TypeError`.
    Enumerating three of those and letting the rest through means the command
    ends on the diagnostic rather than on the failure it was reporting, which is
    the opposite of the trade this proxy exists to make."""

    class _Reentered:
        def write(self, _s: str) -> int:
            raise RuntimeError("reentrant call inside <_io.BufferedWriter name='<stderr>'>")

        def flush(self) -> None:
            raise TypeError("flush() takes no arguments")

    monkeypatch.setattr(sys, "stderr", _Reentered())
    proxy = log_mod._LiveStderr()
    # Returned and not raised: what `print` would have written, which it discards.
    assert proxy.write("a record nobody will read") == len("a record nobody will read")
    assert proxy.flush() is None


def test_a_closed_stderr_costs_only_the_record_and_not_the_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The recovery has to be as unfailable as the write it recovers.

    stdlib's `handleError` writes its own report to `sys.stderr` and guards only
    `OSError`, so the stream that just refused a record refuses that report too —
    and a CLOSED stream raises `ValueError`, which is not an `OSError`. The
    failure the handler's broad arm exists to absorb then escapes through the
    recovery instead, and a round trip that WAS served is destroyed by the
    partial-refusal warning describing it.

    `raiseExceptions` stays True — pytest's default and CPython's — because it
    is the switch that makes `handleError` write at all: turned off, the arm
    under test is never reached and the record is dropped either way.

    Driven through `logging.getLogger` rather than the handler alone, because
    the caller this protects is `_gflight_ids`, which logs that way."""
    closed = (tmp_path / "stderr.txt").open("w")
    closed.close()
    assert closed.closed

    log_mod.configure("warning")
    monkeypatch.setattr(logging, "raiseExceptions", True)
    monkeypatch.setattr(sys, "stderr", closed)

    # Returns rather than raising: the caller is a search that already has rows.
    logging.getLogger(_MODULE_LOGGER).warning("%d of %d return boards unavailable", 1, 3)


class _BrokenStdout(io.StringIO):
    """A stdout that is a pipe with no reader, keeping what it was asked to write."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = ""

    @override
    def write(self, s: str) -> int:
        self.refused += s
        raise BrokenPipeError(32, "Broken pipe")


def test_a_request_is_answered_when_no_cache_line_can_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A library caller never runs `configure()`, so every line goes to
    structlog's default, stdout. Each cache line is attempted and dropped."""
    from flight_cli import _http

    good: dict[str, Any] = {"solutionList": {"solutions": []}}
    bad: dict[str, Any] = {"error": {"message": "no"}}

    def refuse(*_args: object, **_kwargs: object) -> None:
        message = "the store is locked"
        raise OSError(message)

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=bad if request.url.path == "/bad" else good)

    async def ask() -> list[dict[str, Any]]:
        t = _http.HttpTransport(cache_dir=tmp_path, rps=1000.0)
        t._client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        async with t:
            answers = [await t.post_json("https://example.test/bad", {"q": 1})]
            answers.append(await t.post_json("https://example.test/good", {"q": 1}))
            answers.append(await t.post_json("https://example.test/good", {"q": 1}))  # a hit
            for name in ("get", "set", "delete"):
                monkeypatch.setattr(t._cache, name, refuse)
            answers.append(await t.post_json("https://example.test/good", {"q": 2}))
            await t.forget_post("https://example.test/good", {"q": 2})
        return answers

    stdout = _BrokenStdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    try:
        got: object = anyio.run(ask)
    except Exception as e:
        got = type(e).__name__
    assert got == [bad, good, good, good]
    for event in (
        "cache_skip_error_body",
        "cache_hit",
        "cache_read_failed",
        "cache_write_failed",
        "cache_forget_failed",
    ):
        assert event in stdout.refused


def test_every_module_logger_drops_a_line_it_cannot_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = (
        "_doctor",
        "_http",
        "client",
        "pp.client",
        "pp.match",
        "providers.pointspath.provider",
        "providers.registry",
        "providers.seats_aero.client",
        "providers.seats_aero.provider",
    )
    # Bracketed, so `client` is not read out of the line of `pp.client`.
    loggers = {f"<{n}>": importlib.import_module(f"flight_cli.{n}").log for n in names}
    stdout = _BrokenStdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    raised: list[str] = []
    for line, logger in loggers.items():
        try:
            logger.warning(line)
        except OSError:
            raised.append(line)
    # The retry hook outlives a host's `structlog.reset_defaults()`.
    retry = SimpleNamespace(caused_by=ValueError(), name="send", retry_num=1, wait_for=0.1)
    try:
        log_mod._retry_logged(cast("Any", retry))
    except OSError:
        raised.append("retry")
    assert raised == []
    assert all(line in stdout.refused for line in (*loggers, "retry_scheduled"))


def test_a_hosts_stdlib_logging_keeps_its_names_and_loses_only_the_failed_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host that routes structlog into stdlib logging: its processors still
    read the real logger, its records still name the caller, and a handler that
    raises costs the line, never the call."""
    from flight_cli import _http

    seen: list[tuple[str, str]] = []

    class _Refusing(logging.Handler):
        @override
        def emit(self, record: logging.LogRecord) -> None:
            seen.append((record.getMessage(), record.funcName))
            raise OSError(28, "No space left on device")

    # `LoggerFactory()` sets the process's logger class; a new logger takes it.
    monkeypatch.setattr(logging, "_loggerClass", logging.getLoggerClass())
    monkeypatch.delitem(logging.Logger.manager.loggerDict, "flight_cli._http", raising=False)
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.KeyValueRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
    )
    logger = logging.getLogger("flight_cli._http")
    handler = _Refusing()
    logger.addHandler(handler)
    raised = ""
    try:
        _http.log.warning("host_line")
    except OSError as e:
        raised = type(e).__name__
    finally:
        logger.removeHandler(handler)
    assert raised == ""
    assert [name for _, name in seen] == [
        "test_a_hosts_stdlib_logging_keeps_its_names_and_loses_only_the_failed_line"
    ]
    assert "logger='flight_cli._http'" in seen[0][0]


def test_a_copied_module_logger_still_drops_a_line_it_cannot_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flight_cli import _http

    unpickled = pickle.loads(pickle.dumps(_http.log))  # noqa: S301 — the test's own bytes
    stdout = _BrokenStdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    for line, logger in {"deep": copy.deepcopy(_http.log), "unpickled": unpickled}.items():
        logger.warning(line)
        assert line in stdout.refused


def _answers(cache_dir: Path) -> object:
    """What one request sent twice and then forgotten is answered, or the name of
    what it raised."""
    from flight_cli import _http

    async def ask() -> list[dict[str, Any]]:
        t = _http.HttpTransport(cache_dir=cache_dir, rps=1000.0)
        t._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"n": 1}))
        )
        async with t:
            answers = [await t.post_json("https://example.test/g", {"q": 1}) for _ in range(2)]
            await t.forget_post("https://example.test/g", {"q": 1})
            return answers

    try:
        return anyio.run(ask)
    except (Exception, structlog.DropEvent) as e:
        return type(e).__name__


def test_a_request_is_answered_when_a_hosts_renderer_refuses_the_unopenable_cache_line(
    tmp_path: Path,
) -> None:
    refused: list[str] = []

    def render(_logger: object, _method: str, event_dict: EventDict) -> str:
        refused.append(event_dict["event"])
        message = "surrogates not allowed"
        raise ValueError(message)

    root = tmp_path / "root-is-a-file"
    root.write_text("")
    structlog.configure(processors=[render])
    assert _answers(root) == [{"n": 1}, {"n": 1}]
    assert refused == ["cache_open_failed"]


def test_a_request_is_answered_when_a_hosts_logger_factory_fails(tmp_path: Path) -> None:
    """`filter_by_level` reads the logger before the line is written."""
    asked: list[object] = []

    def factory(*args: object) -> logging.Logger:
        asked.extend(args)
        raise FileNotFoundError(2, "No such file or directory", "gone/app.log")

    structlog.configure(
        processors=[structlog.stdlib.filter_by_level, structlog.processors.KeyValueRenderer()],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=factory,
    )
    assert _answers(tmp_path) == [{"n": 1}, {"n": 1}]
    assert "flight_cli._http" in asked


def _route_to(logger: object, *processors: Processor) -> None:
    """Configure structlog as a host whose lines all go to `logger`."""
    structlog.configure(
        processors=processors or [structlog.processors.KeyValueRenderer()],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=lambda *_args: logger,
    )


class _Keeping(logging.StreamHandler[io.StringIO]):
    """Keeps each record and each line. `emit` stays stdlib's, because a formatter
    that walks the stack would name an override of it as the caller."""

    def __init__(self) -> None:
        super().__init__(io.StringIO())
        self.records: list[logging.LogRecord] = []

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        self.records.append(record)
        return True

    @property
    def lines(self) -> list[str]:
        return self.stream.getvalue().splitlines()


def test_a_hosts_logger_that_takes_no_stacklevel_gets_each_line_once() -> None:
    from flight_cli import _http

    class _NarrowLog(logging.Logger):
        @override
        def _log(self, level: int, msg: object, args: Any, extra: Any = None) -> None:  # pyright: ignore[reportIncompatibleMethodOverride] - the narrowness under test
            super()._log(level, msg, args, extra=extra)

    class _NarrowWarning(logging.Logger):
        @override
        def warning(self, msg: object, *args: object) -> None:  # pyright: ignore[reportIncompatibleMethodOverride] - the narrowness under test
            super().warning(msg, *args)

    for narrow in (_NarrowLog, _NarrowWarning):
        logger, handler = narrow("host"), _Keeping()
        logger.addHandler(handler)
        _route_to(logger)
        _http.log.warning("host_line")
        assert handler.lines == ["event='host_line'"], narrow


def test_a_used_module_logger_writes_through_a_second_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`configure()` asks structlog to cache a logger on first use. Processors
    kept from it would hand this factory a string, and it writes only bytes."""
    from flight_cli import _http

    def to_bytes(event_dict: object, **_options: object) -> bytes:
        return json.dumps(event_dict).encode()

    monkeypatch.setattr(sys, "stderr", io.StringIO())
    log_mod.configure()
    _http.log.warning("the line that caches the logger")
    written = io.BytesIO()
    structlog.configure(
        processors=[structlog.processors.JSONRenderer(to_bytes)],
        logger_factory=structlog.BytesLoggerFactory(written),
    )
    _http.log.warning("second")
    assert written.getvalue() == b'{"event": "second"}\n'


def test_a_hosts_records_name_the_function_that_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whichever way the host's logger finds its caller, and through an adapter."""
    from flight_cli import _http

    monkeypatch.setattr(logging, "_loggerClass", logging.getLoggerClass())
    structlog.stdlib.LoggerFactory()  # makes structlog's logger class the process's

    class _ByModule(logging.Logger):
        """A host's own search: past the logging modules, then `stacklevel` more."""

        @override
        def findCaller(
            self, stack_info: bool = False, stacklevel: int = 1
        ) -> tuple[str, int, str, str | None]:
            frame = sys._getframe(1)
            while frame.f_back and frame.f_globals["__name__"].startswith(("logging", "structlog")):
                frame = frame.f_back
            for _ in range(stacklevel - 1):
                frame = frame.f_back or frame
            return frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name, None

    named: dict[str, str] = {}
    for cls in (logging.Logger, logging.getLoggerClass(), _ByModule):
        logger, handler = cls("host"), _Keeping()
        logger.addHandler(handler)
        for real in (logger, logging.LoggerAdapter(logging.LoggerAdapter(logger))):
            _route_to(real)
            _http.log.warning("host_line")
            named[f"{cls.__name__} {type(real).__name__}"] = handler.records[-1].funcName
    here = "test_a_hosts_records_name_the_function_that_logged"
    assert named == dict.fromkeys(named, here)
    assert len(named) == 6


def test_a_hosts_own_wrapper_of_the_stdlib_caller_search_names_the_function_that_logged() -> None:
    from flight_cli import _http

    class _Shortening(logging.Logger):
        @override
        def findCaller(
            self, stack_info: bool = False, stacklevel: int = 1
        ) -> tuple[str, int, str, str | None]:
            # One more, for this frame.
            path, line, name, stack = super().findCaller(stack_info, stacklevel + 1)
            return path.rpartition("/")[2], line, name, stack

    logger, handler = _Shortening("host"), _Keeping()
    logger.addHandler(handler)
    _route_to(logger)
    _http.log.warning("host_line")
    assert [(record.pathname, record.funcName) for record in handler.records] == [
        (
            "test_log_configure.py",
            "test_a_hosts_own_wrapper_of_the_stdlib_caller_search_names_the_function_that_logged",
        )
    ]


def test_a_host_that_finds_no_caller_still_gets_the_line() -> None:
    """stdlib writes a record whose caller `findCaller` refused to name."""
    from flight_cli import _http

    class _NoCaller(logging.Logger):
        @override
        def findCaller(self, stack_info: bool = False, stacklevel: int = 1) -> Any:
            message = "call stack is not deep enough"
            raise ValueError(message)

    logger, handler = _NoCaller("host"), _Keeping()
    logger.addHandler(handler)
    _route_to(logger)
    _http.log.warning("host_line")
    assert handler.lines == ["event='host_line'"]


def test_a_hosts_formatter_names_the_function_that_logged() -> None:
    """`CallsiteParameterAdder` walks the stack from inside the handler."""
    from flight_cli import _http

    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    callsite = structlog.processors.CallsiteParameter
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.processors.CallsiteParameterAdder([callsite.FUNC_NAME, callsite.MODULE]),
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.KeyValueRenderer(key_order=["func_name", "module"]),
            ]
        )
    )
    _route_to(logger, structlog.stdlib.ProcessorFormatter.wrap_for_formatter)
    _http.log.warning("host_line")
    assert handler.lines == [
        "func_name='test_a_hosts_formatter_names_the_function_that_logged'"
        " module='test_log_configure' event='host_line'"
    ]


def test_a_hosts_record_carries_the_hosts_own_logger() -> None:
    """A log server that unpickles the record may not have this package."""
    from flight_cli import _http

    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    _route_to(logger, structlog.stdlib.ProcessorFormatter.wrap_for_formatter)
    _http.log.warning("host_line")
    assert [vars(record)["_logger"] for record in handler.records] == [logger]


def test_a_request_is_answered_when_a_hosts_code_fails_on_a_cache_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever part of a host's configuration fails: a processor that writes to
    the broken stdout, a renderer, or a wrapper that drops a line too early."""

    def tee(_logger: object, _method: str, event_dict: EventDict) -> EventDict:
        sys.stdout.write(event_dict["event"])
        return event_dict

    def refuse(_logger: object, _method: str, _event_dict: EventDict) -> str:
        message = "surrogates not allowed"
        raise ValueError(message)

    class _Dropping(structlog.BoundLogger):
        def debug(self, event: str, **kw: Any) -> None:
            self._process_event("debug", event, kw)

    def drop(_logger: object, _method: str, _event_dict: EventDict) -> str:
        raise structlog.DropEvent

    stdout = _BrokenStdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    got: dict[str, object] = {}
    for processor, wrapper in (
        (tee, structlog.BoundLogger),
        (refuse, structlog.BoundLogger),
        (drop, _Dropping),
    ):
        structlog.configure(processors=[processor], wrapper_class=wrapper)
        got[processor.__name__] = _answers(tmp_path / processor.__name__)
    assert got == {name: [{"n": 1}, {"n": 1}] for name in ("tee", "refuse", "drop")}
    assert stdout.refused == "cache_hit"


def test_a_request_is_answered_when_a_hosts_wrapper_reads_a_logger_that_cannot_be_made(
    tmp_path: Path,
) -> None:
    class _Named(structlog.stdlib.BoundLogger):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._context["logger"] = self.name

    def factory(*_args: object) -> logging.Logger:
        raise FileNotFoundError(2, "No such file or directory", "gone/app.log")

    root = tmp_path / "root-is-a-file"
    root.write_text("")
    structlog.configure(wrapper_class=_Named, logger_factory=factory)
    assert _answers(root) == [{"n": 1}, {"n": 1}]


def test_a_line_in_flight_is_written_by_the_configuration_it_began_under() -> None:
    """Another thread turns the host's log from text to bytes while a processor
    runs. The new factory's logger would refuse the text."""
    from flight_cli import _http

    text, raw = io.StringIO(), io.BytesIO()

    def to_bytes(event_dict: object, **_options: object) -> bytes:
        return json.dumps(event_dict).encode()

    def reconfigure() -> None:
        structlog.configure(
            processors=[structlog.processors.JSONRenderer(to_bytes)],
            logger_factory=structlog.BytesLoggerFactory(raw),
        )

    def interrupted(_logger: object, _method: str, event_dict: EventDict) -> EventDict:
        other = threading.Thread(target=reconfigure)
        other.start()
        other.join()
        return event_dict

    structlog.configure(
        processors=[interrupted, structlog.processors.KeyValueRenderer()],
        logger_factory=structlog.PrintLoggerFactory(text),
    )
    _http.log.warning("in_flight")
    _http.log.warning("next")
    assert (text.getvalue(), raw.getvalue()) == ("event='in_flight'\n", b'{"event": "next"}\n')


def test_a_hosts_processors_read_the_hosts_own_logger(tmp_path: Path) -> None:
    """A host that routes by logger looks each one up in its own table."""
    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    routes = {logger: "matrix"}

    def route(real: logging.Logger, _method: str, event_dict: EventDict) -> EventDict:
        return {"event": event_dict["event"], "route": routes[real]}

    _route_to(logger, route, structlog.processors.KeyValueRenderer())
    assert _answers(tmp_path) == [{"n": 1}, {"n": 1}]
    assert handler.lines == ["event='cache_hit' route='matrix'"]


def test_a_hosts_factory_makes_one_logger_for_each_line_or_one_when_it_caches() -> None:
    """A factory may add a handler or open a file each time it is called, as
    structlog calls it: for each line, or once when the host asks for a cache."""
    from flight_cli import _http

    made: list[object] = []
    handler = _Keeping()

    def factory(*args: object) -> logging.Logger:
        made.append(args)
        logger = logging.Logger("host")
        logger.addHandler(handler)
        return logger

    counts: dict[bool, int] = {}
    for caches in (False, True):
        made.clear()
        for renderer in (
            structlog.processors.KeyValueRenderer(),
            structlog.processors.JSONRenderer(),
        ):
            structlog.configure(
                processors=[
                    structlog.stdlib.filter_by_level,
                    structlog.stdlib.add_logger_name,
                    renderer,
                ],
                wrapper_class=structlog.stdlib.BoundLogger,
                logger_factory=factory,
                cache_logger_on_first_use=caches,
            )
            _http.log.warning("host_line")
        counts[caches] = len(made)
    assert counts == {False: 2, True: 1}
    assert made == [("flight_cli._http",)]
    assert handler.lines == ["event='host_line' logger='host'", _JSON_LINE] * 2


_JSON_LINE = '{"event": "host_line", "logger": "host"}'


def test_a_handler_that_fails_after_another_wrote_the_line_repeats_no_line() -> None:
    """The error names `stacklevel`, as a logger that refuses the keyword would."""
    from flight_cli import _http

    class _Forwarding(logging.Handler):
        @override
        def emit(self, record: logging.LogRecord) -> None:
            def sink(message: str) -> None: ...

            cast("Any", sink)(record.getMessage(), stacklevel=2)

    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    logger.addHandler(_Forwarding())
    _route_to(logger)
    _http.log.warning("host_line")
    assert [(record.getMessage(), record.funcName) for record in handler.records] == [
        (
            "event='host_line'",
            "test_a_handler_that_fails_after_another_wrote_the_line_repeats_no_line",
        )
    ]


def test_a_hosts_own_adapter_is_handed_the_call_structlog_makes() -> None:
    from flight_cli import _http

    handed: list[object] = []

    class _Strict(logging.LoggerAdapter[logging.Logger]):
        @override
        def process(self, msg: object, kwargs: Any) -> tuple[object, Any]:
            handed.append(dict(kwargs))
            return msg, kwargs

    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    _route_to(_Strict(logger))
    _http.log.warning("host_line")
    assert handler.lines == ["event='host_line'"]
    assert handed == [{}]


def test_a_module_logger_copied_under_a_caching_configuration_can_be_pickled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`copy` asks the logger for `__deepcopy__`, which has structlog make one."""
    from flight_cli import _http

    monkeypatch.setattr(sys, "stderr", io.StringIO())
    log_mod.configure()
    copy.deepcopy(_http.log)
    try:
        got = type(pickle.loads(pickle.dumps(_http.log))).__name__  # noqa: S301 — the test's own bytes
    except AttributeError as e:
        got = str(e)
    assert got == type(_http.log).__name__


def test_a_hosts_own_stacklevel_is_counted_from_the_function_that_logged() -> None:
    from flight_cli import _http

    def one_further(_logger: object, _method: str, event_dict: EventDict) -> EventDict:
        return {**event_dict, "stacklevel": 2}

    def log_from_a_helper() -> None:
        _http.log.warning("host_line")

    logger, handler = logging.Logger("host"), _Keeping()
    logger.addHandler(handler)
    _route_to(logger, one_further, structlog.stdlib.render_to_log_kwargs)
    log_from_a_helper()
    assert [(record.msg, record.funcName) for record in handler.records] == [
        ("host_line", "test_a_hosts_own_stacklevel_is_counted_from_the_function_that_logged")
    ]


def test_a_request_is_answered_when_a_cache_error_has_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line's text is made before the logger is called. An error that cannot
    be turned into text is named by its type."""

    class _NoTextError(Exception):
        @override
        def __str__(self) -> str:
            raise RuntimeError

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise _NoTextError

    def opened(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(get=refuse, set=refuse, delete=refuse, close=lambda: None)

    got: list[object] = []
    with structlog.testing.capture_logs() as logs:
        for store in (refuse, opened):
            monkeypatch.setattr("diskcache.Cache", store)
            got.append(_answers(tmp_path))
    assert got == [[{"n": 1}, {"n": 1}]] * 2
    assert [(line["event"], line["error"]) for line in logs] == [
        ("cache_open_failed", "_NoTextError"),
        *[("cache_read_failed", "_NoTextError"), ("cache_write_failed", "_NoTextError")] * 2,
        ("cache_forget_failed", "_NoTextError"),
    ]


def test_each_retry_line_goes_to_the_stdout_of_the_moment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A `WriteLogger` keeps the stream it was made with, and structlog caches a
    logger for one proxy, not for every proxy of its name."""
    structlog.configure(
        logger_factory=structlog.WriteLoggerFactory(), cache_logger_on_first_use=True
    )
    retry = SimpleNamespace(caused_by=ValueError(), name="send", retry_num=1, wait_for=0.1)
    written: list[bool] = []
    for _ in range(2):
        with io.StringIO() as stdout:
            monkeypatch.setattr(sys, "stdout", stdout)
            log_mod._retry_logged(cast("Any", retry))
            written.append("retry_scheduled" in stdout.getvalue())
    assert written == [True, True]


def _cached(
    factory: Callable[..., logging.Logger], wrapper: type[Any] = structlog.stdlib.BoundLogger
) -> None:
    """Configure structlog as a host that caches the loggers `factory` makes."""
    structlog.configure(
        processors=[structlog.processors.KeyValueRenderer()],
        wrapper_class=wrapper,
        logger_factory=factory,
        cache_logger_on_first_use=True,
    )


def test_a_handler_a_host_adds_through_a_module_logger_gets_its_lines(tmp_path: Path) -> None:
    """`logging.Logger` as a factory makes loggers that share nothing."""
    from flight_cli import _http

    root = tmp_path / "root-is-a-file"
    root.write_text("")
    _cached(logging.Logger)
    kept, removed = _Keeping(), _Keeping()
    _http.log.addHandler(kept)
    _http.log.addHandler(removed)
    _http.log.removeHandler(removed)
    _http.log.setLevel(logging.WARNING)
    _http.log.info("below the level")
    assert _answers(root) == [{"n": 1}, {"n": 1}]
    assert [line.rpartition(" ")[2] for line in kept.lines] == ["event='cache_open_failed'"]
    assert removed.lines == []


def _attaching(made: list[_Keeping]) -> Callable[[str], logging.Logger]:
    """A host's factory that gives each logger it makes a handler of its own."""

    def factory(name: str) -> logging.Logger:
        logger = logging.Logger(name)
        made.append(_Keeping())
        logger.addHandler(made[-1])
        return logger

    return factory


@pytest.mark.parametrize("reconfigured", [True, False])
def test_a_logger_made_late_replaces_no_logger_already_in_use(reconfigured: bool) -> None:
    """The first line's factory is slow. Until it returns, a second line is
    logged, under a configuration of its own or under the same one."""
    from flight_cli import _http

    made: list[_Keeping] = []
    waiting, resume = threading.Event(), threading.Event()

    def factory(name: str) -> logging.Logger:
        logger = _attaching(made)(name)
        if len(made) == 1:
            waiting.set()
            resume.wait(30)
        return logger

    _cached(factory)
    slow = threading.Thread(target=_http.log.warning, args=("slow",))
    slow.start()
    assert waiting.wait(30)
    if reconfigured:
        _cached(_attaching(made))
    _http.log.warning("second")
    resume.set()
    slow.join(30)
    _http.log.warning("third")
    second, slow_line, third = (f"event='{name}'" for name in ("second", "slow", "third"))
    assert [handler.lines for handler in made] == (
        [[slow_line], [second, third]] if reconfigured else [[], [second, slow_line, third]]
    )


def test_a_configuration_replaced_while_a_logger_is_being_kept_keeps_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first line's second look at the configuration, before its logger is
    kept, is where another thread replaces it and logs."""
    from flight_cli import _http

    made: list[_Keeping] = []
    seen: list[dict[str, Any]] = []
    second = threading.Thread(target=_http.log.warning, args=("second",))
    read = structlog.get_config

    def replaced_after_two_reads() -> dict[str, Any]:
        seen.append(config := read())
        if len(seen) == 2:
            _cached(_attaching(made))
            second.start()
            second.join(0.2)  # it may be waiting for the first line to finish
        return config

    _cached(_attaching(made))
    monkeypatch.setattr(structlog, "get_config", replaced_after_two_reads)
    _http.log.warning("first")
    second.join(30)
    _http.log.warning("third")
    assert [handler.lines for handler in made] == [
        ["event='first'"],
        ["event='second'", "event='third'"],
    ]


def test_a_hosts_wrapper_is_made_once_for_a_configuration_that_caches() -> None:
    """Also when `capture_logs` swaps the host's processors for its own."""
    from flight_cli import _http

    logger = logging.Logger("host")
    made: list[_Keeping] = []

    class _Attaching(structlog.stdlib.BoundLogger):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.append(_Keeping())
            logger.addHandler(made[-1])

    _cached(lambda *_args: logger, _Attaching)
    _http.log.warning("before")
    with structlog.testing.capture_logs() as captured:
        _http.log.warning("captured")
    _http.log.warning("after")
    assert [handler.lines for handler in made] == [["event='before'", "event='after'"]]
    assert [line["event"] for line in captured] == ["captured"]
    assert {record.funcName for record in made[0].records} == {
        "test_a_hosts_wrapper_is_made_once_for_a_configuration_that_caches"
    }


def test_a_hosts_factory_that_walks_the_stack_finds_the_module_that_logged() -> None:
    """As structlog's own `LoggerFactory` does, to name the logger it makes."""
    from flight_cli import _http

    found: list[str] = []

    def factory(*_args: object) -> structlog.PrintLogger:
        frame = sys._getframe(1)
        while frame.f_back and frame.f_globals["__name__"].startswith("structlog"):
            frame = frame.f_back
        found.append(frame.f_globals["__name__"])
        return structlog.PrintLogger(cast("Any", io.StringIO()))

    structlog.configure(logger_factory=factory)
    _http.log.warning("host_line")
    _http.log.bind()
    assert found == [__name__, __name__]
