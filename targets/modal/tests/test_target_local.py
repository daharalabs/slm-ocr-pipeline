"""``just serve-modal-local``: the application with a store in memory and the
stand-in delivery. CI's ``contract-modal-local`` job runs the contract suite
against it."""

import asyncio
import logging
import runpy
import sys
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from slm_ocr_contract.suite.checks import check_response
from slm_ocr_contract.suite.documents import (
    MULTIPART,
    document_part,
    multipart,
    pdf_of_pages,
)
from slm_ocr_modal.target import local


@pytest.fixture(autouse=True)
def logging_restored() -> Iterator[None]:
    """The server configures the logs of its process."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level


def served(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> dict[str, Any]:
    """What ``local.main`` gives the server to run."""
    given: dict[str, Any] = {}

    def run(app: Starlette, **options: Any) -> None:
        given.update(options, app=app)

    monkeypatch.setattr(uvicorn, "run", run)
    local.main(list(arguments))
    return given


def submit_and_watch(app: Starlette, document: bytes) -> list[httpx.Response]:
    """Submits, and gives the answer, the first finished status read and the
    result read."""

    async def watch() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            accepted = await c.post(
                "/v1/jobs",
                content=multipart(document_part(document)),
                headers={"content-type": MULTIPART},
            )
            if accepted.status_code != 202:
                return [accepted]
            job_url = f"/v1/jobs/{accepted.json()['job_id']}"
            async with asyncio.timeout(30):
                while (job := await c.get(job_url)).json()["status"] in (
                    "queued",
                    "running",
                ):
                    await asyncio.sleep(0.01)
            return [accepted, job, await c.get(f"{job_url}/result")]

    return asyncio.run(watch())


def test_it_listens_on_this_host_and_logs_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = served(monkeypatch)

    assert (options["host"], options["port"]) == ("127.0.0.1", 18040)
    assert (options["log_config"], options["access_log"]) == (None, False)


@pytest.mark.parametrize("outcome", ["succeeded", "partial", "failed"])
def test_every_job_ends_with_the_outcome_it_is_started_with(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    app = served(monkeypatch, "--outcome", outcome)["app"]

    accepted, job, result = submit_and_watch(app, pdf_of_pages(1))

    check_response(accepted, "post", "/v1/jobs")
    assert check_response(job, "get", "/v1/jobs/{job_id}")["status"] == outcome
    check_response(result, "get", "/v1/jobs/{job_id}/result")
    assert result.status_code == (409 if outcome == "failed" else 200)


def test_a_job_is_delayed_as_it_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    app = served(
        monkeypatch,
        "--delay-before-running=0.2",
        "--delay-before-end=0.2",
    )["app"]

    _, job, _ = submit_and_watch(app, pdf_of_pages(1))

    record = job.json()
    assert record["created_at"] < record["started_at"] < record["finished_at"]


def test_the_targets_settings_are_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SLM_OCR_TARGET_PAGE_LIMIT", "2")
    app = served(monkeypatch)["app"]

    (refused,) = submit_and_watch(app, pdf_of_pages(3))

    assert refused.json()["code"] == "too_many_pages"


@pytest.mark.parametrize(
    ("stop_at", "status"),
    [("2000-01-01T00:00:00Z", 503), ("9999-01-01T00:00:00Z", 202)],
)
def test_the_deadline_is_judged_by_the_clock(
    monkeypatch: pytest.MonkeyPatch, stop_at: str, status: int
) -> None:
    monkeypatch.setenv("SLM_OCR_TARGET_STOP_AT", stop_at)
    app = served(monkeypatch)["app"]

    accepted = submit_and_watch(app, pdf_of_pages(1))[0]

    assert accepted.status_code == status


def test_it_runs_as_a_program(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["local", "--help"])

    with pytest.raises(SystemExit) as ended:
        runpy.run_path(local.__file__, run_name="__main__")

    assert ended.value.code == 0
    assert "--delay-before-running" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argument",
    ["--delay-before-running=-1", "--delay-before-end=nan", "--outcome=queued"],
)
def test_an_option_that_cannot_be_used_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argument: str,
) -> None:
    with pytest.raises(SystemExit):
        served(monkeypatch, argument)

    assert argument.partition("=")[0] in capsys.readouterr().err


def test_a_setting_that_cannot_be_used_is_refused_by_its_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SLM_OCR_TARGET_PAGE_LIMIT", "none")

    with pytest.raises(SystemExit):
        served(monkeypatch)

    assert "SLM_OCR_TARGET_PAGE_LIMIT" in capsys.readouterr().err
