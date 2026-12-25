"""The job record: the contract's transitions, its expiry and its JSON."""

import json
from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from pathlib import Path
from typing import cast

import pytest
import yaml
from pydantic import ValidationError

from slm_ocr_modal.target.jobs import (
    JobError,
    JobRecord,
    JobStatus,
    TransitionError,
)

ROOT = Path(__file__).resolve().parents[3]
SUBMITTED = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
LATER = SUBMITTED + timedelta(minutes=5)
TTL = timedelta(hours=24)


def _contract_transitions() -> dict[str, list[str]]:
    """The contract's own table, the source of what may follow what."""
    spec = yaml.safe_load(
        (ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8")
    )
    status = spec["components"]["schemas"]["JobStatus"]
    return cast("dict[str, list[str]]", status["x-transitions"])


TRANSITIONS = _contract_transitions()


def _record(status: JobStatus) -> JobRecord:
    """A record in ``status``, reached by the contract's transitions."""
    record = JobRecord.submitted(SUBMITTED, TTL)
    if status is JobStatus.QUEUED:
        return record
    if status is not JobStatus.FAILED:
        record = record.moved_to(JobStatus.RUNNING, at=LATER, ttl=TTL)
    if status is JobStatus.RUNNING:
        return record
    error = JobError(message="it failed") if status is JobStatus.FAILED else None
    return record.moved_to(status, at=LATER, ttl=TTL, error=error)


def test_the_statuses_are_the_contracts() -> None:
    assert {status.value for status in JobStatus} == set(TRANSITIONS)


def test_a_submitted_job_is_queued_and_expires_a_ttl_later() -> None:
    record = JobRecord.submitted(SUBMITTED, TTL)

    assert record.status is JobStatus.QUEUED
    assert record.created_at == SUBMITTED
    assert record.expires_at == SUBMITTED + TTL
    assert record.attempts == 0
    assert (record.started_at, record.finished_at, record.error) == (None, None, None)


@pytest.mark.parametrize(("start", "end"), list(product(JobStatus, JobStatus)))
def test_only_the_contracts_transitions_are_accepted(
    start: JobStatus, end: JobStatus
) -> None:
    record = _record(start)
    error = JobError(message="it failed") if end is JobStatus.FAILED else None

    if end.value in TRANSITIONS[start.value]:
        assert record.moved_to(end, at=LATER, ttl=TTL, error=error).status is end
    else:
        with pytest.raises(TransitionError):
            record.moved_to(end, at=LATER, ttl=TTL, error=error)


def test_starting_sets_the_start_and_keeps_the_expiry() -> None:
    record = _record(JobStatus.RUNNING)

    assert record.started_at == LATER
    assert record.expires_at == SUBMITTED + TTL


@pytest.mark.parametrize(
    "status", [JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED]
)
def test_finishing_starts_the_expiry_again(status: JobStatus) -> None:
    record = _record(status)

    assert record.status.finished
    assert record.finished_at == LATER
    assert record.expires_at == LATER + TTL


def test_a_job_expires_after_its_expiry_and_not_before() -> None:
    record = _record(JobStatus.SUCCEEDED)

    assert not record.expired(record.expires_at)
    assert record.expired(record.expires_at + timedelta(microseconds=1))


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING])
def test_an_unfinished_job_takes_a_count_of_attempts(status: JobStatus) -> None:
    record = _record(status)

    assert record.with_attempts(2).attempts == 2
    assert record.with_attempts(2).status is status


@pytest.mark.parametrize(
    "status", [JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED]
)
def test_a_finished_job_takes_no_count_of_attempts(status: JobStatus) -> None:
    with pytest.raises(TransitionError):
        _record(status).with_attempts(2)


def test_a_count_of_attempts_is_not_negative() -> None:
    with pytest.raises(ValidationError):
        _record(JobStatus.RUNNING).with_attempts(-1)


def test_the_json_leaves_out_what_does_not_apply() -> None:
    written = json.loads(_record(JobStatus.QUEUED).to_json())

    assert written == {
        "status": "queued",
        "created_at": "2026-12-26T10:00:00Z",
        "attempts": 0,
        "expires_at": "2026-12-27T10:00:00Z",
    }


def test_a_failed_record_says_why_in_the_contracts_form() -> None:
    written = json.loads(_record(JobStatus.FAILED).to_json())

    assert written["error"] == {"code": "processing_failed", "message": "it failed"}
    assert written["finished_at"] == "2026-12-26T10:05:00Z"
    assert "started_at" not in written


@pytest.mark.parametrize("status", list(JobStatus))
def test_a_record_reads_back_as_it_was_written(status: JobStatus) -> None:
    record = _record(status)

    assert JobRecord.from_json(record.to_json()) == record


def test_a_time_with_another_offset_is_kept_in_utc() -> None:
    ahead = timezone(timedelta(hours=2))

    record = JobRecord.submitted(datetime(2026, 12, 26, 12, 0, tzinfo=ahead), TTL)

    assert json.loads(record.to_json())["created_at"] == "2026-12-26T10:00:00Z"


def test_a_time_with_no_offset_is_refused() -> None:
    with pytest.raises(ValidationError):
        JobRecord.submitted(datetime(2026, 12, 26, 10, 0), TTL)


QUEUED = {
    "status": "queued",
    "created_at": "2026-12-26T10:00:00Z",
    "attempts": 0,
    "expires_at": "2026-12-27T10:00:00Z",
}
STARTED = {"started_at": "2026-12-26T10:01:00Z"}
FINISHED = {"finished_at": "2026-12-26T10:02:00Z"}
ERROR = {"error": {"code": "processing_failed", "message": "it failed"}}


@pytest.mark.parametrize(
    "members",
    [
        {**QUEUED, **STARTED},
        {**QUEUED, **FINISHED},
        {**QUEUED, "status": "running"},
        {**QUEUED, **STARTED, **FINISHED, "status": "running"},
        {**QUEUED, **FINISHED, "status": "succeeded"},
        {**QUEUED, **STARTED, "status": "partial"},
        {**QUEUED, **FINISHED, "status": "failed"},
        {**QUEUED, **ERROR, "status": "failed"},
        {**QUEUED, **STARTED, **FINISHED, **ERROR, "status": "succeeded"},
        {**QUEUED, "status": "cancelled"},
        {**QUEUED, "colour": "blue"},
        {name: value for name, value in QUEUED.items() if name != "expires_at"},
    ],
)
def test_json_that_is_not_a_record_is_refused(members: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        JobRecord.from_json(json.dumps(members))
