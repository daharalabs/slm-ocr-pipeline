"""What the in-memory implementation does beyond what the suite asks of every
target. The suite covers the rest, over real HTTP (``just contract``)."""

import asyncio
import json
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from slm_ocr_contract.memory import __main__ as serve
from slm_ocr_contract.memory import app as memory
from slm_ocr_contract.suite.checks import CONTRACTS, check_response
from slm_ocr_contract.suite.documents import (
    BODY_ALLOWANCE,
    MULTIPART,
    Part,
    document_part,
    fixture,
    multipart,
)

SUBMISSION = multipart(document_part(fixture("one-page.pdf")))


def send(
    app: Starlette,
    method: str,
    path: str,
    body: bytes = b"",
    content_type: str = MULTIPART,
) -> httpx.Response:
    """Send one request to the application, in this process."""

    async def request() -> httpx.Response:
        # A 500 is an answer here, as it is over a network.
        transport = httpx.ASGITransport(app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://memory"
        ) as client:
            headers = {"content-type": content_type}
            return await client.request(method, path, content=body, headers=headers)

    return asyncio.run(request())


def problem(response: httpx.Response) -> dict[str, Any]:
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["status"] == response.status_code
    assert body["title"]
    return body


@pytest.mark.parametrize(
    "path", ["/", "/v1", "/v1/jobs/", "/v2/jobs", "/v1/jobs/j1/unknown"]
)
def test_an_unknown_path_is_a_problem_detail_and_no_redirect(path: str) -> None:
    response = send(memory.create_app(), "POST", path)

    assert response.status_code == 404
    # The contract's codes are for its own operations; this is none of them.
    assert "code" not in problem(response)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "OPTIONS"])
def test_a_wrong_method_is_a_problem_detail_that_names_the_right_one(
    method: str,
) -> None:
    response = send(memory.create_app(), method, "/v1/jobs")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert "code" not in problem(response)


def test_an_unexpected_failure_is_an_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object) -> bool:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(memory, "can_be_opened", fail)

    response = send(memory.create_app(), "POST", "/v1/jobs", SUBMISSION)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (500, "internal_error")
    assert "secret detail" not in response.text


def test_a_body_cut_off_after_the_document_is_not_multipart() -> None:
    # The document part is complete, but the body never ends.
    cut = multipart(document_part(fixture("one-page.pdf")), Part("note", b"n"))[:-60]

    response = send(memory.create_app(), "POST", "/v1/jobs", cut)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (400, "missing_document")


def test_a_body_over_the_allowance_is_refused_unread() -> None:
    padding = Part("padding", bytes(BODY_ALLOWANCE))
    oversized = multipart(padding, document_part(fixture("one-page.pdf")))

    response = send(memory.create_app(), "POST", "/v1/jobs", oversized)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (413, "document_too_large")


def test_an_accepted_document_has_its_job_kept_in_memory() -> None:
    app = memory.create_app()

    accepted = send(app, "POST", "/v1/jobs", SUBMISSION).json()
    send(app, "POST", "/v1/jobs", multipart(document_part(b"text")))

    assert list(app.state.jobs) == [accepted["job_id"]]


def submitted(app: Starlette) -> str:
    job_id: str = send(app, "POST", "/v1/jobs", SUBMISSION).json()["job_id"]
    return job_id


def job_of(app: Starlette, job_id: str) -> dict[str, Any]:
    response = send(app, "GET", f"/v1/jobs/{job_id}")
    body: dict[str, Any] = check_response(response, "get", "/v1/jobs/{job_id}")
    return body


def result_of(app: Starlette, job_id: str) -> tuple[int, Any]:
    response = send(app, "GET", f"/v1/jobs/{job_id}/result")
    body = check_response(response, "get", "/v1/jobs/{job_id}/result")
    return response.status_code, body


@pytest.mark.parametrize(
    ("outcome", "example"),
    [
        ("succeeded", "two-stage-pdf.json"),
        ("partial", "partial-with-failed-elements.json"),
    ],
)
def test_a_finished_job_has_the_example_result_of_its_outcome(
    outcome: memory.Outcome, example: str
) -> None:
    app = memory.create_app(outcome=outcome)
    job_id = submitted(app)
    expected = CONTRACTS / "examples" / "valid" / example

    assert job_of(app, job_id)["status"] == outcome
    assert result_of(app, job_id) == (200, json.loads(expected.read_bytes()))


def test_a_failed_job_says_why_and_has_no_result() -> None:
    app = memory.create_app(outcome="failed")
    job_id = submitted(app)

    job = job_of(app, job_id)
    status, problem_body = result_of(app, job_id)

    assert (job["status"], job["error"]["code"]) == ("failed", "processing_failed")
    assert (status, problem_body["code"]) == (409, "job_failed")


@pytest.mark.parametrize(
    ("delay_before_running", "delay_before_end", "status"),
    [(3600, 0, "queued"), (0, 3600, "running")],
)
def test_a_job_waits_for_each_delay_and_has_no_result_meanwhile(
    delay_before_running: float, delay_before_end: float, status: str
) -> None:
    app = memory.create_app(
        delay_before_running=delay_before_running, delay_before_end=delay_before_end
    )
    job_id = submitted(app)

    job = job_of(app, job_id)
    answer, problem_body = result_of(app, job_id)

    assert job["status"] == status
    assert (answer, problem_body["code"]) == (409, "job_not_finished")


def test_the_timestamps_of_a_job_are_its_delays_apart() -> None:
    app = memory.create_app(delay_before_running=0.02, delay_before_end=0.03)
    job_id = submitted(app)
    time.sleep(0.1)

    job = job_of(app, job_id)

    created, started, finished = (
        datetime.fromisoformat(job[name])
        for name in ("created_at", "started_at", "finished_at")
    )
    assert started - created == timedelta(seconds=0.02)
    assert finished - started == timedelta(seconds=0.03)


def served(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> Starlette:
    """The application that ``python -m`` would serve with these arguments."""
    apps: list[Starlette] = []

    def run(app: Starlette, **_: object) -> None:
        apps.append(app)

    monkeypatch.setattr(uvicorn, "run", run)
    serve.main(list(arguments))
    return apps[0]


def test_by_default_a_job_succeeds_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    app = served(monkeypatch)

    assert job_of(app, submitted(app))["status"] == "succeeded"


def test_the_outcome_and_delays_are_set_when_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = served(monkeypatch, "--outcome", "failed")
    waiting = served(monkeypatch, "--delay-before-running", "3600")
    working = served(monkeypatch, "--delay-before-end", "3600")

    assert job_of(failing, submitted(failing))["status"] == "failed"
    assert job_of(waiting, submitted(waiting))["status"] == "queued"
    assert job_of(working, submitted(working))["status"] == "running"


@pytest.mark.parametrize("delay", ["-1", "nan", "inf", "soon"])
@pytest.mark.parametrize("option", ["--delay-before-running", "--delay-before-end"])
def test_a_delay_is_a_number_of_seconds_from_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
    delay: str,
) -> None:
    with pytest.raises(SystemExit):
        served(monkeypatch, f"{option}={delay}")

    assert option in capsys.readouterr().err
