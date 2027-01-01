"""A token refresh answered 200 without a usable access token is a PPAuthError.

`refresh` and `get_valid_tokens` name PPAuthError as the failure of a refresh,
and the client shares only that error with the requests queued behind it. The
store on disk keeps the tokens it had."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from flight_cli.pp import auth as pp_auth

_SECRET = "refresh-token-in-the-answer"  # noqa: S105 - a planted value, not a credential
_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "body",
    [
        "<html>maintenance</html>",
        "{}",
        "[]",
        f'{{"access_token": null, "refresh_token": "{_SECRET}"}}',
        f'{{"access_token": 7, "refresh_token": "{_SECRET}"}}',
        f'{{"access_token": "", "refresh_token": "{_SECRET}"}}',
        "[" * 100_000,
    ],
    ids=["html", "no-token", "a-list", "null", "a-number", "empty", "too-deep"],
)
def test_a_refresh_answer_without_an_access_token_is_a_pp_auth_error(
    body: str, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Before the write, which replaces whatever file this names.
    assert pp_auth.TOKENS_PATH.is_relative_to(tmp_path_factory.getbasetemp())
    old = pp_auth.Tokens("old", "r", 1)
    pp_auth.save_tokens(old)

    def answer(*_a: object, **_kw: object) -> httpx.Response:
        return httpx.Response(200, text=body)

    monkeypatch.setattr(pp_auth, "httpx", SimpleNamespace(post=answer))
    raised: Exception | None = None
    try:
        _ = pp_auth.refresh(old)
    except Exception as e:  # the type is what is asserted
        raised = e
    assert type(raised) is pp_auth.PPAuthError, repr(raised)
    assert str(raised).startswith("Supabase refresh answered")
    assert _SECRET not in str(raised)
    assert pp_auth.load_tokens() == old


@pytest.mark.parametrize(
    ("doc", "sentence"),
    [
        (
            "README.md",
            "A refresh answered 200 without an access token is an auth failure, "
            "and the stored tokens stay as they were.",
        ),
        ("docs/memories/doctor.md", "a refresh answered 200 without an access token is `auth`"),
        (
            "docs/memories/award_airport_sets.md",
            "A refresh answered 200 without an access token is such a refusal.",
        ),
    ],
    ids=["readme", "doctor", "award-airport-sets"],
)
def test_the_docs_say_what_a_refresh_answer_without_an_access_token_is(
    doc: str, sentence: str
) -> None:
    assert sentence in " ".join((_ROOT / doc).read_text(encoding="utf-8").split())
