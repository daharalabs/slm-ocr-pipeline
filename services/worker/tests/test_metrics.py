"""The worker's metrics (C84): what a worker that runs counts and times, read as
a scraper reads them."""

import asyncio
import re
from pathlib import Path
from typing import get_args

import redis
from prometheus_client.parser import text_string_to_metric_families

from http_support import samples
from loop_support import (
    RESULT,
    Engine,
    ScriptedParser,
    play,
    settings,
    until,
    working,
)
from slm_ocr.pipeline.report import ParseReport, StageSeconds
from slm_ocr_worker.metrics import Ending, Metrics
from slm_ocr_worker.parsing import (
    DocumentFault,
    Parsed,
    ParseFailed,
    Unanswered,
)
from slm_ocr_worker.store import Entry, JobStore
from store_support import Rigged, rigged
from worker_support import (
    STREAM,
    Server,
    drained,
    idle_for,
    pending,
    record,
    status,
    submit,
    taken_by,
)

ENDINGS = [
    "succeeded",
    "partial",
    "failed",
    "dead_lettered",
    "handed_back",
    "left_pending",
    "lost",
    "gone",
]
STAGES = ["open", "triage", "rasterise", "layout", "crop", "recognise", "assemble"]


def report(*, pages: int, requests: int, retries: int) -> ParseReport:
    return ParseReport(
        package_version="0.4.0",
        profile="glm-ocr",
        layout_model_revision=None,
        configuration={},
        seconds=StageSeconds(
            open=1,
            triage=2,
            rasterise=3,
            layout=4,
            crop=5,
            recognise=6,
            assemble=7,
            total=20,
        ),
        pages=pages,
        regions=0,
        recognition_requests=requests,
        retries=retries,
        failures=(),
        triage=(),
    )


def read(metrics: Metrics, name: str, **labels: str) -> float:
    """The value of the sample ``slm_ocr_worker_<name>`` with ``labels``."""
    found = samples(metrics.exposition().decode())
    return found[(f"slm_ocr_worker_{name}", tuple(sorted(labels.items())))]


def ended(metrics: Metrics) -> dict[str, float]:
    """How many attempts ended each way, the ways none ended left out."""
    counts = {
        ending: read(metrics, "attempts_ended_total", ending=ending)
        for ending in ENDINGS
    }
    return {ending: count for ending, count in counts.items() if count}


def test_every_series_is_there_before_anything_happened() -> None:
    metrics = Metrics()

    text = metrics.exposition().decode()

    assert ended(metrics) == {}
    for ending in ENDINGS:
        assert read(metrics, "attempt_seconds_count", ending=ending) == 0
    for stage in STAGES:
        assert read(metrics, "stage_seconds_count", stage=stage) == 0
    for name in (
        "attempts_running",
        "entries_taken_back_total",
        "pages_total",
        "recognition_requests_total",
        "recognition_retries_total",
        "heartbeats_entry_gone_total",
        "engine_ready",
    ):
        assert read(metrics, name) == 0
    families = list(text_string_to_metric_families(text))
    assert all(family.name.startswith("slm_ocr_worker_") for family in families)
    assert all(family.documentation for family in families)


def test_attempts_are_counted_by_how_they_ended(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    for job_id in ("ok", "part", "bad", "crash"):
        submit(valkey, job_id)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["ok"] = Parsed(
            "succeeded", RESULT, report(pages=2, requests=5, retries=1)
        )
        parser.answers["part"] = Parsed(
            "partial", RESULT, report(pages=3, requests=7, retries=2)
        )
        parser.answers["bad"] = ParseFailed(
            "unreadable_document",
            "it cannot be read",
            report(pages=0, requests=0, retries=0),
        )
        parser.answers["crash"] = DocumentFault("crashed", "it crashed")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="1")
        async with working(config, parser, metrics=metrics) as running:
            await until(lambda: drained(valkey))
            assert read(metrics, "attempts_running") == 0
            assert read(metrics, "engine_ready") == 1
            parser.hold("held")
            submit(valkey, "held")
            await until(lambda: "held" in parser.parsed)
            assert read(metrics, "attempts_running") == 1
            running.stop.request()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert ended(metrics) == {
        "succeeded": 1,
        "partial": 1,
        "failed": 1,
        "dead_lettered": 1,
        "handed_back": 1,
    }
    for ending in ended(metrics):
        assert read(metrics, "attempt_seconds_count", ending=ending) == 1
    # The one that was held until the shutdown's deadline.
    assert 1 <= read(metrics, "attempt_seconds_sum", ending="handed_back") < 5
    # One observation per attempt whose parse reported, of each stage.
    for seconds, stage in enumerate(STAGES, start=1):
        assert read(metrics, "stage_seconds_count", stage=stage) == 3
        assert read(metrics, "stage_seconds_sum", stage=stage) == 3 * seconds
    assert read(metrics, "pages_total") == 5
    assert read(metrics, "recognition_requests_total") == 12
    assert read(metrics, "recognition_retries_total") == 3
    assert read(metrics, "attempts_running") == 0
    assert read(metrics, "entries_taken_back_total") == 0


def test_nothing_of_a_job_or_its_document_is_in_the_metrics(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey, "job-secret-1")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-secret-1"] = ParseFailed(
            "unreadable_document",
            "what the message says",
            report(pages=1, requests=1, retries=0),
        )
        async with working(settings(valkey_url, engine), parser, metrics=metrics):
            await until(lambda: drained(valkey))

    play(scenario())

    text = metrics.exposition().decode()
    for secret in ("job-secret-1", "%PDF", "what the message says", engine.url):
        assert secret not in text
    labels = {name for _, pairs in samples(text) for name, _ in pairs}
    assert labels == {"ending", "stage", "le"}


def test_an_attempt_that_failed_and_is_to_be_taken_back_is_left_pending(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey, "lost-process")
    submit(valkey, "raises")

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["lost-process"] = Unanswered("it was killed")
        parser.answers["raises"] = RuntimeError("what the parser says")
        async with working(settings(valkey_url, engine), parser, metrics=metrics):
            await until(lambda: ended(metrics).get("left_pending") == 2)
            assert read(metrics, "attempts_running") == 0

    play(scenario())

    assert ended(metrics) == {"left_pending": 2}


def test_a_fault_of_the_workers_own_leaves_the_attempt_pending(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)

    async def scenario() -> None:
        async with working(
            settings(valkey_url, engine),
            ScriptedParser(),
            store_class=Rigged,
            metrics=metrics,
        ) as running:
            rigged(running).failing["start"] = RuntimeError("a fault")
            await until(lambda: ended(metrics) == {"left_pending": 1})

    play(scenario())


def test_a_job_with_nothing_left_to_do_is_counted_as_gone(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    # One whose record is gone when it is taken, one when its parse ends, and one
    # that another has finished already.
    submit(valkey, "before")
    valkey.delete(record("before"))
    submit(valkey, "finished")
    valkey.hset(record("finished"), "status", "succeeded")
    submit(valkey, "during")

    async def scenario() -> None:
        parser = ScriptedParser()
        gate = parser.hold("during")
        async with working(settings(valkey_url, engine), parser, metrics=metrics):
            await until(lambda: "during" in parser.parsed)
            valkey.delete(record("during"))
            gate.set()
            await until(lambda: drained(valkey))

    play(scenario())

    assert ended(metrics) == {"gone": 3}


def test_an_entry_delivered_too_often_of_a_finished_job_is_counted_as_gone(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)
    valkey.hset(record("job-1"), "status", "succeeded")
    valkey.xgroup_create(STREAM, "workers", id="0")
    taken_by(valkey, "stopped")
    [(entry_id, _, _, _)] = pending(valkey)
    idle_for(valkey, Entry(entry_id, {}), "stopped", 60)

    async def scenario() -> None:
        config = settings(valkey_url, engine, WORKER_MAX_ATTEMPTS="1")
        async with working(config, ScriptedParser(), metrics=metrics):
            await until(lambda: drained(valkey))

    play(scenario())

    assert ended(metrics) == {"gone": 1}


def test_an_entry_that_another_consumer_has_is_counted_as_lost(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="60"
        )
        async with working(config, parser, metrics=metrics):
            await until(lambda: parser.parsed)
            [(entry_id, _, _, _)] = pending(valkey)
            valkey.xclaim(STREAM, "workers", "other", 0, [entry_id])
            await until(lambda: parser.ended == ["job-1"])
            await until(lambda: ended(metrics) == {"lost": 1})

    play(scenario())

    assert read(metrics, "heartbeats_entry_gone_total") == 1


def test_a_heartbeat_that_finds_the_entry_the_worker_just_finished_is_not_counted(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    class SlowToHear(JobStore):
        """The reply to a finish comes after the next heartbeat."""

        async def finish(self, *arguments: object, **named: object) -> str:
            answer = await super().finish(*arguments, **named)  # pyright: ignore[reportArgumentType]
            await asyncio.sleep(1.5)
            return answer

    metrics = Metrics()
    submit(valkey)

    async def scenario() -> None:
        config = settings(
            valkey_url, engine, WORKER_HEARTBEAT="1", WORKER_CLAIM_IDLE="60"
        )
        async with working(
            config, ScriptedParser(), store_class=SlowToHear, metrics=metrics
        ):
            await until(lambda: ended(metrics) == {"succeeded": 1})

    play(scenario())

    assert read(metrics, "heartbeats_entry_gone_total") == 0


def test_an_entry_taken_back_is_counted(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)
    valkey.xgroup_create(STREAM, "workers", id="0")
    taken_by(valkey, "stopped")
    [(entry_id, _, _, _)] = pending(valkey)
    idle_for(valkey, Entry(entry_id, {}), "stopped", 60)

    async def scenario() -> None:
        async with working(
            settings(valkey_url, engine), ScriptedParser(), metrics=metrics
        ):
            await until(lambda: status(valkey) == "succeeded")

    play(scenario())

    assert read(metrics, "entries_taken_back_total") == 1


def test_the_entry_a_stopping_worker_hands_back_from_its_read_is_counted(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()

    async def scenario() -> None:
        config = settings(valkey_url, engine)
        async with working(config, ScriptedParser(), metrics=metrics) as running:
            await until(lambda: valkey.info("clients")["blocked_clients"] == 1)
            running.stop.request()
            submit(valkey)
            async with asyncio.timeout(5):
                await running.task

    play(scenario())

    assert ended(metrics) == {"handed_back": 1}


def test_a_hand_back_that_cannot_be_made_leaves_the_attempt_pending(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.hold("job-1")
        config = settings(valkey_url, engine, WORKER_SHUTDOWN_TIMEOUT="1")
        async with working(
            config, parser, store_class=Rigged, metrics=metrics
        ) as running:
            await until(lambda: parser.parsed)
            # The job store is away for longer than a stop waits.
            rigged(running).failing["release"] = redis.ConnectionError("gone")
            running.stop.request()
            async with asyncio.timeout(10):
                await running.task

    play(scenario())

    assert ended(metrics) == {"left_pending": 1}


def test_a_job_handed_back_after_its_parse_and_taken_on_again_counts_twice(
    valkey: Server, valkey_url: str, engine: Engine
) -> None:
    metrics = Metrics()
    submit(valkey)

    async def scenario() -> None:
        parser = ScriptedParser()
        parser.answers["job-1"] = Parsed("partial", RESULT)
        gate = parser.hold("job-1")
        async with working(settings(valkey_url, engine), parser, metrics=metrics):
            await until(lambda: parser.parsed)
            engine.status = 503
            gate.set()
            await until(lambda: ended(metrics) == {"handed_back": 1})
            assert read(metrics, "engine_ready") == 0
            engine.status = 200
            await until(lambda: status(valkey) == "partial")

    play(scenario())

    assert ended(metrics) == {"handed_back": 1, "partial": 1}


def test_the_worker_s_page_names_every_metric_and_every_ending() -> None:
    page = (Path(__file__).resolve().parents[3] / "docs" / "worker.md").read_text(
        encoding="utf-8"
    )
    text = Metrics().exposition().decode()
    listed = dict(
        re.findall(r"^\| `(slm_ocr_worker_\w+)` \| (\w+) \|", page, re.MULTILINE)
    )
    exported = dict(re.findall(r"^# TYPE (\S+) (\S+)$", text, re.MULTILINE))

    assert listed == exported
    assert set(ENDINGS) == set(get_args(Ending))
    for ending in ENDINGS:
        assert f"`{ending}`" in page
    for stage in STAGES:
        assert f"`{stage}`" in page
