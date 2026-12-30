# pyright: reportPrivateUsage=false
"""A key cache that cannot be read counts as no cache: `resolve_api_key` falls
through to the held key and then the bootstrap, so no damaged or unreadable file
stops every Matrix command."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from flight_cli import _api_key

if TYPE_CHECKING:
    import pytest

_KEY = "AIzaSy" + "A" * 33
_OLD_KEY = "AIzaSy" + "B" * 33


def _resolved() -> str:
    """The resolved key, or the name of the error that reading the cache raised."""
    try:
        return _api_key.resolve_api_key()
    except (OSError, UnicodeDecodeError) as e:
        return type(e).__name__


def test_an_unreadable_key_cache_is_bootstrapped_past(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("FLIGHT_API_KEY", raising=False)
    scrapes: list[str] = []

    def bootstrap() -> str:
        scrapes.append("scrape")
        return _KEY

    monkeypatch.setattr(_api_key, "_bootstrap_from_spa", bootstrap)

    # Bytes that are not UTF-8: the new key replaces them.
    damaged = tmp_path / "damaged"
    damaged.write_bytes(b"\xff\xfe\x00")
    monkeypatch.setattr(_api_key, "_CACHE_PATH", damaged)
    assert _resolved() == _KEY
    assert scrapes == ["scrape"]
    assert damaged.read_text() == _KEY + "\n"

    # A directory at the path, which root cannot read either. It cannot be
    # written, so the second call answers with the held key.
    directory = tmp_path / "directory"
    directory.mkdir()
    monkeypatch.setattr(_api_key, "_CACHE_PATH", directory)
    assert _resolved() == _KEY
    assert _resolved() == _KEY
    assert scrapes == ["scrape"] * 2

    # A path whose freshness check raises: the name is too long to stat.
    _api_key._unsaved.clear()
    monkeypatch.setattr(_api_key, "_CACHE_PATH", tmp_path / ("k" * 300))
    assert _resolved() == _KEY
    assert scrapes == ["scrape"] * 3

    # A readable entry past its 30 days is still not used.
    _api_key._unsaved.clear()
    stale = tmp_path / "stale"
    stale.write_text(_OLD_KEY + "\n")
    month_ago = time.time() - 31 * 86400
    os.utime(stale, (month_ago, month_ago))
    monkeypatch.setattr(_api_key, "_CACHE_PATH", stale)
    assert _resolved() == _KEY
    assert scrapes == ["scrape"] * 4

    # A forced call skips a fresh entry, and a malformed entry is not returned.
    stale.write_text(_OLD_KEY + "\n")
    assert _api_key.resolve_api_key(force_bootstrap=True) == _KEY
    stale.write_text("not a key\n")
    assert _resolved() == _KEY
    assert scrapes == ["scrape"] * 6


def test_the_key_bootstrap_memo_says_an_unreadable_cache_is_bootstrapped_past() -> None:
    memo = Path(__file__).resolve().parent.parent / "docs/memories/api_key_bootstrap.md"
    assert (
        "A cache file that cannot be read (bytes that are not UTF-8, no permission, a "
        "directory at the path) counts as no cache: the held key answers, or else the "
        "bootstrap runs."
    ) in " ".join(memo.read_text().split())
    doctor = Path(__file__).resolve().parent.parent / "src/flight_cli/_doctor.py"
    assert "reads this file unguarded" not in doctor.read_text()
