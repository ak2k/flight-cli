"""`auth pp whoami` prints the stored login when the access token's claims cannot be read.

A token cut short in a paste still has its three parts, and its payload part then
holds no JSON object. The claims read as empty instead of ending the command.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import TYPE_CHECKING

from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.pp import auth as pp_auth

if TYPE_CHECKING:
    import pytest

_ROOT = Path(__file__).resolve().parents[2]
_EMAIL = "stored@example.test"


def _part(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _token(payload_part: str) -> str:
    return f"{_part(b'{}')}.{payload_part}.sig"


# Each is the payload part of a token that has all three parts.
_NO_CLAIMS = {
    "cut short": _part(b'{"sub": "abc", "role": "authenticated"}')[:20],
    "not base64": "abcde",
    "not UTF-8": _part(b"\xff\xfe{"),
    "not ASCII": "é",
    "JSON list": _part(b'["sub"]'),
    "JSON null": _part(b"null"),
    "nested too deep": _part(b"[" * 100_000 + b"]" * 100_000),
}


def _whoami(access_token: str) -> tuple[int, str, str]:
    """Run `whoami` over a store holding `access_token`: exit code, exception, output."""
    assert pp_auth.TOKENS_PATH.is_relative_to(pp_auth.CONFIG_DIR), pp_auth.TOKENS_PATH
    pp_auth.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    store = {
        "access_token": access_token,
        "refresh_token": "r",
        "expires_at": 4_000_000_000,
        "user_email": _EMAIL,
    }
    _ = pp_auth.TOKENS_PATH.write_text(json.dumps(store))
    result = CliRunner().invoke(cli.app, ["auth", "pp", "whoami"])
    error = result.exception
    name = "" if error is None or isinstance(error, SystemExit) else type(error).__name__
    # Rich wraps the store path at the terminal width, so whitespace is dropped.
    return result.exit_code, name, "".join(result.output.split())


def test_whoami_prints_the_login_when_the_token_holds_no_claims(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    assert pp_auth.TOKENS_PATH.is_relative_to(tmp_path_factory.getbasetemp())
    got: dict[str, tuple[int, str, bool]] = {}
    for case, payload in _NO_CLAIMS.items():
        code, error, out = _whoami(_token(payload))
        lines = (
            f"email:{_EMAIL}",
            "sub:?",
            "role:?",
            "expires:20",
            "store:/",
            "/flight-cli/pp.json",
        )
        got[case] = (code, error, all(line in out for line in lines))
    assert got == dict.fromkeys(_NO_CLAIMS, (0, "", True))


def test_whoami_prints_the_claims_of_a_whole_token(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    assert pp_auth.TOKENS_PATH.is_relative_to(tmp_path_factory.getbasetemp())
    code, error, out = _whoami(_token(_part(b'{"sub": "abc", "role": "authenticated"}')))
    assert (code, error) == (0, "")
    assert "sub:abc" in out
    assert "role:authenticated" in out


def test_readme_says_what_whoami_prints_for_a_token_without_claims() -> None:
    readme = " ".join((_ROOT / "README.md").read_text().split())
    assert (
        "`whoami` reads `sub` and `role` from the access token. When the token's payload "
        "holds no JSON object, both print `?` and the rest of the login still prints."
    ) in readme
