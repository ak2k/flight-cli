"""A Ctrl-C on the default search, whose Google half runs on a worker thread the
interrupt does not reach, ends the pair pages of a one-way over several pairs."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_EXIT_WITHIN = 300.0

# NYC-LON in a process of its own, Google's pages stubbed and Matrix never
# answering. Each page writes a line as it is asked and one as it answers. The
# SIGINT is sent once eight pair pages are in flight (`pairs`), each of which
# takes 120 s, or while the combined page is (`combined`), which answers once the
# search is cancelled. It goes to the main thread by name: a signal to the process can land on
# another thread, and the event loop then sleeps on until its next event.
# `os.write` takes no lock an exiting interpreter could hold.
_PROBE = textwrap.dedent(
    """
    import os, signal, sys, threading, time
    import anyio
    from flight_cli import _gflight_ids as gfid
    from flight_cli import cli
    from flight_cli._metro import METRO_MEMBERS
    from test_gf_chunked_search import _DEP, _Google, _codes

    mode, moment = sys.argv[1], sys.argv[2]
    signal.signal(signal.SIGINT, signal.default_int_handler)
    google = _Google([(o, d) for o in METRO_MEMBERS["NYC"] for d in METRO_MEMBERS["LON"]])
    lock = threading.Lock()
    asked = 0
    passed, search = {}, cli._gflight_search
    cli._gflight_search = lambda *a, **kw: passed.update(kw) or search(*a, **kw)

    def say(line):
        os.write(1, (line + "\\n").encode())

    def interrupt():
        say("SIGINT")
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)

    def one_call(filters, **kw):
        global asked
        if len(_codes(filters.flight_segments[0].departure_airport)) > 1:
            if moment == "combined" and not kw.get("cheapest"):
                interrupt()
                while not passed.get("cancelled", bool)():
                    time.sleep(0.01)
            return google(filters, **kw)
        say("PAIR_ASKED")
        with lock:
            asked += 1
            full = asked == 8
        if full and moment == "pairs":
            interrupt()
        time.sleep(120)
        say("PAIR_ANSWERED")
        return google(filters, **kw)

    async def matrix(*_a, **_kw):
        while True:  # a signal just before the loop blocks is seen when it next wakes
            await anyio.sleep(0.5)

    gfid._one_call = one_call
    cli._matrix_into = matrix
    cli.app(
        ["search", "--cash-only", "--no-google-url", "--no-matrix-url", "NYC", "LON",
         "--dep", _DEP.isoformat(), "--gf-transport", mode]
    )
    """
)


@pytest.mark.parametrize("mode", ["http", "auto"])
@pytest.mark.parametrize(("moment", "asked"), [("combined", 0), ("pairs", 8)])
def test_a_ctrl_c_on_the_default_search_ends_the_pair_pages(
    mode: str, moment: str, asked: int
) -> None:
    done = subprocess.run(  # noqa: S603 — this interpreter and a literal probe
        [sys.executable, "-c", _PROBE, mode, moment],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        timeout=_EXIT_WITHIN,
        check=False,
    )
    lines = done.stdout.splitlines()
    assert lines.count("SIGINT") == 1, (done.stdout, done.stderr)
    assert lines.count("PAIR_ASKED") == asked
    assert "PAIR_ANSWERED" not in lines
    assert done.returncode == 130
    assert "Traceback" not in done.stderr
