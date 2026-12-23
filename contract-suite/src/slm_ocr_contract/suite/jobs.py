"""Submitting a document and reading its job, as the suite does both."""

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx

from slm_ocr_contract.suite.checks import TRANSITIONS, check_response, is_finished
from slm_ocr_contract.suite.documents import MULTIPART, Part, multipart


def post(client: httpx.Client, body: bytes, content_type: str) -> httpx.Response:
    return client.post("/v1/jobs", content=body, headers={"content-type": content_type})


def submit(client: httpx.Client, *parts: Part) -> httpx.Response:
    return post(client, multipart(*parts), MULTIPART)


def assert_accepted(response: httpx.Response) -> str:
    """Check the answer to an accepted document, and give its job ID."""
    body: dict[str, Any] = check_response(response, "post", "/v1/jobs")
    assert response.status_code == 202, body
    # `Location` is resolved against the URL the document was posted to.
    url = str(response.request.url)
    assert urljoin(url, response.headers["location"]) == f"{url}/{body['job_id']}"
    return body["job_id"]


def assert_refused(
    response: httpx.Response, method: str, path: str, status: int, code: str
) -> None:
    """Check that the operation answered with this error of the contract."""
    body: dict[str, Any] = check_response(response, method, path)
    assert (response.status_code, body["code"]) == (status, code), body


@dataclass(frozen=True)
class Read:
    """The answer to asking for the result, and the status read made just after."""

    result: httpx.Response
    job: httpx.Response


@dataclass(frozen=True)
class History:
    """What was seen of one job, from its submission to past its end.

    The responses are kept as they came, for the tests to check, so that each
    rule of the contract fails a test of its own.
    """

    job_id: str
    # While polling; the last is the first that found the job finished.
    reads: list[Read]
    # The result, asked for once the job was seen to be finished.
    result: httpx.Response
    # The job's status, read again after that.
    later: list[httpx.Response]

    @property
    def status_reads(self) -> list[httpx.Response]:
        return [*(read.job for read in self.reads), *self.later]

    @property
    def statuses(self) -> list[str]:
        return [_status(response) for response in self.status_reads]

    @property
    def job(self) -> dict[str, Any]:
        """The job as it was first seen finished."""
        return self.reads[-1].job.json()


# How many times a finished job is read again, to see that it stays as it is.
_LATER_READS = 3


def _status(response: httpx.Response) -> str:
    """The status a status read gives, without which a job cannot be watched."""
    status = response.json().get("status") if response.status_code == 200 else None
    assert status in TRANSITIONS, (
        f"a status read answered {response.status_code} with no status of the "
        f"contract: {response.text[:500]}"
    )
    return status


def watch(
    client: httpx.Client, job_id: str, *, interval: float, timeout: float
) -> History:
    """Poll the job until it is finished, then read it a few more times.

    Fails if it has not finished within ``timeout`` seconds.
    """
    job_url, result_url = f"/v1/jobs/{job_id}", f"/v1/jobs/{job_id}/result"
    deadline = time.monotonic() + timeout
    reads: list[Read] = []
    while True:
        # The result first: states only move forward, so a job that is
        # unfinished afterwards was unfinished when its result was asked for.
        read = Read(client.get(result_url), client.get(job_url))
        reads.append(read)
        status = _status(read.job)
        if is_finished(status):
            break
        assert time.monotonic() < deadline, (
            f"job {job_id} is still {status} after {timeout:g} s (--poll-timeout)"
        )
        time.sleep(interval)

    result = client.get(result_url)
    later: list[httpx.Response] = []
    for _ in range(_LATER_READS):
        time.sleep(interval)
        later.append(client.get(job_url))
    return History(job_id, reads, result, later)
