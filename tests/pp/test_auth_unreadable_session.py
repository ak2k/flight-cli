# pyright: reportPrivateUsage=false
"""A PointsPath session that cannot be read is a PPAuthError in every login mode."""

from __future__ import annotations

import base64
import contextlib
import json
import sys
import types
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from flight_cli import cli
from flight_cli.pp import auth as auth_mod

if TYPE_CHECKING:
    import pathlib


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


_BEARER = "s3cret-bearer"
_JWT = f"{_b64('{}')}.{_b64(json.dumps({'exp': 2000000000}))}.sig"


def _redirect_store(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    store = tmp_path / "pp.json"
    monkeypatch.setattr(auth_mod, "TOKENS_PATH", store)
    monkeypatch.setattr(auth_mod, "CONFIG_DIR", tmp_path)
    return store


def _cookie_halves() -> list[dict[str, str]]:
    session = json.dumps({"access_token": _JWT, "refresh_token": "rt-abc"})
    value = "base64-" + _b64(session)
    mid = len(value) // 2
    name = auth_mod.SUPABASE_AUTH_COOKIE_PREFIX
    return [
        {"name": f"{name}.0", "value": value[:mid]},
        {"name": f"{name}.1", "value": value[mid:]},
    ]


class _FakeBrowser:
    """Playwright, its context and its page in one; each poll takes the next cookies."""

    def __init__(self, polls: list[list[dict[str, str]]]) -> None:
        self.polls = polls
        self.chromium = self

    def launch_persistent_context(self, **_options: object) -> _FakeBrowser:
        return self

    def new_page(self) -> _FakeBrowser:
        return self

    def goto(self, _url: str) -> None:
        return None

    def cookies(self, _urls: list[str]) -> list[dict[str, str]]:
        return self.polls.pop(0)

    def close(self) -> None:
        return None


def test_a_browser_login_polls_past_a_half_written_session(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Supabase writes `.0` and `.1` apart, so a poll can see `.0` alone."""
    _ = _redirect_store(tmp_path, monkeypatch)
    monkeypatch.setattr(auth_mod, "BROWSER_PROFILE_DIR", tmp_path / "profile")
    halves = _cookie_halves()
    polls = [[], halves[:1], halves]
    browser = _FakeBrowser(polls)
    fake = types.ModuleType("patchright.sync_api")
    fake.__dict__["Error"] = type("Error", (Exception,), {})
    fake.__dict__["sync_playwright"] = lambda: contextlib.nullcontext(browser)
    monkeypatch.setitem(sys.modules, "patchright", types.ModuleType("patchright"))
    monkeypatch.setitem(sys.modules, "patchright.sync_api", fake)

    try:
        got = auth_mod.login_via_browser(poll_interval_secs=0).refresh_token
    except Exception as e:  # any escape is the failure under test
        got = type(e).__name__

    assert got == "rt-abc"
    assert polls == []


@pytest.mark.parametrize(
    ("content", "says"),
    [
        (b"\xff" + _BEARER.encode(), "(UnicodeDecodeError)"),
        (_BEARER.encode(), "(JSONDecodeError)"),
        (json.dumps([_BEARER]).encode(), "(TypeError)"),
        (json.dumps({"refresh_token": _BEARER}).encode(), "(KeyError)"),
        (json.dumps({"access_token": None, "refresh_token": _BEARER}).encode(), "(AttributeError)"),
        (json.dumps({"access_token": f"h.{_b64('[]')}.{_BEARER}"}).encode(), "(AttributeError)"),
        (b"[" * 100_000, "(RecursionError)"),
        (
            json.dumps({"access_token": _BEARER}).encode(),
            "access_token is not a JWT (expected 3 dot-separated parts)",
        ),
    ],
    ids=[
        "not-utf8",
        "not-json",
        "a-list",
        "no-access-token",
        "null-access-token",
        "claims-not-an-object",
        "nested-too-deep",
        "not-a-jwt",
    ],
)
def test_an_unreadable_tokens_file_fails_the_login_and_quotes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, content: bytes, says: str
) -> None:
    store = _redirect_store(tmp_path, monkeypatch)
    tokens_file = tmp_path / "session.json"
    _ = tokens_file.write_bytes(content)

    result = CliRunner().invoke(cli.app, ["auth", "pp", "login", "--tokens-file", str(tokens_file)])

    output = " ".join(result.output.split())
    assert "Login failed (PPAuthError)" in output
    assert output.endswith(says)
    assert result.exit_code == 1
    assert _BEARER not in output
    assert not store.exists()


def test_a_failed_save_stays_an_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser login polls past a PPAuthError, so a failed save must not be one."""

    def fail(_tokens: auth_mod.Tokens) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(auth_mod, "save_tokens", fail)

    with pytest.raises(OSError, match="disk full"):
        _ = auth_mod.tokens_from_supabase_cookies(_cookie_halves())


# Python's recursion limit: json.loads reads this depth, json.dumps(indent=2) cannot write it.
_NESTED = "[" * 1000 + json.dumps(_BEARER) + "]" * 1000


@pytest.mark.parametrize(
    "session",
    [
        f'{{"access_token": "{_JWT}", "refresh_token": {_NESTED}}}',
        f'{{"access_token": "{_JWT}", "user": {{"email": {_NESTED}}}}}',
        f'{{"access_token": "h.{_b64(f'{{"email": {_NESTED}}}')}.s"}}',
        f'{{"access_token": "{_JWT}", "refresh_token": 5}}',
    ],
    ids=["nested-refresh-token", "nested-email", "nested-email-claim", "numeric-refresh-token"],
)
def test_a_session_field_that_is_not_text_fails_both_import_modes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, session: str
) -> None:
    says = "The PointsPath session cannot be read (TypeError)"
    _both_imports_fail(session, says, tmp_path, monkeypatch)


def _both_imports_fail(
    session: str, says: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--tokens-file and --from-chrome print `says` alone for `session` and save nothing."""
    store = _redirect_store(tmp_path, monkeypatch)
    tokens_file = tmp_path / "session.json"
    _ = tokens_file.write_text(session)

    def chrome(**_options: object) -> list[dict[str, str]]:
        return [{"name": auth_mod.SUPABASE_AUTH_COOKIE_PREFIX, "value": session}]

    monkeypatch.setitem(sys.modules, "rookiepy", types.SimpleNamespace(chrome=chrome))

    for mode in (["--tokens-file", str(tokens_file)], ["--from-chrome"]):
        result = CliRunner().invoke(cli.app, ["auth", "pp", "login", *mode])

        output = " ".join(result.output.split())
        assert output == f"Login failed (PPAuthError): {says}", repr(result.exception)
        assert result.exit_code == 1
        assert not store.exists()


def _polls_past(
    sessions: list[str], tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser login offered `sessions`, then a whole one, returns the whole one."""
    _ = _redirect_store(tmp_path, monkeypatch)
    monkeypatch.setattr(auth_mod, "BROWSER_PROFILE_DIR", tmp_path / "profile")
    name = auth_mod.SUPABASE_AUTH_COOKIE_PREFIX
    polls = [[{"name": name, "value": session}] for session in sessions] + [_cookie_halves()]
    browser = _FakeBrowser(polls)
    fake = types.ModuleType("patchright.sync_api")
    fake.__dict__["Error"] = type("Error", (Exception,), {})
    fake.__dict__["sync_playwright"] = lambda: contextlib.nullcontext(browser)
    monkeypatch.setitem(sys.modules, "patchright", types.ModuleType("patchright"))
    monkeypatch.setitem(sys.modules, "patchright.sync_api", fake)

    got = auth_mod.login_via_browser(poll_interval_secs=0).refresh_token

    assert polls == [], f"{sessions[-len(polls)]} was saved"
    assert got == "rt-abc"


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ('"refresh_token": %s', ["0", "false", "[]", "{}"]),
        ('"user": {"email": %s}', ["0", "false", "[]", "{}"]),
        ('"user": %s', ["0", "false", "[]", '""']),
        ('"expires_at": %s', ["false", "true", "[]", "{}", '""']),
    ],
    ids=["refresh-token", "email", "user", "expires-at"],
)
def test_a_browser_login_polls_past_a_field_of_the_wrong_type(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, field: str, values: list[str]
) -> None:
    """A falsy value would pass for an absent field, and true for a number."""
    sessions = [f'{{"access_token": "{_JWT}", {field % value}}}' for value in values]
    _polls_past(sessions, tmp_path, monkeypatch)


def test_a_browser_login_polls_past_malformed_claims_its_session_does_not_need(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session's own expiry and email stand in for the claims, malformed or not."""
    claims = [
        "[]",
        "null",
        '"text"',
        '{"exp": []}',
        '{"exp": "soon"}',
        '{"exp": ""}',
        '{"email": 5}',
    ]
    outer = '"expires_at": 2000000000, "user": {"email": "me@example.com"}'
    sessions = [f'{{"access_token": "h.{_b64(claim)}.s", {outer}}}' for claim in claims]
    _polls_past(sessions, tmp_path, monkeypatch)


@pytest.mark.parametrize("claim", [json.dumps(_BEARER), "1e300"], ids=["text", "out-of-range"])
def test_an_unusable_exp_claim_beside_a_good_expiry_is_refused_unquoted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, claim: str
) -> None:
    claims = _b64(f'{{"exp": {claim}}}')
    session = f'{{"access_token": "h.{claims}.s", "expires_at": 2000000000}}'
    says = "The PointsPath session cannot be read (ValueError)"
    _both_imports_fail(session, says, tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("claims", "fields"),
    [
        ("[]", '"expires_at": 1e300'),
        ('{"exp": []}', '"expires_at": 1e300'),
        ('{"email": 5}', '"expires_at": 1e300'),
        ("{}", '"expires_at": 1e300, "refresh_token": 5'),
        ("{}", '"expires_at": 1e300, "user": 5'),
        ("{}", '"expires_at": 1e300, "user": {"email": 5}'),
        ('{"exp": 1e300}', '"expires_at": false'),
    ],
    ids=["claims", "exp-claim", "email-claim", "refresh-token", "user", "email", "expires-at"],
)
def test_an_unusable_expiry_is_named_whatever_else_is_malformed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, claims: str, fields: str
) -> None:
    session = f'{{"access_token": "h.{_b64(claims)}.s", {fields}}}'
    says = "The session holds an unusable expiry: expires_at 1e+300 is out of range"
    _both_imports_fail(session, says, tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("given", "saved"),
    [('"0"', 0), ("0.5", 0), ("0", 2000000000), ("null", 2000000000), ('"5"', 5)],
)
def test_the_exp_claim_replaces_only_an_expiry_that_is_zero_or_absent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, given: str, saved: int
) -> None:
    """A saved 0 makes the next request refresh; the claim's time would skip that."""
    _ = _redirect_store(tmp_path, monkeypatch)
    tokens_file = tmp_path / "session.json"
    _ = tokens_file.write_text(f'{{"access_token": "{_JWT}", "expires_at": {given}}}')

    _ = auth_mod.import_from_tokens_file(tokens_file)

    stored = auth_mod.load_tokens()
    assert stored is not None
    assert stored.expires_at == saved
