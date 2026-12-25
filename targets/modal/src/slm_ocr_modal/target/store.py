"""Where the Modal target keeps each **job**: a dictionary with the keys of
ADR 0011, and who writes each (C188).

A dictionary offers no compare-and-set, so no key is written by two processes
that could race. The methods of ``Store`` are grouped by the process that may
call them.
"""

import logging
import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from modal.exception import DeserializationError
from pydantic import ValidationError

from slm_ocr_modal.target.jobs import JobError, JobRecord, JobStatus

# The largest value stored under one key; a larger one is stored in parts.
PART_SIZE = 4 * 1024**2
# The contract's limit on a document, and the most a result may be, which is the
# worker's default cap (``WORKER_MAX_RESULT_BYTES``).
DOCUMENT_LIMIT = 10 * 1024**2
RESULT_LIMIT = 16 * 1024**2
# The most parts a value can have.
_MOST_PARTS = -(-max(DOCUMENT_LIMIT, RESULT_LIMIT) // PART_SIZE)
# Every count of parts that a value can be stored under, as the text of it.
_COUNTS: dict[str, int] = {str(n): n for n in range(1, _MOST_PARTS + 1)}
# The API's default TTL of a job (``API_JOB_TTL``).
JOB_TTL = timedelta(hours=24)

_logger = logging.getLogger(__name__)


class StoreError(Exception):
    """The store could not answer."""


class StoreUnavailableError(StoreError):
    """An operation on the dictionary failed, or it could not be reached."""


class UnreadableError(StoreError):
    """A key holds what the store did not write there."""


class ValueTooLargeError(ValueError):
    """A document or a result over its limit. Nothing of it was written."""


class Dictionary(Protocol):
    """What the store needs of a ``modal.Dict``."""

    def get(self, key: str, /) -> object:
        """The value of ``key``, or ``None``."""
        ...

    def put(
        self, key: str, value: str | bytes, /, *, skip_if_exists: bool = False
    ) -> bool:
        """Whether it wrote, which it does not do over a key that exists when
        ``skip_if_exists`` is set."""
        ...

    def pop(self, key: str, default: None, /) -> object:
        """Removes ``key``, answering its value, or ``default`` without one."""
        ...

    def keys(self) -> Iterable[object]: ...


@contextmanager
def _failures() -> Generator[None]:
    """Turns a failure of the client into the store's own."""
    try:
        yield
    except DeserializationError as error:
        raise UnreadableError("a value cannot be deserialised") from error
    # Every other failure, not `modal.exception.Error` alone: the client also
    # lets out what its transport raised, as `grpclib`'s
    # `StreamTerminatedError` for a lost connection, from a call's last attempt
    # and from `keys()`, a stream that it does not retry.
    except Exception as error:
        raise StoreUnavailableError("the Dict did not answer") from error


class _Checked:
    """A dictionary whose failures are the store's."""

    def __init__(self, dictionary: Dictionary) -> None:
        self._dictionary = dictionary

    def get(self, key: str, /) -> object:
        with _failures():
            return self._dictionary.get(key)

    def put(
        self, key: str, value: str | bytes, /, *, skip_if_exists: bool = False
    ) -> bool:
        with _failures():
            return self._dictionary.put(key, value, skip_if_exists=skip_if_exists)

    def pop(self, key: str, default: None, /) -> object:
        with _failures():
            return self._dictionary.pop(key, default)

    def all_keys(self) -> list[object]:
        # Listed here, so that a failure part of the way is caught too.
        with _failures():
            return list(self._dictionary.keys())


class MemoryDictionary:
    """A dictionary in this process, for the local server and the tests."""

    def __init__(self) -> None:
        self._values: dict[str, str | bytes] = {}
        self._lock = threading.Lock()

    def get(self, key: str, /) -> object:
        with self._lock:
            return self._values.get(key)

    def put(
        self, key: str, value: str | bytes, /, *, skip_if_exists: bool = False
    ) -> bool:
        with self._lock:
            if skip_if_exists and key in self._values:
                return False
            self._values[key] = value
            return True

    def pop(self, key: str, default: None, /) -> object:
        with self._lock:
            return self._values.pop(key, default)

    def keys(self) -> Iterable[object]:
        with self._lock:
            return list(self._values)


def _now() -> datetime:
    return datetime.now(UTC)


class Store:
    def __init__(
        self,
        dictionary: Dictionary,
        *,
        ttl: timedelta = JOB_TTL,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._dictionary = _Checked(dictionary)
        self._ttl = ttl
        self._clock = clock

    # What `api` writes.

    def create(self, job_id: str) -> bool:
        """Writes the record of a new, queued job. False, writing nothing, when
        the job exists."""
        record = JobRecord.submitted(self._clock(), self._ttl)
        return self._dictionary.put(
            _record_key(job_id), record.to_json(), skip_if_exists=True
        )

    def write_document(self, job_id: str, document: bytes) -> None:
        _check_size(document, DOCUMENT_LIMIT)
        self._write_value(f"document:{job_id}", document)

    def write_call(self, job_id: str, call_id: str) -> None:
        self._dictionary.put(f"call:{job_id}", call_id)

    # What `parse` writes. Each answers the record as it now is, or None, having
    # written nothing, when the job is gone. Writing a finished job again raises
    # `TransitionError`.

    def write_attempts(self, job_id: str, attempts: int) -> JobRecord | None:
        """Writes the count of attempts, and the start of a job that was
        queued."""
        record = self._record(job_id)
        if record is None:
            return None
        if record.status is JobStatus.QUEUED:
            record = record.moved_to(JobStatus.RUNNING, at=self._clock(), ttl=self._ttl)
        record = record.with_attempts(attempts)
        self._write_record(job_id, record)
        return record

    def finish_with_result(
        self,
        job_id: str,
        status: Literal[JobStatus.SUCCEEDED, JobStatus.PARTIAL],
        result: bytes,
    ) -> JobRecord | None:
        """Writes the result, then the ending, then deletes the document, which
        is not raised when it fails: the job has ended."""
        _check_size(result, RESULT_LIMIT)
        record = self._record(job_id)
        if record is None:
            return None
        record = record.moved_to(status, at=self._clock(), ttl=self._ttl)
        self._write_value(f"result:{job_id}", result)
        self._write_record(job_id, record)
        self._drop_document(job_id)
        return record

    def fail(self, job_id: str, message: str) -> JobRecord | None:
        """Ends the job `failed` for the reason ``message``, which its client
        reads, and deletes the document, as ``finish_with_result`` does."""
        record = self._record(job_id)
        if record is None:
            return None
        record = self._failed(record, message)
        self._write_record(job_id, record)
        self._drop_document(job_id)
        return record

    # The backstop: a reader that has seen the call of an unfinished job end.

    def claim_ending(self, job_id: str, message: str) -> JobRecord | None:
        """Ends the job `failed` for ``message``, unless an ending was claimed
        before this one, which then stands. Answers the job's record as it now
        is, or None when the job is gone. A job past its expiry is gone: it is
        deleted, not ended.

        Call it only once the job's call has been seen to have ended: nothing
        then writes the record but this, so the ending claimed is copied to it.
        """
        # Read again: `parse` may have ended the job since the caller's read.
        record = self._record(job_id)
        if record is None:
            return None
        if record.expired(self._clock()):
            self.delete(job_id)
            return None
        if record.status.finished:
            return record
        self._dictionary.put(
            f"ending:{job_id}",
            self._failed(record, message).to_json(),
            skip_if_exists=True,
        )
        ending = self.read_ending(job_id)
        if ending is None:
            return None
        self._write_record(job_id, ending)
        # The job may have expired since it was read, and a sweep that saw that
        # have deleted it before the two writes above, which would bring it back.
        if record.expired(self._clock()):
            self.delete(job_id)
            return None
        self._drop_document(job_id)
        return ending

    # What anyone reads.

    def read(self, job_id: str) -> JobRecord | None:
        """The job's record, or None when there is no such job.

        A job past its expiry is gone, and reading it deletes its keys, unless
        it is unfinished and has a call, which may still write it: that one is
        answered as its record says, until its call is seen to have ended.
        """
        record = self._record(job_id)
        if record is None or not record.expired(self._clock()):
            return record
        if not record.status.finished and self.read_call(job_id) is not None:
            return record
        self.delete(job_id)
        return None

    def read_call(self, job_id: str) -> str | None:
        key = f"call:{job_id}"
        value = self._dictionary.get(key)
        if value is None or isinstance(value, str):
            return value
        raise UnreadableError(f"{key} does not hold a call's ID")

    def read_ending(self, job_id: str) -> JobRecord | None:
        return self._read_record(f"ending:{job_id}")

    def read_document(self, job_id: str) -> bytes | None:
        return self._read_value(f"document:{job_id}")

    def read_result(self, job_id: str) -> bytes | None:
        return self._read_value(f"result:{job_id}")

    # Deleting.

    def delete(self, job_id: str) -> None:
        """Removes every key of the job. The record goes last, so that a
        deletion cut short is made again."""
        self._dictionary.pop(f"call:{job_id}", None)
        self._dictionary.pop(f"ending:{job_id}", None)
        self._delete_value(f"document:{job_id}")
        self._delete_value(f"result:{job_id}")
        self._dictionary.pop(_record_key(job_id), None)

    def expired(self) -> list[str]:
        """The IDs of the jobs past their expiry, finished or not.

        A record that cannot be read is logged and left where it is, until the
        session's Dict is deleted: each listing reads it, so the Dict's expiry
        of an entry that nothing reads never comes for it."""
        now = self._clock()
        expired: list[str] = []
        for key in self._dictionary.all_keys():
            if isinstance(key, str) and key.startswith("job:"):
                job_id = key.removeprefix("job:")
                try:
                    record = self._record(job_id)
                except UnreadableError:
                    _logger.warning("job %s: its record cannot be read", job_id)
                    continue
                if record is not None and record.expired(now):
                    expired.append(job_id)
        return expired

    def _record(self, job_id: str) -> JobRecord | None:
        return self._read_record(_record_key(job_id))

    def _read_record(self, key: str) -> JobRecord | None:
        value = self._dictionary.get(key)
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return JobRecord.from_json(value)
            except ValidationError as error:
                raise UnreadableError(f"{key} does not hold a record") from error
        raise UnreadableError(f"{key} does not hold a record")

    def _write_record(self, job_id: str, record: JobRecord) -> None:
        self._dictionary.put(_record_key(job_id), record.to_json())

    def _drop_document(self, job_id: str) -> None:
        """Deletes the document of a job whose ending is written. A failure is
        logged, not raised: the ending stands, a caller could not write it again,
        and the document stays until the job is deleted."""
        try:
            self._delete_value(f"document:{job_id}")
        except StoreError as error:
            # The failure's type alone: nothing of what the job holds.
            cause = type(error.__cause__).__name__
            _logger.warning("job %s: its document was not deleted: %s", job_id, cause)

    def _failed(self, record: JobRecord, message: str) -> JobRecord:
        return record.moved_to(
            JobStatus.FAILED,
            at=self._clock(),
            ttl=self._ttl,
            error=JobError(message=message),
        )

    def _write_value(self, key: str, value: bytes) -> None:
        """Writes ``value`` under ``key``, or, over a part's size, in parts
        ``<key>:<n>`` with their count, as text, under ``key`` last: a reader
        never sees part of a value."""
        if len(value) <= PART_SIZE:
            self._dictionary.put(key, value)
            return
        starts = range(0, len(value), PART_SIZE)
        for n, start in enumerate(starts):
            self._dictionary.put(f"{key}:{n}", value[start : start + PART_SIZE])
        self._dictionary.put(key, str(len(starts)))

    def _read_value(self, key: str) -> bytes | None:
        value = self._dictionary.get(key)
        if value is None or isinstance(value, bytes):
            return value
        if not isinstance(value, str) or value not in _COUNTS:
            raise UnreadableError(f"{key} holds neither a value nor a count of parts")
        parts: list[bytes] = []
        for n in range(_COUNTS[value]):
            part = self._dictionary.get(f"{key}:{n}")
            # Deleted since the count was read.
            if part is None:
                return None
            if not isinstance(part, bytes):
                raise UnreadableError(f"{key}:{n} does not hold a part")
            parts.append(part)
        return b"".join(parts)

    def _delete_value(self, key: str) -> None:
        """Removes ``key`` and every part it can have, so that parts whose
        count was never written go too. The count goes first."""
        self._dictionary.pop(key, None)
        for n in range(_MOST_PARTS):
            self._dictionary.pop(f"{key}:{n}", None)


def _check_size(value: bytes, limit: int) -> None:
    if len(value) > limit:
        raise ValueTooLargeError(f"{len(value)} bytes, over the limit of {limit}")


def _record_key(job_id: str) -> str:
    return f"job:{job_id}"
