"""The worker's configuration: ``WORKER_*`` variables of its own, and the
pipeline's ``SLM_OCR_*`` ones, read as ``slm-ocr parse`` reads them (C83)."""

import pytest

from slm_ocr.pipeline import cli
from slm_ocr_worker.config import Config, ConfigError, RedisServer, load_config

# What the pipeline cannot do without.
PIPELINE = {
    "SLM_OCR_ENGINE_URL": "http://127.0.0.1:18000",
    "SLM_OCR_MODEL": "test/recogniser",
    "SLM_OCR_PROFILE": "glm-ocr",
}


# What the URLs of the tests hold before the `@`: nothing secret.
IN_URL = "p@ss"
IN_QUERY = "secret"


def load(**variables: str) -> Config:
    return load_config(PIPELINE | variables)


def test_the_defaults_are_those_of_the_breakdown() -> None:
    config = load()

    assert config.redis == RedisServer(host="127.0.0.1", port=16379)
    assert config.key_prefix == "slm-ocr"
    assert config.job_ttl == 86400
    assert config.max_jobs == 1
    assert config.job_timeout == 1800
    assert config.job_memory == 6 * 1024**3
    assert config.max_result_bytes == 16 * 1024**2
    assert config.max_attempts == 3
    assert config.heartbeat == 10
    assert config.claim_idle == 60
    assert config.dead_letter_maxlen == 10_000
    assert config.shutdown_timeout == 25
    assert config.listen_addr == ("127.0.0.1", 8081)
    assert config.parser == "slm-ocr-parse-job"


def test_every_worker_variable_is_read() -> None:
    config = load(
        WORKER_REDIS_URL="valkey://worker:p%40ss@store.internal:6400/4",
        WORKER_KEY_PREFIX="jobs:test-1",
        WORKER_JOB_TTL="60",
        WORKER_MAX_JOBS="4",
        WORKER_JOB_TIMEOUT="90",
        WORKER_JOB_MEMORY="1073741824",
        WORKER_MAX_RESULT_BYTES="1000",
        WORKER_MAX_ATTEMPTS="5",
        WORKER_HEARTBEAT="2",
        WORKER_CLAIM_IDLE="6",
        WORKER_DEAD_LETTER_MAXLEN="100",
        WORKER_SHUTDOWN_TIMEOUT="7",
        WORKER_LISTEN_ADDR="[::1]:9000",
        WORKER_PARSER="/usr/local/bin/parse",
    )

    assert config.redis == RedisServer(
        host="store.internal",
        port=6400,
        db=4,
        username="worker",
        password=IN_URL,
    )
    assert config.key_prefix == "jobs:test-1"
    assert config.job_ttl == 60
    assert config.max_jobs == 4
    assert config.job_timeout == 90
    assert config.job_memory == 1073741824
    assert config.max_result_bytes == 1000
    assert config.max_attempts == 5
    assert config.heartbeat == 2
    assert config.claim_idle == 6
    assert config.dead_letter_maxlen == 100
    assert config.shutdown_timeout == 7
    assert config.listen_addr == ("::1", 9000)
    assert config.parser == "/usr/local/bin/parse"


@pytest.mark.parametrize(
    ("url", "server"),
    [
        ("redis://store", RedisServer(host="store", port=6379)),
        ("redis://store/", RedisServer(host="store", port=6379)),
        (
            "redis://:secret@store:1/0",
            RedisServer(host="store", port=1, password=IN_QUERY),
        ),
        ("unix:///run/valkey.sock", RedisServer(path="/run/valkey.sock")),
        # Percent-encoded, as the API's client reads it too.
        ("unix:///run/my%20valkey.sock", RedisServer(path="/run/my valkey.sock")),
        (
            "redis+unix:///run/valkey.sock?db=2&user=w&pass=secret",
            RedisServer(path="/run/valkey.sock", db=2, username="w", password=IN_QUERY),
        ),
    ],
)
def test_the_job_stores_url_names_a_server(url: str, server: RedisServer) -> None:
    assert load(WORKER_REDIS_URL=url).redis == server


def test_the_job_stores_password_is_not_shown() -> None:
    config = load(WORKER_REDIS_URL="redis://name:hunter2@store:6379")

    assert "hunter2" not in repr(config)
    assert "name" not in repr(config.redis)


# Each variable, a value it refuses, and part of why.
REFUSED = [
    ("WORKER_REDIS_URL", "http://store", "redis://"),
    ("WORKER_REDIS_URL", "rediss://store", "TLS"),
    ("WORKER_REDIS_URL", "valkeys://store", "TLS"),
    ("WORKER_REDIS_URL", "redis://", "host"),
    ("WORKER_REDIS_URL", "redis://store:0", "port"),
    ("WORKER_REDIS_URL", "redis://store:many", "port"),
    ("WORKER_REDIS_URL", "redis://[::1", "URL"),
    ("WORKER_REDIS_URL", "redis://store/first", "database"),
    ("WORKER_REDIS_URL", "redis://store?decode_responses=true", "query"),
    ("WORKER_REDIS_URL", "redis://store#1", "query"),
    ("WORKER_REDIS_URL", "unix://store/run/valkey.sock", "path"),
    ("WORKER_REDIS_URL", "unix://", "path"),
    ("WORKER_REDIS_URL", "unix:///run/valkey.sock?db=x", "database"),
    ("WORKER_REDIS_URL", "unix:///run/valkey.sock?socket_timeout=1", "db, user"),
    ("WORKER_KEY_PREFIX", "jobs test", "letters"),
    ("WORKER_JOB_TTL", "0", "whole number"),
    ("WORKER_JOB_TTL", "1.5", "whole number"),
    ("WORKER_MAX_JOBS", "0", "whole number"),
    ("WORKER_MAX_JOBS", "10001", "10000"),
    ("WORKER_JOB_TIMEOUT", "-1", "whole number"),
    ("WORKER_JOB_MEMORY", "4GiB", "whole number"),
    # The check at startup would be left with no address space.
    ("WORKER_JOB_MEMORY", "805306368", "768 MiB"),
    ("WORKER_MAX_RESULT_BYTES", " 5", "whole number"),
    ("WORKER_MAX_ATTEMPTS", "0", "whole number"),
    ("WORKER_HEARTBEAT", "+1", "whole number"),
    ("WORKER_CLAIM_IDLE", "1_000", "whole number"),
    ("WORKER_DEAD_LETTER_MAXLEN", "0", "whole number"),
    ("WORKER_SHUTDOWN_TIMEOUT", "\u0663", "whole number"),
    ("WORKER_LISTEN_ADDR", "8081", "host and a port"),
    ("WORKER_LISTEN_ADDR", ":8081", "host and a port"),
    ("WORKER_LISTEN_ADDR", "localhost:70000", "host and a port"),
]

VARIABLES = (
    "WORKER_REDIS_URL",
    "WORKER_KEY_PREFIX",
    "WORKER_JOB_TTL",
    "WORKER_MAX_JOBS",
    "WORKER_JOB_TIMEOUT",
    "WORKER_JOB_MEMORY",
    "WORKER_MAX_RESULT_BYTES",
    "WORKER_MAX_ATTEMPTS",
    "WORKER_HEARTBEAT",
    "WORKER_CLAIM_IDLE",
    "WORKER_DEAD_LETTER_MAXLEN",
    "WORKER_SHUTDOWN_TIMEOUT",
    "WORKER_LISTEN_ADDR",
    "WORKER_PARSER",
)


def test_a_job_memory_that_leaves_the_check_an_address_space_is_taken() -> None:
    assert load(WORKER_JOB_MEMORY="805306369").job_memory == 805306369


@pytest.mark.parametrize(("variable", "value", "why"), REFUSED)
def test_a_value_that_cannot_be_used_is_refused_by_name(
    variable: str, value: str, why: str
) -> None:
    with pytest.raises(ConfigError) as refused:
        load(**{variable: value})

    message = str(refused.value)
    assert message.startswith(f"{variable}: ")
    assert why in message


@pytest.mark.parametrize("variable", VARIABLES)
def test_an_empty_value_is_refused_not_taken_as_the_default(variable: str) -> None:
    with pytest.raises(ConfigError) as refused:
        load(**{variable: ""})

    assert str(refused.value).startswith(f"{variable}: ")


@pytest.mark.parametrize(
    "url", ["redis://u:hunter2@store:0", "rediss://u:hunter2@store", "hunter2"]
)
def test_a_refused_url_is_not_quoted(url: str) -> None:
    with pytest.raises(ConfigError) as refused:
        load(WORKER_REDIS_URL=url)

    assert "hunter2" not in str(refused.value)


@pytest.mark.parametrize(("heartbeat", "claim_idle"), [("10", "29"), ("21", "60")])
def test_the_claim_idle_time_is_at_least_three_heartbeats(
    heartbeat: str, claim_idle: str
) -> None:
    with pytest.raises(ConfigError) as refused:
        load(WORKER_HEARTBEAT=heartbeat, WORKER_CLAIM_IDLE=claim_idle)

    message = str(refused.value)
    assert message.startswith("WORKER_CLAIM_IDLE: ")
    assert "WORKER_HEARTBEAT" in message


def test_three_heartbeats_are_enough() -> None:
    assert load(WORKER_HEARTBEAT="20", WORKER_CLAIM_IDLE="60").claim_idle == 60


def test_the_pipeline_is_configured_by_the_commands_variables() -> None:
    config = load(
        SLM_OCR_SHAPE="single-stage",
        SLM_OCR_MAX_PAGES="10",
        SLM_OCR_CONCURRENCY="4",
        SLM_OCR_ENGINE_HEADERS="Modal-Key: k\nX-Return-Error: 500",
        SLM_OCR_READ_TIMEOUT="7",
    ).pipeline

    assert config.engine.base_url == "http://127.0.0.1:18000"
    assert config.engine.model == "test/recogniser"
    assert config.recognition.profile == "glm-ocr"
    assert config.shape == "single-stage"
    assert config.documents.max_pages == 10
    assert config.concurrency == 4
    assert config.engine.headers["X-Return-Error"].get_secret_value() == "500"
    assert config.engine.read_timeout == 7


def test_the_commands_report_and_wait_do_not_apply_to_the_worker() -> None:
    # Whatever they hold: the report is always logged, and the worker always
    # waits.
    load(SLM_OCR_REPORT="perhaps", SLM_OCR_WAIT_READY="soon")


@pytest.mark.parametrize(
    "bad",
    [
        {"SLM_OCR_DPI": "high"},
        {"SLM_OCR_ENGINE_URL": "ftp://engine"},
        {"SLM_OCR_ENGINE_URL": ""},
        {"SLM_OCR_PROFILE": "no-such-profile"},
        {"SLM_OCR_CONCURRENCY": "0"},
        {"SLM_OCR_SHAPE": "three-stage"},
        {"SLM_OCR_ENGINE_HEADERS": "no colon"},
        {"SLM_OCR_OVERALL_TIMEOUT": "inf"},
    ],
    ids=lambda bad: next(iter(bad)),
)
def test_a_bad_pipeline_setting_gives_the_message_the_command_gives(
    bad: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in cli.VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in (PIPELINE | bad).items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["parse", "document.pdf"])
    assert stopped.value.code == 2
    said = capsys.readouterr().err.splitlines()[-1]
    command = said.removeprefix("slm-ocr parse: error: ")
    assert command != said

    with pytest.raises(ConfigError) as refused:
        load_config(PIPELINE | bad)

    assert str(refused.value) == command
