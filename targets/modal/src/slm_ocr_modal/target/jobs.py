"""The **job** record of the Modal target (C173, C174).

A record is what the target knows of a job: its status, its times, why it
failed, how many attempts were counted and when it expires. It is kept as JSON,
in which a member that does not apply is absent, as in the contract.

A record changes only by the contract's transitions (``x-transitions`` in
``contracts/openapi.yaml``), so a finished job never changes. It expires a TTL
after it was submitted, and that expiry starts again when it finishes.
"""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


class JobStatus(StrEnum):
    """The contract's ``JobStatus``."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"

    @property
    def finished(self) -> bool:
        return not _TRANSITIONS[self]


# What may follow each status, as the contract's ``x-transitions``.
_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.FAILED}),
    JobStatus.RUNNING: frozenset(
        {JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED}
    ),
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.PARTIAL: frozenset(),
    JobStatus.FAILED: frozenset(),
}


class TransitionError(Exception):
    """A change to a record that the contract does not allow."""


def _in_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC)


# The contract writes a time in UTC, ending in ``Z``.
_Time = Annotated[AwareDatetime, AfterValidator(_in_utc)]


class JobError(BaseModel):
    """Why a job failed, as the contract's ``JobError``."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    code: Literal["processing_failed"] = "processing_failed"
    # For people, and read by the job's client: nothing internal.
    message: str = Field(min_length=1)


class JobRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    status: JobStatus
    created_at: _Time
    started_at: _Time | None = None
    finished_at: _Time | None = None
    error: JobError | None = None
    attempts: int = Field(default=0, ge=0)
    expires_at: _Time

    @model_validator(mode="after")
    def _has_the_members_of_its_status(self) -> Self:
        """The contract's rules of which member each status has."""
        if (self.finished_at is not None) != self.status.finished:
            raise ValueError("a finished job, and only one, has finished_at")
        if (self.error is not None) != (self.status is JobStatus.FAILED):
            raise ValueError("a failed job, and only one, has an error")
        # A job may fail before it ever ran, so it may or may not have started.
        if self.status is not JobStatus.FAILED and (self.started_at is None) != (
            self.status is JobStatus.QUEUED
        ):
            raise ValueError("a job has started_at once it has left the queue")
        return self

    @classmethod
    def submitted(cls, at: datetime, ttl: timedelta) -> Self:
        """The record of a job accepted at ``at``."""
        return cls(status=JobStatus.QUEUED, created_at=at, expires_at=_in_utc(at) + ttl)

    def moved_to(
        self,
        status: JobStatus,
        *,
        at: datetime,
        ttl: timedelta,
        error: JobError | None = None,
    ) -> "JobRecord":
        """The record after the job moved to ``status`` at ``at``. A finished
        job expires ``ttl`` after ``at``."""
        if status not in _TRANSITIONS[self.status]:
            raise TransitionError(f"a {self.status} job cannot become {status}")
        changes: dict[str, object] = {"status": status, "error": error}
        if status.finished:
            changes |= {"finished_at": at, "expires_at": at + ttl}
        else:
            changes["started_at"] = at
        return self._changed(changes)

    def with_attempts(self, attempts: int) -> "JobRecord":
        """The record with ``attempts`` counted."""
        if self.status.finished:
            raise TransitionError(f"a {self.status} job never changes")
        return self._changed({"attempts": attempts})

    def expired(self, at: datetime) -> bool:
        return at > self.expires_at

    def to_json(self) -> str:
        return self.model_dump_json(exclude_none=True)

    @classmethod
    def from_json(cls, text: str) -> Self:
        """The record that ``text`` holds. Anything else raises
        ``pydantic.ValidationError``."""
        return cls.model_validate_json(text)

    def _changed(self, changes: dict[str, object]) -> "JobRecord":
        # Not `model_copy`, which validates nothing.
        return JobRecord.model_validate(dict(self) | changes)
