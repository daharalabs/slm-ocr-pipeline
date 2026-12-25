"""What the server reads from its environment at start (C139, C143).

Every message names the variable that is wrong and repeats no value: a value can
be a credential, or a URL that holds one.
"""

import ipaddress
import math
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from slm_ocr_mcp.workspace import Workspace

_PREFIX = "SLM_OCR_MCP_"
# The deadline of a call: long enough for a target scaled to zero to start.
_TIMEOUT = 900.0
# The most characters of Markdown and elements one result holds.
_MAX_CHARS = 100_000


class SettingsError(Exception):
    """Why the server cannot start."""


@dataclass(frozen=True)
class Settings:
    workspace: Workspace
    # The target's base URL, without a slash at its end.
    url: str
    # What the target's perimeter asks for.
    headers: Mapping[str, str] = field(repr=False)
    # The credentials, to keep them out of every message.
    secrets: tuple[str, ...] = field(repr=False)
    # The private certificate authority, if one is given.
    ssl_context: ssl.SSLContext | None
    # Whether a proxy the environment names is used: never for this machine.
    trust_env: bool
    timeout: float
    max_chars: int


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(_PREFIX + name)
    if not value:
        raise SettingsError(f"{_PREFIX}{name} is not set")
    return value


def _workspace(env: Mapping[str, str]) -> Workspace:
    directory = _required(env, "WORKSPACE")
    try:
        return Workspace(directory)
    except (ValueError, OSError) as error:
        why = (
            f"cannot be opened: {error.strerror}"
            if isinstance(error, OSError)
            else error
        )
        raise SettingsError(f"{_PREFIX}WORKSPACE {why}") from None


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _url(env: Mapping[str, str]) -> tuple[str, bool]:
    """The base URL, and whether it is on the loopback interface."""
    value = _required(env, "URL")
    try:
        # Parsed as the client that sends the requests parses it.
        url = httpx.URL(value)
    except httpx.InvalidURL:
        url = None
    if url is None or url.scheme not in ("http", "https") or not url.host:
        raise SettingsError(f"{_PREFIX}URL is not an http or https URL")
    if url.userinfo or "?" in value or "#" in value:
        raise SettingsError(
            f"{_PREFIX}URL must have no user name, password, query or fragment"
        )
    loopback = _is_loopback(url.host)
    if url.scheme == "http" and not loopback:
        raise SettingsError(
            f"{_PREFIX}URL must be https for a host off the loopback interface"
        )
    return value.rstrip("/"), loopback


def _credential(env: Mapping[str, str], name: str) -> str:
    """The credential in the variable ``name``, or in the file its ``_FILE``
    variable names."""
    variable, file_variable = _PREFIX + name, f"{_PREFIX}{name}_FILE"
    value, file = env.get(variable), env.get(file_variable)
    if value and file:
        raise SettingsError(f"{variable} and {file_variable} are both set")
    if file:
        variable = file_variable
        try:
            value = Path(file).read_text(encoding="utf-8").rstrip("\r\n")
        except (OSError, UnicodeError):
            raise SettingsError(f"{variable} cannot be read") from None
    elif not value:
        raise SettingsError(f"{variable} or {file_variable} must be set")
    # A header holds nothing else, and the HTTP client's error for another
    # character quotes the header.
    if not value or not all("!" <= character <= "~" for character in value):
        raise SettingsError(f"{variable} is not one word of printable ASCII")
    return value


def _authentication(
    env: Mapping[str, str], loopback: bool
) -> tuple[dict[str, str], tuple[str, ...]]:
    """The headers of the mode, and the credentials in them."""
    mode = _required(env, "AUTH")
    if mode == "gateway":
        key = _credential(env, "API_KEY")
        return {"Authorization": f"Bearer {key}"}, (key,)
    if mode == "modal":
        key = _credential(env, "MODAL_KEY")
        secret = _credential(env, "MODAL_SECRET")
        return {"Modal-Key": key, "Modal-Secret": secret}, (key, secret)
    if mode != "none":
        raise SettingsError(f"{_PREFIX}AUTH must be gateway, modal or none")
    if not loopback:
        raise SettingsError(
            f"{_PREFIX}AUTH=none is only for a URL on the loopback interface"
        )
    return {}, ()


def _ssl_context(env: Mapping[str, str]) -> ssl.SSLContext | None:
    file = env.get(_PREFIX + "CA_FILE")
    if not file:
        return None
    try:
        return ssl.create_default_context(cafile=file)
    except (OSError, ValueError):
        raise SettingsError(
            f"{_PREFIX}CA_FILE does not hold a certificate that can be read"
        ) from None


def _timeout(env: Mapping[str, str]) -> float:
    value = env.get(_PREFIX + "TIMEOUT")
    if not value:
        return _TIMEOUT
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds > 0):
        raise SettingsError(f"{_PREFIX}TIMEOUT must be a number of seconds above 0")
    return seconds


def _max_chars(env: Mapping[str, str]) -> int:
    value = env.get(_PREFIX + "MAX_CHARS")
    if not value:
        return _MAX_CHARS
    if not (value.isdecimal() and int(value) > 0):
        raise SettingsError(f"{_PREFIX}MAX_CHARS must be a whole number above 0")
    return int(value)


def load_settings(env: Mapping[str, str]) -> Settings:
    """The settings ``env`` gives.

    Raises ``SettingsError``, which names the variable that is wrong.
    """
    workspace = _workspace(env)
    url, loopback = _url(env)
    headers, secrets = _authentication(env, loopback)
    return Settings(
        workspace=workspace,
        url=url,
        headers=headers,
        secrets=secrets,
        ssl_context=_ssl_context(env),
        trust_env=not loopback,
        timeout=_timeout(env),
        max_chars=_max_chars(env),
    )
