"""The base64 alphabets of the Supabase session cookie.

@supabase/ssr writes the URL-safe one after the "base64-" prefix; values in the
standard one must read too."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING

from flight_cli.pp import auth as auth_mod
from flight_cli.pp.auth import SUPABASE_AUTH_COOKIE_PREFIX, tokens_from_supabase_cookies

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Callable

    import pytest

_EMAIL = "test@example.com"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


_ACCESS = f"{_b64url(b'{}')}.{_b64url(json.dumps({'exp': 2000000000}).encode())}.sig"


def _read_back(
    encode: Callable[[bytes], bytes],
    marks: str,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, str | None]:
    """Encode a session, check the value holds `marks`, and read it as a cookie."""
    monkeypatch.setattr(auth_mod, "TOKENS_PATH", tmp_path / "pp.json")
    monkeypatch.setattr(auth_mod, "CONFIG_DIR", tmp_path)
    session = {
        "access_token": _ACCESS,
        "refresh_token": "rt-abc",
        # Three in a row put one `?` and one `~` at the third byte of a group,
        # which is where base64 spends its last two alphabet characters.
        "user": {"email": _EMAIL, "user_metadata": {"avatar_url": "???", "nickname": "~~~"}},
    }
    raw = json.dumps(session).encode()
    if len(raw) % 3 == 0:
        raw += b" "  # so the value needs the padding that is stripped below
    value = encode(raw).decode().rstrip("=")
    assert set(marks) <= set(value)
    assert len(value) % 4 != 0
    cookie = {"name": SUPABASE_AUTH_COOKIE_PREFIX, "value": f"base64-{value}"}
    try:
        tokens = tokens_from_supabase_cookies([cookie])
    except ValueError as e:  # a mis-decoded value: not UTF-8, or not JSON
        return type(e).__name__, None
    return tokens.access_token, tokens.user_email


def test_a_session_cookie_in_the_url_safe_alphabet_is_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = _read_back(base64.urlsafe_b64encode, "-_", tmp_path, monkeypatch)
    assert got == (_ACCESS, _EMAIL)


def test_a_session_cookie_in_the_standard_alphabet_is_still_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = _read_back(base64.b64encode, "+/", tmp_path, monkeypatch)
    assert got == (_ACCESS, _EMAIL)
