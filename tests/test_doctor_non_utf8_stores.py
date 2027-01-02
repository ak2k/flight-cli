# pyright: reportPrivateUsage=false
"""`flight doctor` on a local store whose bytes are not UTF-8."""

from __future__ import annotations

from pathlib import Path

import pytest

from flight_cli import _api_key, _doctor
from flight_cli import _gflight_ids as gfid
from test_doctor import (
    world,  # noqa: F401  # pyright: ignore[reportUnusedImport]  # a fixture, found by name
)

_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.usefixtures("world")
def test_a_store_that_is_not_utf8_is_a_config_failure_naming_the_file(tmp_path: Path) -> None:
    stores = {"matrix-key": _api_key._CACHE_PATH, "google-cookies": gfid._cookie_path()}
    for path in stores.values():
        # Before the write, which replaces whatever file this names.
        assert path.is_relative_to(tmp_path), path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff")

    checks = {c.id: c for c in _doctor.run(on_start=lambda _line: None).checks}

    assert {
        cid: (checks[cid].cause, checks[cid].detail.startswith(f"{path} could not be read: "))
        for cid, path in stores.items()
    } == {cid: ("config", True) for cid in stores}


def test_the_docs_say_a_store_that_is_not_utf8_cannot_be_read() -> None:
    readme = " ".join((_ROOT / "README.md").read_text(encoding="utf-8").split())
    memo = " ".join((_ROOT / "docs/memories/doctor.md").read_text(encoding="utf-8").split())
    said = "bytes that are not UTF-8 included"
    assert f"A key cache that cannot be read, {said}, fails it and names the file |" in readme
    assert f"A jar that cannot be read, {said}, fails it and names the file |" in readme
    assert f"or the cached key cannot be read ({said}) |" in memo
    assert f"an unreadable jar ({said})," in memo
