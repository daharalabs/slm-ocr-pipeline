"""The suite's own check of a response against the contract.

Only a target can show most of what the suite checks. These tests show that the
check itself refuses what it should.
"""

import json
from typing import Any

import httpx
import pytest
from jsonschema import ValidationError

from slm_ocr_contract.suite.checks import CONTRACTS, check_response

ACCEPTED = {"job_id": "j1", "status": "queued"}
JOB = {
    "job_id": "j1",
    "status": "succeeded",
    "created_at": "2026-01-01T09:00:00Z",
    "started_at": "2026-01-01T09:00:01.5Z",
    "finished_at": "2026-01-01T09:00:09Z",
}


def submitted(
    body: dict[str, Any],
    status: int = 202,
    media_type: str = "application/json",
    location: str | None = "/v1/jobs/j1",
) -> httpx.Response:
    headers = {"content-type": media_type}
    if location is not None:
        headers["location"] = location
    return httpx.Response(status, json=body, headers=headers)


def job(body: dict[str, Any]) -> None:
    response = httpx.Response(200, json=body)
    check_response(response, "get", "/v1/jobs/{job_id}")


def test_a_response_the_contract_describes_passes_and_gives_its_body() -> None:
    assert check_response(submitted(ACCEPTED), "post", "/v1/jobs") == ACCEPTED
    job(JOB)


@pytest.mark.parametrize(
    "response",
    [
        submitted(ACCEPTED, status=200),
        submitted(ACCEPTED, media_type="text/plain"),
        submitted(ACCEPTED, location=None),
    ],
    ids=["undocumented-status", "undocumented-media-type", "no-location"],
)
def test_a_response_the_contract_does_not_describe_fails(
    response: httpx.Response,
) -> None:
    with pytest.raises(AssertionError):
        check_response(response, "post", "/v1/jobs")


@pytest.mark.parametrize(
    "body",
    [
        {**ACCEPTED, "result": {}},
        {**ACCEPTED, "status": "running"},
        {**ACCEPTED, "job_id": "j1\n"},
    ],
    ids=["unknown-member", "not-queued", "newline-after-job-id"],
)
def test_a_body_that_breaks_its_schema_fails(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        check_response(submitted(body), "post", "/v1/jobs")


@pytest.mark.parametrize("member", ["created_at", "started_at", "finished_at"])
@pytest.mark.parametrize(
    "value",
    [
        "yesterday",
        "2026-02-30T09:00:00Z",
        "2026-01-01T09:00:00+00:00",
        "2026-01-01T09:00:00Z\n",
    ],
    ids=["a-word", "no-such-day", "no-z", "newline-after-z"],
)
def test_a_job_timestamp_is_checked_as_a_date_and_time_ending_in_z(
    member: str, value: str
) -> None:
    with pytest.raises(ValidationError):
        job({**JOB, member: value})


def test_a_result_is_checked_against_the_result_schema() -> None:
    valid = CONTRACTS / "examples" / "valid" / "two-stage-pdf.json"
    result = httpx.Response(200, json=json.loads(valid.read_text(encoding="utf-8")))
    unfinished = httpx.Response(200, json={"schema_version": "1.0.0"})

    check_response(result, "get", "/v1/jobs/{job_id}/result")
    with pytest.raises(ValidationError):
        check_response(unfinished, "get", "/v1/jobs/{job_id}/result")
