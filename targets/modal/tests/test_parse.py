"""The body of the ``parse`` function: what it does with a job, attempt by
attempt, against the store over a fake Dict, a parser that answers as a test
says and a stand-in engine."""

import asyncio
import json
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import JsonValue

from engine_server_support import Answer, Asked, engine_server
from fake_dict import FakeDict
from slm_ocr.engine import EngineRejectedError, EngineTimeoutError
from slm_ocr.pipeline.report import ParseReport, StageSeconds
from slm_ocr.pipeline.settings import SettingsError
from slm_ocr_modal.target.jobs import JobRecord, JobStatus
from slm_ocr_modal.target.parse import (
    Limits,
    ParseBody,
    parse_body,
    parse_environment,
)
from slm_ocr_modal.target.store import Store
from slm_ocr_worker.parsing import (
    Attempt,
    DocumentFault,
    NotStarted,
    Parsed,
    ParseFailed,
    ResultTooLarge,
    TimedOut,
    Unanswered,
)

JOB = "0b6a3f0e-8f53-4f43-9c1e-2a1f0f6d9d11"
DOCUMENT = b"%PDF-1.7"
RESULT = b'{"pages": []}'
START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)

# Short, so that a test that waits does not wait long.
QUICK = Limits(engine_wait=2.0, ask_every=0.01, ask_within=1.0, not_started_pause=0.01)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Parser:
    """Answers each attempt with the next of ``answers``, the last for all
    after it, once ``hold`` is over."""

    def __init__(self, *answers: Attempt | Exception) -> None:
        self.answers = list(answers) or [Parsed("succeeded", RESULT)]
        self.parsed: list[tuple[str, bytes]] = []
        self.hold = 0.0
        self.cancelled = 0
        self.on_parse: Callable[[], None] = lambda: None

    async def parse(self, job_id: str, document: bytes) -> Attempt:
        self.parsed.append((job_id, document))
        self.on_parse()
        try:
            await asyncio.sleep(self.hold)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Engine:
    """Ready, unless a test says otherwise: ``ready`` is what it answers each
    time it is asked, the last for all after it."""

    def __init__(self) -> None:
        self.ready = [True]
        self.waits: list[float] = []
        """The time each wait was given."""
        self.on_ask: Callable[[], None] = lambda: None

    def _answer(self) -> bool:
        self.on_ask()
        return self.ready.pop(0) if len(self.ready) > 1 else self.ready[0]

    async def wait_until_ready(self, *, timeout: float, interval: float) -> None:
        self.waits.append(timeout)
        try:
            async with asyncio.timeout(timeout):
                while not self._answer():
                    await asyncio.sleep(interval)
        except TimeoutError:
            raise EngineTimeoutError("not ready", attempts=1) from None

    async def ask_ready(self) -> str | None:
        return None if self._answer() else "loading"


class Target:
    """The store, its clock and a job submitted to it, as ``api`` leaves one."""

    def __init__(self) -> None:
        self.fake = FakeDict()
        self.clock = Clock()
        self.store = Store(self.fake, clock=self.clock)
        self.parser = Parser()
        self.engine = Engine()
        assert self.store.create(JOB)
        self.store.write_document(JOB, DOCUMENT)
        self.store.write_call(JOB, "fc-1")

    def run(self, *, stop_at: datetime | None = None, limits: Limits = QUICK) -> None:
        body = ParseBody(
            self.store,
            self.parser,
            self.engine,
            stop_at=stop_at,
            limits=limits,
            clock=self.clock,
        )
        asyncio.run(body.run(JOB), debug=True)


@pytest.fixture
def target() -> Target:
    return Target()


def test_a_parsed_job_ends_with_its_result_and_without_its_document(
    target: Target,
) -> None:
    target.run()

    record = target.store.read(JOB)
    assert record is not None
    assert record.status is JobStatus.SUCCEEDED
    assert record.attempts == 1
    assert record.started_at == START
    assert target.store.read_result(JOB) == RESULT
    assert target.store.read_document(JOB) is None
    assert target.parser.parsed == [(JOB, DOCUMENT)]


def test_a_finished_job_is_left_as_it_is(target: Target) -> None:
    target.store.fail(JOB, "it failed before")
    before = dict(target.fake.values)

    target.run()

    assert target.fake.values == before
    assert target.parser.parsed == []


def test_a_job_that_is_gone_is_left_alone(target: Target) -> None:
    target.store.delete(JOB)

    target.run()

    assert target.fake.values == {}
    assert target.parser.parsed == []


def test_an_unfinished_job_past_its_expiry_is_deleted_unparsed(
    target: Target,
) -> None:
    target.clock.now = START + timedelta(hours=24, seconds=1)

    target.run()

    assert target.fake.values == {}
    assert target.parser.parsed == []


def test_a_job_with_three_attempts_counted_fails_without_being_parsed(
    target: Target,
) -> None:
    target.store.write_attempts(JOB, 3)

    target.run()

    record = target.store.read(JOB)
    assert record is not None
    assert record.status is JobStatus.FAILED
    assert record.error is not None
    assert record.error.message == (
        "The job was given up on: every attempt at it failed."
    )
    assert record.attempts == 3
    assert target.parser.parsed == []
    assert target.store.read_document(JOB) is None


def ended(target: Target) -> JobRecord:
    """The record of the job, which has ended, its document gone."""
    record = target.store.read(JOB)
    assert record is not None
    assert record.status.finished
    assert target.store.read_document(JOB) is None
    return record


def message(record: JobRecord) -> str:
    assert record.status is JobStatus.FAILED
    assert record.error is not None
    return record.error.message


def test_a_partial_result_ends_the_job_partial(target: Target) -> None:
    target.parser = Parser(Parsed("partial", RESULT))

    target.run()

    assert ended(target).status is JobStatus.PARTIAL
    assert target.store.read_result(JOB) == RESULT


@pytest.mark.parametrize(
    ("attempt", "said"),
    [
        (
            ParseFailed("unreadable_document", "the document cannot be read"),
            "the document cannot be read",
        ),
        (ResultTooLarge("the result is larger"), "the result is larger"),
        (
            DocumentFault("crashed", "ended by SIGSEGV"),
            "The job was given up on: reading the document crashed the parser.",
        ),
        (
            DocumentFault("memory_limit", "refused an allocation"),
            "The job was given up on: the document needs more memory than a job "
            "may use.",
        ),
    ],
)
def test_an_ending_that_is_the_documents_ends_the_job_at_once(
    target: Target, attempt: Attempt, said: str
) -> None:
    target.parser = Parser(attempt)

    target.run()

    record = ended(target)
    assert message(record) == said
    assert record.attempts == 1
    assert len(target.parser.parsed) == 1


@pytest.mark.parametrize(
    "attempt",
    [
        TimedOut("the parse process did not answer"),
        Unanswered("the parse process exited"),
        RuntimeError("the parser broke"),
    ],
)
def test_a_counted_attempt_is_run_again_and_the_third_fails_the_job(
    target: Target, attempt: Attempt | Exception
) -> None:
    target.parser = Parser(attempt)

    target.run()

    record = ended(target)
    assert message(record) == "The job was given up on: every attempt at it failed."
    assert record.attempts == 3
    assert len(target.parser.parsed) == 3


def test_a_fault_of_the_parser_s_own_is_counted_whatever_the_engine_says(
    target: Target,
) -> None:
    target.parser = Parser(RuntimeError("boom"), Parsed("succeeded", RESULT))
    # Ready, then not to whoever asks next, then ready again.
    target.engine.ready = [True, False, True]

    target.run()

    record = ended(target)
    assert record.status is JobStatus.SUCCEEDED
    assert record.attempts == 2


def test_an_attempt_after_a_counted_one_may_succeed(target: Target) -> None:
    target.parser = Parser(Unanswered("exited"), Parsed("succeeded", RESULT))

    target.run()

    record = ended(target)
    assert record.status is JobStatus.SUCCEEDED
    assert record.attempts == 2


@pytest.mark.parametrize(
    "spoiled",
    [
        ParseFailed("processing_failed", "every element failed"),
        Parsed("partial", RESULT),
        TimedOut("no answer"),
        Unanswered("exited"),
    ],
)
def test_an_attempt_spoiled_by_an_engine_not_ready_is_not_counted(
    target: Target, spoiled: Attempt
) -> None:
    target.parser = Parser(spoiled, Parsed("succeeded", RESULT))
    # Ready, then not when asked after the attempt, then ready again.
    target.engine.ready = [True, False, True]

    target.run()

    record = ended(target)
    assert record.status is JobStatus.SUCCEEDED
    assert record.attempts == 1
    assert len(target.parser.parsed) == 2


class Flapping(Engine):
    """Ready whenever it is waited for, never ready when asked after an
    attempt."""

    async def wait_until_ready(self, *, timeout: float, interval: float) -> None:
        self.waits.append(timeout)

    async def ask_ready(self) -> str | None:
        return "loading"


class RanForEver(BaseException):
    """Not an ``Exception``, which ``parse`` would take as the parser's."""


def bounded(parser: Parser, *, at_most: int = 20) -> Parser:
    """``parser``, failing the test rather than running attempts for ever."""

    def look() -> None:
        if len(parser.parsed) > at_most:
            raise RanForEver

    parser.on_parse = look
    return parser


@pytest.mark.parametrize(
    ("attempt", "status", "said", "runs", "counted"),
    [
        (Parsed("partial", RESULT), JobStatus.PARTIAL, None, 3, 1),
        (
            ParseFailed("processing_failed", "every element failed"),
            JobStatus.FAILED,
            "every element failed",
            3,
            1,
        ),
        (
            TimedOut("no answer"),
            JobStatus.FAILED,
            "The job was given up on: every attempt at it failed.",
            5,
            3,
        ),
        (
            Unanswered("exited"),
            JobStatus.FAILED,
            "The job was given up on: every attempt at it failed.",
            5,
            3,
        ),
    ],
)
def test_one_call_runs_only_two_attempts_again_uncounted(
    target: Target,
    attempt: Attempt,
    status: JobStatus,
    said: str | None,
    runs: int,
    counted: int,
) -> None:
    target.engine = Flapping()
    target.parser = bounded(Parser(attempt))

    target.run()

    record = ended(target)
    assert record.status is status
    assert (None if record.error is None else record.error.message) == said
    assert len(target.parser.parsed) == runs
    assert record.attempts == counted
    assert (target.store.read_result(JOB) is None) == (status is JobStatus.FAILED)


OUT_OF_TIME = "The job was not finished in the time one call may take."


def takes(target: Target, parser: Parser, seconds: int) -> Parser:
    """``parser``, each attempt of which takes ``seconds`` of the clock."""

    def on_parse() -> None:
        target.clock.now += timedelta(seconds=seconds)

    parser.on_parse = on_parse
    return parser


def test_an_attempt_the_call_has_no_time_left_for_is_not_started(
    target: Target,
) -> None:
    # A flapping engine under attempts that each run out of their 1,800 s: two
    # uncounted, one counted, and no time left for another.
    target.engine = Flapping()
    target.parser = takes(target, Parser(TimedOut("no answer")), 1800)

    target.run()

    record = ended(target)
    assert message(record) == OUT_OF_TIME
    assert len(target.parser.parsed) == 3
    assert record.attempts == 1
    # Nor is the engine waited for, which would wake it for nothing.
    assert len(target.engine.waits) == 3
    assert target.clock.now - START < timedelta(seconds=7200)


@pytest.mark.parametrize(("seconds", "runs"), [(30, 3), (31, 2)])
def test_an_attempt_starts_only_with_its_whole_time_limit_left(
    target: Target, seconds: int, runs: int
) -> None:
    target.parser = takes(target, Parser(Unanswered("exited")), seconds)

    # The last start there is time for is 60 s after the call's.
    target.run(
        limits=replace(QUICK, call_timeout=100, call_margin=10, attempt_timeout=30)
    )

    assert len(target.parser.parsed) == runs


def test_the_wait_for_the_engine_comes_out_of_the_call_s_time(target: Target) -> None:
    def later() -> None:
        target.clock.now += timedelta(seconds=5101)

    target.engine.on_ask = later

    target.run()

    record = ended(target)
    assert message(record) == OUT_OF_TIME
    assert record.started_at is None
    assert target.parser.parsed == []


def test_the_call_s_time_starts_with_the_call_not_the_job(target: Target) -> None:
    target.clock.now = START + timedelta(hours=3)

    target.run()

    assert ended(target).status is JobStatus.SUCCEEDED


def test_a_parse_process_that_cannot_start_is_tried_three_times_uncounted(
    target: Target, caplog: pytest.LogCaptureFixture
) -> None:
    target.parser = Parser(
        NotStarted("the parse process 'slm-ocr-parse-job' could not be started")
    )

    target.run()

    record = ended(target)
    assert message(record) == "The service could not start its parser."
    assert record.attempts == 0
    assert len(target.parser.parsed) == 3
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "slm-ocr-parse-job" in str(vars(errors[0]))


def test_a_job_is_queued_until_the_engine_answers_ready(target: Target) -> None:
    seen: list[JobStatus] = []

    def look() -> None:
        record = target.store.read(JOB)
        assert record is not None
        seen.append(record.status)

    target.engine.ready = [False, False, False, True]
    target.engine.on_ask = look
    target.parser.on_parse = look

    target.run()

    assert seen == [JobStatus.QUEUED] * 4 + [JobStatus.RUNNING]
    assert ended(target).status is JobStatus.SUCCEEDED


def test_a_job_whose_engine_is_never_ready_fails_unparsed(target: Target) -> None:
    target.engine.ready = [False]

    target.run(limits=replace(QUICK, engine_wait=0.05))

    record = ended(target)
    assert message(record) == "The engine did not become ready in time."
    assert record.started_at is None
    assert record.attempts == 0
    assert target.parser.parsed == []


def test_the_waits_for_the_engine_share_one_call_s_time(target: Target) -> None:
    target.parser = Parser(Unanswered("exited"), Parsed("succeeded", RESULT))
    target.engine.ready = [False, False, True, False, False, False, True]

    target.run()

    # The wait after the spoiled attempt is given what the first one left.
    first, second = target.engine.waits
    assert first == QUICK.engine_wait > second > 0


def test_a_job_fails_once_one_call_s_waits_use_up_the_time(target: Target) -> None:
    target.parser = Parser(Unanswered("exited"))
    # Ready at once, spoiled, and then never ready again.
    target.engine.ready = [True, False]

    target.run(limits=replace(QUICK, engine_wait=0.05))

    assert message(ended(target)) == "The engine did not become ready in time."
    assert len(target.parser.parsed) == 1


def test_a_call_with_no_time_left_to_wait_does_not_ask(target: Target) -> None:
    target.run(limits=replace(QUICK, engine_wait=0))

    assert message(ended(target)) == "The engine did not become ready in time."
    assert target.engine.waits == []


class Refusing(Engine):
    """An engine whose answer waiting cannot mend, as one that refuses the
    token."""

    def __init__(self, *, after: int = 0) -> None:
        super().__init__()
        self.after = after

    async def wait_until_ready(self, *, timeout: float, interval: float) -> None:
        if self.after == 0:
            raise EngineRejectedError(401, "the token s3cret is wrong", attempts=1)
        self.after -= 1

    async def ask_ready(self) -> str | None:
        raise EngineRejectedError(401, "the token s3cret is wrong", attempts=1)


def test_an_engine_that_refuses_the_question_fails_the_job(
    target: Target, caplog: pytest.LogCaptureFixture
) -> None:
    target.engine = Refusing()

    target.run()

    assert message(ended(target)) == "The engine did not become ready in time."
    assert "s3cret" not in "".join(str(vars(r)) for r in caplog.records)


def test_an_engine_that_refuses_after_an_attempt_leaves_it_uncounted(
    target: Target,
) -> None:
    target.engine = Refusing(after=1)
    target.parser = Parser(Unanswered("exited"))

    target.run()

    record = ended(target)
    assert message(record) == "The engine did not become ready in time."
    assert record.attempts == 0


@pytest.mark.parametrize("stop_at", [None, START + timedelta(hours=1)])
def test_a_question_that_is_not_answered_means_the_engine_is_not_there(
    target: Target, stop_at: datetime | None
) -> None:
    class Silent(Engine):
        async def ask_ready(self) -> str | None:
            await asyncio.sleep(60)
            return None

    target.engine = Silent()
    target.parser = Parser(Unanswered("exited"), Parsed("succeeded", RESULT))

    target.run(limits=replace(QUICK, ask_within=0.01), stop_at=stop_at)

    assert ended(target).attempts == 1


def test_a_job_deleted_while_the_engine_is_waited_for_is_not_parsed(
    target: Target,
) -> None:
    class Deleting(Engine):
        async def wait_until_ready(self, *, timeout: float, interval: float) -> None:
            target.store.delete(JOB)

    target.engine = Deleting()

    target.run()

    assert target.fake.values == {}
    assert target.parser.parsed == []


def test_a_job_without_its_document_fails(target: Target) -> None:
    del target.fake.values[f"document:{JOB}"]

    target.run()

    assert message(ended(target)) == "the document expired before it was processed"
    assert target.parser.parsed == []


STOPPED = "The service was stopped before the job finished."


def test_past_the_deadline_a_job_fails_without_being_parsed(target: Target) -> None:
    target.run(stop_at=START)

    record = ended(target)
    assert message(record) == STOPPED
    assert record.started_at is None
    assert target.engine.waits == []


def test_at_the_deadline_a_running_attempt_is_ended_and_the_job_fails(
    target: Target,
) -> None:
    target.parser.hold = 60

    target.run(stop_at=START + timedelta(seconds=0.05))

    assert message(ended(target)) == STOPPED
    assert target.parser.cancelled == 1


def test_the_deadline_ends_the_wait_for_the_engine(target: Target) -> None:
    target.engine.ready = [False]

    target.run(stop_at=START + timedelta(seconds=0.05))

    assert message(ended(target)) == STOPPED


def test_the_deadline_ends_the_pause_between_starts(target: Target) -> None:
    target.parser = Parser(NotStarted("could not be started"))

    target.run(
        stop_at=START + timedelta(seconds=0.05),
        limits=replace(QUICK, not_started_pause=60),
    )

    assert message(ended(target)) == STOPPED


def test_the_answer_is_logged_without_the_engine_s_url(
    target: Target, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    report = a_report(configuration={"engine": {"base_url": "https://ws--engine"}})
    target.parser = Parser(Parsed("succeeded", RESULT, report))

    target.run()

    [answered] = [
        r for r in caplog.records if r.getMessage() == "the parse answered succeeded"
    ]
    logged = vars(answered)
    assert logged["job_id"] == JOB
    assert logged["report"]["pages"] == 2
    assert "configuration" not in logged["report"]
    assert "ws--engine" not in str(logged)


def a_report(*, configuration: dict[str, JsonValue]) -> ParseReport:
    seconds = dict.fromkeys(StageSeconds.model_fields, 0.0)
    return ParseReport(
        package_version="0.0.0",
        profile="glm-ocr",
        layout_model_revision=None,
        configuration=configuration,
        seconds=StageSeconds.model_validate(seconds),
        pages=2,
        regions=3,
        recognition_requests=3,
        retries=0,
        failures=(),
        triage=(),
    )


# The environment of the parse process (C176, C179).

PROXY_HEADERS = "Modal-Key: wk-planted\nModal-Secret: ws-planted"
EXTRA = "X-Return-Error: 500"


def container(url: str) -> dict[str, str]:
    """The environment of the function's container: what the parse process
    needs, and what it has to be kept from."""
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "TMPDIR": "/tmp",  # noqa: S108 - a value only, nothing is made there
        "ORT_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "VLLM_NO_USAGE_STATS": "1",
        "SLM_OCR_ENGINE_URL": url,
        "SLM_OCR_MODEL": "test/recogniser",
        "SLM_OCR_PROFILE": "glm-ocr",
        "SLM_OCR_MAX_PAGES": "500",
        "SLM_OCR_ENGINE_HEADERS": PROXY_HEADERS,
        "SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": EXTRA,
        "SLM_OCR_TARGET_STOP_AT": "2026-12-26T11:00:00Z",
        "MODAL_TASK_ID": "ta-1",
        "MODAL_IDENTITY_TOKEN": "identity",
        "WORKER_PARSER": "/bin/false",
        "PYTHONPATH": "/elsewhere",
    }


# Answers with the environment it was started with, as a result.
REPORTS_ITS_ENVIRONMENT = f"""#!{sys.executable}
import json, os, sys

sys.stdin.buffer.read()
json.dump(
    {{"outcome": "succeeded", "result": {{"environment": dict(os.environ)}}}},
    sys.stdout,
)
"""

# What an operating system or Python itself puts into an environment.
OF_THE_SYSTEM = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


def test_the_parse_process_gets_the_allowlist_and_the_composed_headers(
    target: Target, tmp_path: Path
) -> None:
    program = tmp_path / "parse"
    program.write_text(REPORTS_ITS_ENVIRONMENT)
    program.chmod(0o755)
    asked: list[Asked] = []

    def health(request: Asked) -> Answer:
        asked.append(request)
        return 200, {}, ""

    def never(number: int, request: Asked) -> Answer:
        raise AssertionError("parse asks the engine for no completion")

    async def parse(url: str) -> None:
        async with parse_body(
            container(url),
            target.store,
            simulator=True,
            parser_program=str(program),
            limits=QUICK,
        ) as body:
            await body.run(JOB)

    with engine_server(never, get=health) as server:
        asyncio.run(parse(server.base_url))

    result = target.store.read_result(JOB)
    assert result is not None
    got: dict[str, str] = json.loads(result)["environment"]
    given = container(got["SLM_OCR_ENGINE_URL"])
    passed_on = {
        name: value
        for name, value in given.items()
        if name
        not in {
            "SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS",
            "SLM_OCR_TARGET_STOP_AT",
            "MODAL_TASK_ID",
            "MODAL_IDENTITY_TOKEN",
            "WORKER_PARSER",
            "PYTHONPATH",
        }
    }
    assert {
        name: value for name, value in got.items() if name not in OF_THE_SYSTEM
    } == passed_on | {
        "SLM_OCR_ENGINE_HEADERS": f"{PROXY_HEADERS}\n{EXTRA}",
        "MALLOC_ARENA_MAX": "2",
    }
    # The engine is asked with them too.
    [question] = asked
    assert question.headers["modal-key"] == "wk-planted"
    assert question.headers["modal-secret"] == "ws-planted"
    assert question.headers["x-return-error"] == "500"


@pytest.mark.parametrize(
    ("secret", "extra", "simulator"),
    [
        (PROXY_HEADERS, EXTRA, False),
        ("", EXTRA, False),
        (PROXY_HEADERS, "modal-key: other-planted", True),
        (PROXY_HEADERS, f"{EXTRA}\nModal-Secret: other-planted", True),
        (PROXY_HEADERS, "Authorization: Bearer other-planted", True),
        ("", "AUTHORIZATION: other-planted", True),
    ],
)
def test_an_extra_header_that_could_stand_for_a_proxy_header_is_refused(
    secret: str, extra: str, simulator: bool
) -> None:
    environ = {
        "SLM_OCR_ENGINE_HEADERS": secret,
        "SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": extra,
    }

    with pytest.raises(SettingsError) as refused:
        parse_environment(environ, simulator=simulator)

    assert str(refused.value).startswith("SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS: ")
    assert "planted" not in str(refused.value)


@pytest.mark.parametrize(
    ("environ", "headers"),
    [
        ({}, None),
        ({"SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": ""}, None),
        ({"SLM_OCR_ENGINE_HEADERS": PROXY_HEADERS}, PROXY_HEADERS),
        ({"SLM_OCR_TARGET_EXTRA_ENGINE_HEADERS": EXTRA}, EXTRA),
    ],
)
def test_the_headers_are_the_secret_s_then_the_extra_ones(
    environ: dict[str, str], headers: str | None
) -> None:
    composed = parse_environment(environ, simulator=True)

    assert composed.get("SLM_OCR_ENGINE_HEADERS") == headers


@pytest.mark.parametrize(
    ("environ", "pages"),
    [
        ({}, "500"),
        ({"SLM_OCR_TARGET_PAGE_LIMIT": "10"}, "10"),
        ({"SLM_OCR_TARGET_PAGE_LIMIT": "10", "SLM_OCR_MAX_PAGES": "7"}, "10"),
        # The application reads none of it, so neither does the parse.
        ({"SLM_OCR_MAX_PAGES": "7"}, "500"),
    ],
)
def test_the_parse_has_the_target_s_one_page_limit(
    environ: dict[str, str], pages: str
) -> None:
    composed = parse_environment(environ, simulator=False)

    assert composed["SLM_OCR_MAX_PAGES"] == pages


def test_a_parse_command_that_is_not_there_fails_the_job(
    target: Target, caplog: pytest.LogCaptureFixture
) -> None:
    async def parse(url: str) -> None:
        async with parse_body(
            container(url),
            target.store,
            simulator=True,
            parser_program="/no-such-parse-command",
            limits=QUICK,
        ) as body:
            await body.run(JOB)

    def never(number: int, request: Asked) -> Answer:
        raise AssertionError("parse asks the engine for no completion")

    with engine_server(never, get=lambda request: (200, {}, "")) as server:
        asyncio.run(parse(server.base_url))

    assert message(ended(target)) == "The service could not start its parser."
    [error] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "/no-such-parse-command" in str(vars(error))


# An ending that nothing else says anything of is logged, with a fixed reason.


def three_counted(target: Target) -> None:
    target.store.write_attempts(JOB, 3)
    target.run()


def no_time_left_to_wait(target: Target) -> None:
    target.run(limits=replace(QUICK, engine_wait=0))


def too_large(target: Target) -> None:
    target.parser = Parser(ResultTooLarge("the result is larger"))
    target.run()


def document_expired(target: Target) -> None:
    del target.fake.values[f"document:{JOB}"]
    target.run()


def at_the_deadline(target: Target) -> None:
    target.run(stop_at=START)


def out_of_the_call_s_time(target: Target) -> None:
    target.run(limits=replace(QUICK, call_timeout=0))


@pytest.mark.parametrize(
    ("ending", "reason"),
    [
        (three_counted, "its attempts are used up"),
        (no_time_left_to_wait, "no time is left to wait for the engine"),
        (too_large, "its result is too large"),
        (document_expired, "its document is gone"),
        (at_the_deadline, "the session's deadline"),
        (out_of_the_call_s_time, "the call has no time left for an attempt"),
    ],
)
def test_an_ending_that_fails_a_job_is_warned_of_once(
    target: Target,
    caplog: pytest.LogCaptureFixture,
    ending: Callable[[Target], None],
    reason: str,
) -> None:
    ending(target)

    assert ended(target).status is JobStatus.FAILED
    [warning] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warning.levelno == logging.WARNING
    assert warning.getMessage() == "the job fails"
    assert vars(warning)["job_id"] == JOB
    assert vars(warning)["reason"] == reason
