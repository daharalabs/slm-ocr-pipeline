"""Reading a job: ``GET /v1/jobs/{job_id}`` and ``GET /v1/jobs/{job_id}/result``."""

import uuid
from typing import cast

import httpx
import pytest

from slm_ocr.result import ElementStatus, Result
from slm_ocr_contract.suite.checks import (
    check_response,
    check_transitions,
    is_finished,
)
from slm_ocr_contract.suite.documents import document_part, fixture
from slm_ocr_contract.suite.jobs import (
    History,
    assert_accepted,
    assert_refused,
    submit,
    watch,
)


@pytest.fixture(scope="module")
def history(client: httpx.Client, pytestconfig: pytest.Config) -> History:
    """One job, watched from its submission to past its end.

    Its document is an image, which has no text to be read from the file, so a
    target has to recognise it: a target whose recogniser fails ends it as such.
    """
    part = document_part(fixture("image.png"), filename="image.png")
    job_id = assert_accepted(submit(client, part))
    return watch(
        client,
        job_id,
        interval=cast("float", pytestconfig.getoption("--poll-interval")),
        timeout=cast("float", pytestconfig.getoption("--poll-timeout")),
    )


def result_of(history: History) -> Result:
    """The job's result, checked against its schema and for what the schema
    cannot express."""
    check_response(history.result, "get", "/v1/jobs/{job_id}/result")
    assert history.result.status_code == 200, history.result.text
    return Result.model_validate_json(history.result.content)


def test_every_status_read_is_as_the_contract_describes_it(history: History) -> None:
    for response in history.status_reads:
        body = check_response(response, "get", "/v1/jobs/{job_id}")
        assert body["job_id"] == history.job_id


def test_a_status_read_carries_no_result(history: History) -> None:
    for response in history.status_reads:
        members = set(response.json())
        assert not members & {"result", "pages", "elements", "markdown"}


def test_a_job_moves_only_through_allowed_transitions(history: History) -> None:
    # A job starts as `queued`, which the answer to its submission said.
    check_transitions(["queued", *history.statuses])


def test_a_finished_job_never_changes(history: History) -> None:
    assert [response.json() for response in history.later] == [history.job] * len(
        history.later
    )


def test_an_unfinished_job_has_no_result_yet(
    history: History, pytestconfig: pytest.Config
) -> None:
    unfinished = [
        read for read in history.reads if not is_finished(read.job.json()["status"])
    ]
    if not unfinished:
        reason = "the job was finished before it could be asked for its result"
        if pytestconfig.getoption("--require-unfinished"):
            pytest.fail(f"{reason} (--require-unfinished)")
        pytest.skip(reason)

    for read in unfinished:
        assert_refused(
            read.result, "get", "/v1/jobs/{job_id}/result", 409, "job_not_finished"
        )


def test_a_job_ends_with_the_expected_outcome(
    history: History, pytestconfig: pytest.Config
) -> None:
    expected = pytestconfig.getoption("--expect-outcome")

    assert history.job["status"] == expected, history.job


@pytest.mark.outcome("succeeded")
def test_a_succeeded_job_has_a_result_in_which_no_element_failed(
    history: History,
) -> None:
    result = result_of(history)

    assert all(e.status is ElementStatus.SUCCEEDED for e in result.elements)


@pytest.mark.outcome("partial")
def test_a_partial_job_has_a_result_in_which_an_element_failed(
    history: History,
) -> None:
    result = result_of(history)

    assert any(e.status is ElementStatus.FAILED for e in result.elements)


@pytest.mark.outcome("failed")
def test_a_failed_job_says_why_and_has_no_result(history: History) -> None:
    assert history.job["error"]["code"] == "processing_failed"
    assert_refused(history.result, "get", "/v1/jobs/{job_id}/result", 409, "job_failed")


@pytest.mark.parametrize("path", ["/v1/jobs/{job_id}", "/v1/jobs/{job_id}/result"])
def test_an_unknown_job_is_not_found(client: httpx.Client, path: str) -> None:
    unknown = f"no-such-job-{uuid.uuid4().hex}"

    response = client.get(path.format(job_id=unknown))

    assert_refused(response, "get", path, 404, "job_not_found")
