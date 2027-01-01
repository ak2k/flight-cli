"""Seats.aero auth — much simpler than PointsPath.

Just a static API key (`Partner-Authorization: pro_xxxxxxxx` header). Two
source paths, in order:
  1. SEATS_AERO_API_KEY env var — useful for one-off shells / CI / curl
     scripts that already source from sops.
  2. ~/.config/flight-cli/seats.json — persistent, set by
     `flight auth seats-aero key <KEY>` (or its `sa` alias). 0600 perms.

No refresh, no expiry tracking. The Pro tier key is stable until rotated
on the seats.aero side; we surface 401 errors at request time rather than
trying to validate proactively.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, cast

API_KEY_ENV = "SEATS_AERO_API_KEY"
CONFIG_DIR = Path.home() / ".config" / "flight-cli"
KEY_PATH = CONFIG_DIR / "seats.json"

# What can go out in a header value once it is stripped: httpx encodes it as
# ASCII, and h11 refuses a NUL and a line break. seats.aero judges the rest.
_SENDABLE_KEY = re.compile(r"[\x01-\t\x0e-\x7f]*")
# Never the key itself: these sentences reach the terminal and the logs.
_UNSENDABLE = (
    "No HTTP header can carry the Seats.aero API key: "
    "it holds a line break, a NUL or a non-ASCII character."
)


class SeatsAuthError(Exception):
    """No key configured (env unset + on-disk file missing), or a key that no
    HTTP header can carry."""


def load_key() -> str | None:
    """Resolve the API key from env → file → None.

    Returns None when neither source is configured — callers gate on this
    to decide whether to construct the provider (registry's `is_configured`)
    or to error out (e.g. --providers seats explicitly requested).

    Raises SeatsAuthError for a key no HTTP header can carry: the HTTP client
    refuses to write it, and its error text quotes it."""
    env = os.environ.get(API_KEY_ENV)
    if env:
        return _sendable(env.strip())
    if not KEY_PATH.exists():
        return None
    try:
        raw: Any = json.loads(KEY_PATH.read_text())
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
        # RecursionError: JSON nested past the decoder's recursion limit.
        return None
    if not isinstance(raw, dict):
        return None
    data = cast("dict[str, Any]", raw)
    key: Any = data.get("api_key")
    if isinstance(key, str) and key:
        return _sendable(key.strip())
    return None


def _sendable(key: str) -> str:
    if _SENDABLE_KEY.fullmatch(key) is None:
        msg = (
            f"{_UNSENDABLE} Replace {API_KEY_ENV} if it is set; "
            "otherwise run `flight auth seats-aero key <KEY>`."
        )
        raise SeatsAuthError(msg)
    return key


def save_key(key: str) -> None:
    """Persist the API key to ~/.config/flight-cli/seats.json with 0600 perms.

    The directory is created if missing. Existing contents are replaced
    (no merge — this is a single-key file). The key goes to a 0600 temp file
    beside the store, which then replaces it: a save that fails partway keeps
    the previous file, whatever mode the old file had.

    Raises SeatsAuthError, and writes nothing, for a key no HTTP header can
    carry."""
    if _SENDABLE_KEY.fullmatch(key.strip()) is None:
        msg = f"{_UNSENDABLE} Nothing was saved."
        raise SeatsAuthError(msg)
    # 0700 applies only to the leaf this call creates, so an existing directory
    # keeps its mode; see pp.auth.save_tokens.
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = json.dumps({"api_key": key.strip()}, indent=2)
    fd, name = tempfile.mkstemp(prefix=f".{KEY_PATH.name}.", suffix=".tmp", dir=CONFIG_DIR)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w") as fh:
            os.fchmod(fd, 0o600)
            _ = fh.write(payload)
        _ = tmp.replace(KEY_PATH)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def clear_key() -> bool:
    """Delete the on-disk key file. Returns True if a file was removed,
    False if nothing was there. Does not touch the env var."""
    if KEY_PATH.exists():
        KEY_PATH.unlink()
        return True
    return False


def is_configured() -> bool:
    """True iff an API key is available from env or file. Used by the
    registry's auto-enable check — provider-blind, parallel to
    pp.provider.is_configured. A key `load_key` refuses counts: it is set and
    unusable, and the provider's build then reports why."""
    try:
        return load_key() is not None
    except SeatsAuthError:
        return True


def get_key() -> str:
    """Like load_key but raises when nothing's configured. Use this from
    code paths that should hard-error if seats isn't set up
    (e.g. inside the provider's search_leg)."""
    key = load_key()
    if key is None:
        msg = (
            f"No Seats.aero API key configured. Set ${API_KEY_ENV} or run "
            "`flight auth seats-aero key <KEY>`."
        )
        raise SeatsAuthError(msg)
    return key
