"""``parse`` with the real parse process and the engine **simulator**: the three
outcomes of the contract suite, set up as C183 sets them, a job's status while
the engine is stopped, and no token in anything ``parse`` writes."""

import asyncio
import json
import logging
import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from fake_dict import FakeDict
from layout_model_support import REQUIRE_LAYOUT_MODEL_VARIABLE
from simulator_support import (
    MODEL,
    REQUIRE_VARIABLE,
    Simulator,
    running_simulator,
    why_docker_is_unavailable,
)
from slm_ocr.pipeline import models
from slm_ocr_modal.target.jobs import JobRecord, JobStatus
from slm_ocr_modal.target.parse import Limits, parse_body
from slm_ocr_modal.target.store import Store
from slm_ocr_worker.logs import JsonFormatter

JOB = "0b6a3f0e-8f53-4f43-9c1e-2a1f0f6d9d11"
REPOSITORY = Path(__file__).parents[3]
# Two pages with a text layer and regions for the recogniser.
DOCUMENT = REPOSITORY / "contracts/examples/documents/two-page-text.pdf"


# The fixtures have the names they have for the core's tests, whose hook marks
# by them the tests that need Docker or the model.


@pytest.fixture(scope="module")
def docker() -> None:
    """Docker, to run the simulator with."""
    reason = why_docker_is_unavailable()
    if reason is not None:
        message = f"Docker is not available, so the simulator cannot start: {reason}"
        if os.environ.get(REQUIRE_VARIABLE) == "1":
            pytest.fail(f"{message} ({REQUIRE_VARIABLE}=1)", pytrace=False)
        pytest.skip(message)


def a_free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture(scope="module")
def simulator(
    docker: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Simulator]:
    """A simulator whose port is the same after it is stopped and started."""
    override = tmp_path_factory.mktemp("compose") / "port.yaml"
    override.write_text(
        "services:\n  simulator:\n"
        f'    ports: !override ["127.0.0.1:{a_free_port()}:8000"]\n'
    )
    with running_simulator(override) as running:
        yield running


@pytest.fixture(scope="module")
def layout_weights() -> Path:
    """The directory of the layout model's weights (``just fetch-models``)."""
    try:
        return models.check_layout_model()
    except models.MissingWeightsError as error:
        if os.environ.get(REQUIRE_LAYOUT_MODEL_VARIABLE) == "1":
            pytest.fail(f"{error} ({REQUIRE_LAYOUT_MODEL_VARIABLE}=1)", pytrace=False)
        pytest.skip(str(error))


def submitted() -> tuple[FakeDict, Store]:
    """A store with one job, submitted as ``api`` submits one."""
    fake = FakeDict()
    store = Store(fake)
    assert store.create(JOB)
    store.write_document(JOB, DOCUMENT.read_bytes())
    store.write_call(JOB, "fc-1")
    return fake, store


def container(url: str, layout_weights: Path, **variables: str) -> dict[str, str]:
    """The environment of the function's container."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "SLM_OCR_MODELS_DIR": str(layout_weights.parents[1]),
        "SLM_OCR_ENGINE_URL": url,
        "SLM_OCR_MODEL": MODEL,
        "SLM_OCR_PROFILE": "glm-ocr",
    } | variables


async def parse(
    environ: dict[str, str], store: Store, *, limits: Limits | None = None
) -> None:
    async with parse_body(environ, store, simulator=True, limits=limits) as body:
        await body.run(JOB)


def read(store: Store) -> JobRecord:
    record = store.read(JOB)
    assert record is not None
    return record


@pytest.mark.parametrize(
    ("variables", "status"),
    [
        ({}, JobStatus.SUCCEEDED),
        ({"SLM_OCR_MAX_TOKENS": "2500"}, JobStatus.PARTIAL),
        (
            {"SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": "X-Return-Error: 500"},
            JobStatus.FAILED,
        ),
    ],
    ids=["succeeded", "partial", "failed"],
)
def test_each_outcome_of_the_contract_suite(
    simulator: Simulator,
    layout_weights: Path,
    variables: dict[str, str],
    status: JobStatus,
) -> None:
    _, store = submitted()

    asyncio.run(parse(container(simulator.url, layout_weights, **variables), store))

    record = read(store)
    assert record.status is status
    assert record.attempts == 1
    assert store.read_document(JOB) is None
    result = store.read_result(JOB)
    if status is JobStatus.FAILED:
        assert result is None
    else:
        assert result is not None
        assert len(json.loads(result)["pages"]) == 2


def test_no_token_is_in_a_log_line_a_record_or_a_result(
    simulator: Simulator,
    layout_weights: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="slm_ocr_modal")
    caplog.set_level(logging.INFO)
    written: list[str] = []
    # A parse that succeeds, and one whose every recognition is refused.
    for extra in ("X-Test: planted-extra", "X-Return-Error: 500\nX-Test: planted-x"):
        fake, store = submitted()
        environ = container(
            simulator.url,
            layout_weights,
            SLM_OCR_ENGINE_HEADERS="Modal-Key: planted-key\n"
            "Modal-Secret: planted-secret",
            SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS=extra,
        )
        asyncio.run(parse(environ, store))
        assert read(store).status.finished
        written += [
            value if isinstance(value, str) else value.decode(errors="replace")
            for value in fake.values.values()
        ]

    # Every line, those the parse processes wrote to standard error too.
    lines = [JsonFormatter().format(record) for record in caplog.records]
    assert any("the parse answered failed" in line for line in lines)
    for text in lines + written:
        assert "planted" not in text
    # Nor the engine's URL, outside the lines of the HTTP client, which
    # `logs.configure` leaves out of a service's log.
    ours = [
        JsonFormatter().format(record)
        for record in caplog.records
        if record.name.partition(".")[0] not in ("httpx", "httpcore")
    ]
    for text in ours + written:
        assert simulator.url not in text


def test_a_job_is_queued_while_the_engine_is_stopped_and_running_once_it_is_ready(
    simulator: Simulator, layout_weights: Path
) -> None:
    _, store = submitted()

    async def scenario() -> list[JobStatus]:
        simulator.kill()
        parsing = asyncio.create_task(
            parse(
                container(simulator.url, layout_weights),
                store,
                limits=Limits(ask_every=0.1),
            )
        )
        seen: list[JobStatus] = []
        # Longer than several questions of the engine.
        await asyncio.sleep(1)
        seen.append(read(store).status)
        assert await asyncio.to_thread(simulator.restart) == simulator.url
        while not parsing.done():
            status = read(store).status
            if status != seen[-1]:
                seen.append(status)
            await asyncio.sleep(0.01)
        await parsing
        return [*seen, read(store).status]

    seen = asyncio.run(scenario())

    assert list(dict.fromkeys(seen)) == [
        JobStatus.QUEUED,
        JobStatus.RUNNING,
        JobStatus.SUCCEEDED,
    ]


def test_a_job_fails_when_the_engine_does_not_answer_within_the_wait(
    simulator: Simulator, layout_weights: Path
) -> None:
    _, store = submitted()
    simulator.kill()
    try:
        asyncio.run(
            parse(
                container(simulator.url, layout_weights),
                store,
                limits=Limits(engine_wait=1, ask_every=0.1),
            )
        )
    finally:
        simulator.restart()

    record = read(store)
    assert record.status is JobStatus.FAILED
    assert record.error is not None
    assert record.error.message == "The engine did not become ready in time."
    assert record.started_at is None
    assert store.read_document(JOB) is None
