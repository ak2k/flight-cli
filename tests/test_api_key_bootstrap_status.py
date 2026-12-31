# pyright: reportPrivateUsage=false
"""An error status from Matrix's page is named by the key bootstrap: a page that
is down or refusing is not a page whose patterns need an update."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from flight_cli import _api_key

if TYPE_CHECKING:
    import pytest

_KEY = "AIzaSy" + "K" * 33
_HOME = '<script src="//www.gstatic.com/alkali/app.js"></script>'
_BUNDLE = 'b.matrix="' + _KEY + '"'
_DOWN = "<html>Service unavailable</html>"
_ROOT = Path(__file__).resolve().parent.parent
# Bound here so that a second `_serve` in one test does not wrap the first.
_CLIENT = httpx.Client


def _serve(monkeypatch: pytest.MonkeyPatch, home: tuple[int, str], js: tuple[int, str]) -> None:
    """Answer the bootstrap's two GETs, each with a status and a body."""

    def answer(request: httpx.Request) -> httpx.Response:
        status, body = home if request.url.host == "matrix.itasoftware.com" else js
        return httpx.Response(status, text=body)

    def client(**kwargs: Any) -> httpx.Client:
        return _CLIENT(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)


def _outcome() -> tuple[str, BaseException | None]:
    """The first line of the refusal and its cause, or the key that was read."""
    try:
        return "read " + _api_key._bootstrap_from_spa(), None
    except _api_key.ApiKeyResolutionError as e:
        return str(e).splitlines()[0], e.__cause__


def test_an_error_status_is_named_and_not_read_as_a_changed_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A 302 with no Location is not followed, so it is the answer.
    for status in (302, 403, 429, 503):
        # The second body of each pair would serve the key if it were read.
        for body in (_DOWN, _HOME):
            _serve(monkeypatch, (status, body), (200, _BUNDLE))
            assert _outcome() == (f"Matrix's homepage answered HTTP {status}.", None)
        for body in (_DOWN, _BUNDLE):
            _serve(monkeypatch, (200, _HOME), (status, body))
            assert _outcome() == (f"Matrix's SPA bundle answered HTTP {status}.", None)


def test_two_successful_answers_give_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, (200, _HOME), (200, _BUNDLE))
    assert _outcome() == ("read " + _KEY, None)


def _prose(path: str) -> str:
    """A file's words on one line, without the comment marks that wrap them."""
    return " ".join((_ROOT / path).read_text().replace("# ", " ").split())


def test_the_notes_say_the_bootstrap_reads_the_status() -> None:
    notes = _prose("docs/memories/api_key_bootstrap.md")
    assert (
        "| Homepage or bundle answers an error status "
        '| "Matrix\'s homepage answered HTTP 503." or '
        '"Matrix\'s SPA bundle answered HTTP 503." (the status varies) '
        "| Retry later, or set `FLIGHT_API_KEY`. The patterns need no change |"
    ) in notes
    doctor = _prose("docs/memories/doctor.md")
    assert (
        "The bootstrap reads each status first too, but raises one "
        "`ApiKeyResolutionError` with no cause for any error status."
    ) in doctor
    assert "by its body alone" not in doctor
    source = _prose("src/flight_cli/_doctor.py")
    assert "where the bootstrap raises one error for all of them." in source
    assert "failed with no cause to tell why." in source
    assert "body alone" not in source
    assert "body of whatever answered" not in source
    assert "without reading its status" not in _prose("tests/test_doctor.py")
