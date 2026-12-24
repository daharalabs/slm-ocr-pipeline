"""The worker's configuration (C83): ``WORKER_*`` variables of its own, and the
pipeline's ``SLM_OCR_*`` ones, read through the code ``slm-ocr parse`` reads them
with. Every value is checked here, so that a bad one stops the worker at startup
with a message that names the variable. ``docs/worker.md`` describes each.

The ``WORKER_*`` variables follow the API's style: an empty value is an error,
not the default, and times are whole seconds of at least 1.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlsplit

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.settings import SettingsError, read_options

# What C83 says does not apply to the worker: the parse report is always logged,
# and the worker always waits for the engine.
NOT_APPLICABLE = ("SLM_OCR_REPORT", "SLM_OCR_WAIT_READY")

# How much less address space than an attempt the check at startup runs with
# (C73, C81): a parse of two or more pages takes about 0.5 GiB more than the
# check's one run of the layout model.
CHECK_HEADROOM = 768 * 1024**2

_MAX_AT_ONCE = 10_000
_MAX_SECONDS = 2**32 - 1
_MAX_COUNT = 2**32 - 1
_MAX_SIZE = 2**63 - 1

_DIGITS = re.compile(r"[0-9]+")
_KEY_PREFIX = re.compile(r"[A-Za-z0-9_.:-]+")


class ConfigError(Exception):
    """A variable whose value cannot be used."""


@dataclass(frozen=True)
class RedisServer:
    """The job store's server, as ``WORKER_REDIS_URL`` names it. The URL may
    hold a password, so no user or password is shown."""

    host: str = "127.0.0.1"
    port: int = 6379
    path: str | None = None
    """A Unix socket's path, in place of the host and port."""

    db: int = 0
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Config:
    """The worker's configuration. ``load_config`` is what checks it. Times are
    in seconds, sizes in bytes."""

    redis: RedisServer
    key_prefix: str
    job_ttl: int
    max_jobs: int
    job_timeout: int
    job_memory: int
    max_result_bytes: int
    max_attempts: int
    heartbeat: int
    claim_idle: int
    dead_letter_maxlen: int
    shutdown_timeout: int
    listen_addr: tuple[str, int]
    parser: str
    pipeline: PipelineConfig


# The messages of the URL never quote the value: it may hold a password.
_NOT_A_URL = (
    "is not a URL of a Redis-compatible server, as in redis://host:6379 or "
    "unix:///run/valkey.sock"
)


def _database(text: str) -> int:
    if not _DIGITS.fullmatch(text):
        raise ValueError("its database is not a number")
    return int(text)


def _redis_url(value: str) -> RedisServer:
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ValueError(f"{_NOT_A_URL}; its host or port cannot be read") from None
    if url.scheme in ("rediss", "valkeys"):
        raise ValueError("TLS is not built in, so rediss:// is refused")
    if url.scheme in ("unix", "redis+unix", "valkey+unix"):
        return _unix_socket(url.netloc, url.path, url.query, url.fragment)
    if url.scheme not in ("redis", "valkey"):
        raise ValueError(_NOT_A_URL)
    if url.query or url.fragment:
        raise ValueError("takes no query or fragment")
    if not url.hostname:
        raise ValueError(f"{_NOT_A_URL}; it has no host")
    if port == 0:
        raise ValueError("its port is not between 1 and 65535")
    path = url.path.removeprefix("/")
    return RedisServer(
        host=url.hostname,
        port=6379 if port is None else port,
        db=_database(path) if path else 0,
        username=unquote(url.username) if url.username else None,
        password=unquote(url.password) if url.password else None,
    )


def _unix_socket(netloc: str, path: str, query: str, fragment: str) -> RedisServer:
    if netloc or not path or fragment:
        raise ValueError("a Unix socket's URL holds a path, as unix:///run/valkey.sock")
    parameters = parse_qs(query, keep_blank_values=True)
    if not parameters.keys() <= {"db", "user", "pass"}:
        raise ValueError("a Unix socket's URL takes only db, user and pass")
    last = {name: values[-1] for name, values in parameters.items()}
    return RedisServer(
        path=unquote(path),
        db=_database(last["db"]) if "db" in last else 0,
        username=last.get("user"),
        password=last.get("pass"),
    )


def _whole(most: int) -> Callable[[str], int]:
    """A whole number from 1 to ``most``, in ASCII digits."""

    def parse(value: str) -> int:
        if _DIGITS.fullmatch(value) and 1 <= int(value) <= most:
            return int(value)
        raise ValueError(f"{value!r} is not a whole number from 1 to {most}")

    return parse


_seconds = _whole(_MAX_SECONDS)
_at_once = _whole(_MAX_AT_ONCE)
_count = _whole(_MAX_COUNT)
_size = _whole(_MAX_SIZE)


def _job_memory(value: str) -> int:
    """A size that leaves the check at startup an address space."""
    size = _size(value)
    if size > CHECK_HEADROOM:
        return size
    raise ValueError(
        f"{size} bytes are too few: the check at startup runs with "
        f"{CHECK_HEADROOM // 1024**2} MiB less, which would leave it nothing"
    )


def _key_prefix(value: str) -> str:
    if _KEY_PREFIX.fullmatch(value):
        return value
    raise ValueError(
        f"{value!r} is not one or more of the letters A to Z, digits, `_`, `.`, `:` "
        "and `-`"
    )


def _listen_addr(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    host = host.removeprefix("[").removesuffix("]")
    if host and _DIGITS.fullmatch(port) and int(port) <= 65535:
        return host, int(port)
    raise ValueError(f"{value!r} is not a host and a port, as in 127.0.0.1:8081")


def _program(value: str) -> str:
    if value:
        return value
    raise ValueError("is empty, and names a program")


def load_config(environ: Mapping[str, str]) -> Config:
    """The configuration in ``environ``; ``ConfigError`` for the first value that
    cannot be used."""

    def read[T](variable: str, parse: Callable[[str], T], default: T) -> T:
        value = environ.get(variable)
        if value is None:
            return default
        try:
            return parse(value)
        except ValueError as error:
            raise ConfigError(f"{variable}: {error}") from None

    heartbeat = read("WORKER_HEARTBEAT", _seconds, 10)
    claim_idle = read("WORKER_CLAIM_IDLE", _seconds, 60)
    if claim_idle < 3 * heartbeat:
        raise ConfigError(
            f"WORKER_CLAIM_IDLE: {claim_idle} is less than three times "
            f"WORKER_HEARTBEAT, {heartbeat}"
        )
    try:
        pipeline = read_options(environ, ignored=NOT_APPLICABLE).config
    except SettingsError as error:
        raise ConfigError(str(error)) from None
    return Config(
        redis=read(
            "WORKER_REDIS_URL", _redis_url, RedisServer(host="127.0.0.1", port=16379)
        ),
        key_prefix=read("WORKER_KEY_PREFIX", _key_prefix, "slm-ocr"),
        job_ttl=read("WORKER_JOB_TTL", _seconds, 86400),
        max_jobs=read("WORKER_MAX_JOBS", _at_once, 1),
        job_timeout=read("WORKER_JOB_TIMEOUT", _seconds, 1800),
        job_memory=read("WORKER_JOB_MEMORY", _job_memory, 6 * 1024**3),
        max_result_bytes=read("WORKER_MAX_RESULT_BYTES", _size, 16 * 1024**2),
        max_attempts=read("WORKER_MAX_ATTEMPTS", _count, 3),
        heartbeat=heartbeat,
        claim_idle=claim_idle,
        dead_letter_maxlen=read("WORKER_DEAD_LETTER_MAXLEN", _size, 10_000),
        shutdown_timeout=read("WORKER_SHUTDOWN_TIMEOUT", _seconds, 25),
        listen_addr=read("WORKER_LISTEN_ADDR", _listen_addr, ("127.0.0.1", 8081)),
        parser=read("WORKER_PARSER", _program, "slm-ocr-parse-job"),
        pipeline=pipeline,
    )
