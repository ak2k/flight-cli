"""User-level config loader for `config.toml` (in ~/.config/flight-cli by
default; FLIGHT_CLI_CONFIG_DIR moves it).

Consumers today:
  - [providers.<name>] tables: per-provider airline lists, cabin lists, etc.
  - [http] table: rps, impersonate. Env vars (FLIGHT_RPS, FLIGHT_IMPERSONATE)
    override config; config overrides defaults.
  - [cache] table: enabled (default true). FLIGHT_NO_CACHE env disables.

The loader is forgiving: missing file → empty config, partial sections →
fill in with what's there, unknown keys → kept verbatim (callers decide
whether to honor them).
"""

from __future__ import annotations

import math
import os
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

CONFIG_DIR_ENV = "FLIGHT_CLI_CONFIG_DIR"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "flight-cli" / "config.toml"


def config_path() -> Path:
    """The config file THIS process reads. `FLIGHT_CLI_CONFIG_DIR` moves it, so a
    diagnostic that names the default path can name a file the user does not
    have."""
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override) / "config.toml"
    return DEFAULT_CONFIG_PATH


class ConfigLoadError(ValueError):
    """config.toml cannot be read or parsed. The text says why and leaves out the
    path, which whoever reports it prints."""


def load() -> dict[str, Any]:
    """Read config.toml, return parsed dict. Missing file → {}.

    A file that cannot be read or parsed raises ConfigLoadError — silent
    fallback would hide typos that defeat the user's intent."""
    path = config_path()
    try:
        if not path.exists():
            return {}
        with path.open("rb") as f:
            return tomllib.load(f)
    # RecursionError: TOML nested past the parser's recursion limit.
    except (OSError, ValueError, RecursionError) as e:
        why = e.strerror if isinstance(e, OSError) and e.strerror else str(e)
        raise ConfigLoadError(why) from e


def provider_options(name: str, *, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pull the `[providers.<name>]` table out of config, or {} if absent.

    Caller is responsible for type-coercing the values (lists stay as lists,
    strings stay as strings — TOML's native typing is preserved).

    `name` is normalized through the alias map, AND all section keys in the
    config are normalized before lookup — so `[providers.sa]` and
    `[providers.seats-aero]` (and any of the aliased spellings) both work."""
    cfg = config if config is not None else load()
    providers_any: Any = cfg.get("providers", {})
    if not isinstance(providers_any, dict):
        return {}
    providers_dict = cast("dict[str, Any]", providers_any)
    target = canonical_provider(name)
    # Walk all sections and pick whichever matches the canonical of `name`.
    # Reverse lookup makes the user's config-file spelling forgiving without
    # forcing them to know about the canonical names.
    for section_name, section_any in providers_dict.items():
        if canonical_provider(section_name) != target:
            continue
        if isinstance(section_any, dict):
            return cast("dict[str, Any]", section_any)
    return {}


def parse_provider_opt_overrides(raw: list[str]) -> dict[str, dict[str, Any]]:
    """Parse `--provider-opt pp.airlines=United,Delta` items into nested dict.

    `pp.airlines=United,Delta` → `{"pp": {"airlines": ["United", "Delta"]}}`.
    A bare scalar (no comma) stays a string; comma-list becomes list[str].

    Provider names are normalized through the alias map — `sa.cabins=Business`
    and `seats-aero.cabins=Business` both land at
    `{"seats-aero": {"cabins": "Business"}}` so downstream consumers don't
    have to know about user-visible spellings.

    Note: seats.aero's brand contains a dot, but `seats.aero.cabins=X` parses
    as provider="seats" / key="aero.cabins" (split on first dot). Users who
    want the seats.aero brand spelling should write `'seats.aero.cabins=X'`
    AND know that we'll split incorrectly; the documented forms are
    `seats-aero` or `sa`.

    Repeated keys for the same provider merge at the outer dict; same inner
    key wins last (caller is responsible for order if it matters).
    """
    out: dict[str, dict[str, Any]] = {}
    for item in raw:
        if "=" not in item:
            msg = f"--provider-opt {item!r} missing '='; expected 'provider.key=value'"
            raise ValueError(msg)
        path, value = item.split("=", 1)
        if "." not in path:
            msg = f"--provider-opt {item!r} missing '.'; expected 'provider.key=value'"
            raise ValueError(msg)
        provider_raw, key = path.split(".", 1)
        provider = canonical_provider(provider_raw)
        key = key.strip()
        if not provider or not key:
            msg = f"--provider-opt {item!r}: provider and key must be non-empty"
            raise ValueError(msg)
        parsed: str | list[str] = (
            [v.strip() for v in value.split(",")] if "," in value else value.strip()
        )
        out.setdefault(provider, {})[key] = parsed
    return out


# ─────────────────────────── runtime knob resolution ─────────────────────

DEFAULT_RPS = 1.0
DEFAULT_IMPERSONATE = "chrome"

RPS_ENV = "FLIGHT_RPS"
IMPERSONATE_ENV = "FLIGHT_IMPERSONATE"
NO_CACHE_ENV = "FLIGHT_NO_CACHE"

# `HttpTransport` paces a sub-1 rate by a period of `1 / rps`, which is inf at
# and below this rate.
_MIN_RPS = 1.0 / sys.float_info.max


def _truthy_env(name: str) -> bool:
    """`FLIGHT_NO_CACHE=1` / `=true` / `=yes` → True. Unset / `=0` / `=false` → False."""
    v = os.environ.get(name, "").strip().lower()
    return v in {"1", "true", "yes", "on"}


def checked_rps(value: Any, source: str) -> float:
    """`value` as a rate the request limiter can pace by, or a ValueError naming
    `source`. `float()` alone passes a rate of 0, which the limiter divides by,
    and a negative or nan one, which leaves a search waiting forever. At and
    below `_MIN_RPS` the period `1 / rps` is inf, so the limiter's rate per
    second is 0, which it divides by once a request has to wait."""
    msg = f"{source}={value!r} is not a number greater than 0"
    try:
        rps = float(value)
    # OverflowError: an integer too large for a float, which TOML allows.
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(msg) from e
    # `float()` reads a TOML boolean as 0 or 1; `not rps > 0` refuses nan,
    # which `rps <= 0` would pass.
    if isinstance(value, bool) or not rps > 0:
        raise ValueError(msg)
    if not math.isfinite(1.0 / rps):
        msg = f"{source}={value!r} is too small a rate to pace requests by (least {_MIN_RPS:.1e})"
        raise ValueError(msg)
    return rps


def checked_impersonate(value: str, source: str) -> str:
    """`value` as a browser name curl_cffi can impersonate, or a ValueError naming
    `source`. libcurl is asked as each request asks it, which sends nothing. An
    empty value impersonates no browser and passes."""
    if not value:
        return value
    from curl_cffi import Curl  # noqa: PLC0415 — only this check needs curl_cffi
    from curl_cffi.requests.impersonate import (  # noqa: PLC0415 — as above
        normalize_browser_type,  # pyright: ignore[reportUnknownVariableType] # untyped parameter
    )

    curl = Curl()
    try:
        # libcurl refuses an alias such as `chrome`, which curl_cffi expands first.
        name = cast("str", normalize_browser_type(value))
        # Undecodable bytes arrive as surrogates, which `impersonate` cannot encode.
        known = value.isascii() and curl.impersonate(name) == 0
    finally:
        curl.close()
    if not known:
        msg = f"{source}={value!r} is not a browser curl_cffi can impersonate"
        raise ValueError(msg)
    return value


def http_rps(*, config: dict[str, Any] | None = None) -> float:
    """Resolve requests-per-second: env > config > default. Bad inputs surface
    a clear error rather than silent fallback to default."""
    env = os.environ.get(RPS_ENV)
    if env is not None:
        return checked_rps(env, RPS_ENV)
    cfg = config if config is not None else load()
    http_any: Any = cfg.get("http", {})
    if isinstance(http_any, dict) and "rps" in http_any:
        http_dict = cast("dict[str, Any]", http_any)
        return checked_rps(http_dict["rps"], "[http].rps")
    return DEFAULT_RPS


def impersonate_setting(*, config: dict[str, Any] | None = None) -> tuple[str, str]:
    """The curl_cffi profile, env > config > default, and the setting that gave it."""
    env = os.environ.get(IMPERSONATE_ENV)
    if env:
        return env, IMPERSONATE_ENV
    cfg = config if config is not None else load()
    http_any: Any = cfg.get("http", {})
    if isinstance(http_any, dict):
        http_dict = cast("dict[str, Any]", http_any)
        v: Any = http_dict.get("impersonate")
        if isinstance(v, str) and v:
            return v, "[http].impersonate"
    return DEFAULT_IMPERSONATE, "the default"


def http_impersonate(*, config: dict[str, Any] | None = None) -> str:
    """Resolve curl_cffi impersonation profile, unchecked: `flight doctor` reports it."""
    return impersonate_setting(config=config)[0]


def cache_disabled(*, config: dict[str, Any] | None = None) -> bool:
    """True when caching should be off. Env wins over config; default = cache on."""
    if _truthy_env(NO_CACHE_ENV):
        return True
    cfg = config if config is not None else load()
    cache_any: Any = cfg.get("cache", {})
    if isinstance(cache_any, dict):
        cache_dict = cast("dict[str, Any]", cache_any)
        v: Any = cache_dict.get("enabled")
        if isinstance(v, bool):
            return not v
    return False


# ─────────────────────────── provider names & aliases ────────────────────

# Canonical provider names used by the registry, config sections, and the
# --providers CLI filter. The aliases below normalize a user-friendly spelling
# (case-insensitive) onto the canonical name. Adding a new provider: add the
# canonical name + any aliases here, register the provider in registry.py,
# done. The naming is intentionally asymmetric — `pp` is the company's own
# short identifier (everyone in points-world calls it PP), so the canonical
# is `pp` and `pointspath` is the alias. Seats.aero has no widely-used
# short form, so the canonical is `seats-aero` and `sa` is the short alias.
_PROVIDER_ALIASES: dict[str, str] = {
    "pp": "pp",
    "pointspath": "pp",
    "points-path": "pp",
    "seats-aero": "seats-aero",
    "seatsaero": "seats-aero",
    "seats.aero": "seats-aero",
    "sa": "seats-aero",
}


def canonical_provider(name: str) -> str:
    """Normalize a user-supplied provider name to its canonical form.

    Case-insensitive. Unknown names pass through unchanged (lowercased) so
    upstream code can still emit clean error messages naming the typo."""
    return _PROVIDER_ALIASES.get(name.strip().lower(), name.strip().lower())


def known_canonical_providers() -> set[str]:
    """Set of canonical provider names. Useful for `--providers X` validation
    where X must match at least one known provider before we can sensibly
    construct an instance."""
    return set(_PROVIDER_ALIASES.values())


# ─────────────────────────── provider options ─────────────────────────────


def merge_provider_options(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Shallow merge: override's keys win, both at provider level and key level.

    Used to layer CLI --provider-opt on top of config.toml."""
    out: dict[str, Any] = {**base}
    for k, v in override.items():
        existing = out.get(k)
        if isinstance(existing, dict) and isinstance(v, dict):
            out[k] = {**existing, **v}
        else:
            out[k] = v
    return out
