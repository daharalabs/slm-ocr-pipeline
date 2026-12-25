"""The store: what each process writes to it, what is read back and what expires."""

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Literal

import modal
import modal.exception
import pytest
from grpclib.exceptions import StreamTerminatedError
from h2.exceptions import ProtocolError

from fake_dict import FakeDict
from slm_ocr_modal.target.jobs import (
    JobError,
    JobRecord,
    JobStatus,
    TransitionError,
)
from slm_ocr_modal.target.store import (
    Dictionary,
    MemoryDictionary,
    Store,
    StoreUnavailableError,
    UnreadableError,
    ValueTooLargeError,
)

START = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
DAY = timedelta(hours=24)
JOB = "0b6a3f0e-8f53-4f43-9c1e-2a1f0f6d9d11"


class Clock:
    """A clock that moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def pass_time(self, time: timedelta) -> None:
        self.now += time


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def fake() -> FakeDict:
    return FakeDict()


@pytest.fixture
def store(fake: FakeDict, clock: Clock) -> Store:
    return Store(fake, clock=clock)


def test_a_created_job_is_queued_for_a_day(store: Store) -> None:
    assert store.create(JOB)

    record = store.read(JOB)
    assert record is not None
    assert record.status is JobStatus.QUEUED
    assert record.created_at == START
    assert record.expires_at == START + DAY


def test_a_job_that_was_never_created_is_not_there(store: Store) -> None:
    assert store.read(JOB) is None
    assert store.read_call(JOB) is None
    assert store.read_document(JOB) is None
    assert store.read_result(JOB) is None
    assert store.read_ending(JOB) is None


def test_creating_a_job_that_exists_is_refused_and_changes_nothing(
    store: Store, fake: FakeDict, clock: Clock
) -> None:
    store.create(JOB)
    before = dict(fake.values)
    clock.pass_time(timedelta(minutes=1))

    assert not store.create(JOB)

    assert fake.values == before


def test_the_document_and_the_call_are_read_back(store: Store, fake: FakeDict) -> None:
    store.create(JOB)
    store.write_document(JOB, b"%PDF-1.7 ...")
    store.write_call(JOB, "fc-01")

    assert store.read_document(JOB) == b"%PDF-1.7 ..."
    assert store.read_call(JOB) == "fc-01"
    assert set(fake.values) == {f"job:{JOB}", f"document:{JOB}", f"call:{JOB}"}


def test_each_key_is_written_by_its_writer_alone(store: Store, fake: FakeDict) -> None:
    """C188's table: what each step of a job's life writes."""

    def written(step: Callable[[], object]) -> list[str]:
        fake.written.clear()
        step()
        return fake.written.copy()

    job, document, call = f"job:{JOB}", f"document:{JOB}", f"call:{JOB}"
    # `api`.
    assert written(lambda: store.create(JOB)) == [job]
    assert written(lambda: store.write_document(JOB, b"bytes")) == [document]
    assert written(lambda: store.write_call(JOB, "fc-01")) == [call]
    # `parse`, which writes neither the document nor the call's ID.
    assert written(lambda: store.write_attempts(JOB, 1)) == [job]
    assert written(
        lambda: store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")
    ) == [f"result:{JOB}", job]
    # Reading writes nothing.
    assert written(lambda: (store.read(JOB), store.read_result(JOB))) == []


def test_the_backstop_writes_the_ending_and_the_record(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    fake.written.clear()

    store.claim_ending(JOB, "the call was lost")

    assert fake.written == [f"ending:{JOB}", f"job:{JOB}"]


def test_the_memory_dictionary_holds_a_job_through_its_life(clock: Clock) -> None:
    store = Store(MemoryDictionary(), clock=clock)
    document = bytes(5 * 1024**2)

    assert store.create(JOB)
    assert not store.create(JOB)
    store.write_document(JOB, document)
    assert store.read_document(JOB) == document
    store.write_attempts(JOB, 1)
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")

    assert store.read_document(JOB) is None
    assert store.read_result(JOB) == b"{}"
    clock.pass_time(DAY + timedelta(seconds=1))
    assert store.expired() == [JOB]
    assert store.read(JOB) is None
    assert store.expired() == []


def test_a_store_keeps_a_job_for_its_ttl(clock: Clock) -> None:
    store = Store(MemoryDictionary(), ttl=timedelta(minutes=1), clock=clock)

    store.create(JOB)

    record = store.read(JOB)
    assert record is not None
    assert record.expires_at == START + timedelta(minutes=1)


def test_a_store_reads_the_time_in_utc_unless_given_a_clock() -> None:
    store = Store(MemoryDictionary())
    before = datetime.now(UTC)

    store.create(JOB)

    record = store.read(JOB)
    assert record is not None
    assert before <= record.created_at <= datetime.now(UTC)


Outcome = Literal[JobStatus.SUCCEEDED, JobStatus.PARTIAL]


def _finish(store: Store, status: JobStatus) -> JobRecord | None:
    """Ends the job as ``parse`` would, with the finished ``status``."""
    if status is JobStatus.SUCCEEDED:
        return store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")
    if status is JobStatus.PARTIAL:
        return store.finish_with_result(JOB, JobStatus.PARTIAL, b"{}")
    return store.fail(JOB, "it failed")


def _running(store: Store, clock: Clock) -> None:
    """A job that parse has started, a minute after its submission."""
    store.create(JOB)
    store.write_document(JOB, b"%PDF-1.7 ...")
    store.write_call(JOB, "fc-01")
    clock.pass_time(timedelta(minutes=1))
    store.write_attempts(JOB, 1)


def test_the_first_attempt_starts_the_job(store: Store, clock: Clock) -> None:
    _running(store, clock)

    record = store.read(JOB)
    assert record is not None
    assert (record.status, record.attempts) == (JobStatus.RUNNING, 1)
    assert record.started_at == START + timedelta(minutes=1)
    assert record.expires_at == START + DAY


def test_a_later_count_of_attempts_keeps_the_start(store: Store, clock: Clock) -> None:
    _running(store, clock)
    clock.pass_time(timedelta(minutes=1))

    record = store.write_attempts(JOB, 2)

    assert record == store.read(JOB)
    assert record is not None
    assert record.attempts == 2
    assert record.started_at == START + timedelta(minutes=1)


@pytest.mark.parametrize("status", [JobStatus.SUCCEEDED, JobStatus.PARTIAL])
def test_finishing_writes_the_result_and_drops_the_document(
    store: Store, clock: Clock, fake: FakeDict, status: Outcome
) -> None:
    _running(store, clock)
    clock.pass_time(timedelta(minutes=1))

    record = store.finish_with_result(JOB, status, b'{"pages": []}')

    assert record == store.read(JOB)
    assert record is not None
    assert (record.status, record.attempts) == (status, 1)
    assert record.finished_at == START + timedelta(minutes=2)
    assert record.expires_at == START + timedelta(minutes=2) + DAY
    assert store.read_result(JOB) == b'{"pages": []}'
    assert store.read_document(JOB) is None
    assert f"document:{JOB}" not in fake.values


def test_the_result_is_written_before_the_ending_it_belongs_to(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    fake.written.clear()

    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")

    assert fake.written == [f"result:{JOB}", f"job:{JOB}"]


@pytest.mark.parametrize("started", [False, True])
def test_a_job_can_fail_before_it_runs_and_while_it_does(
    store: Store, clock: Clock, started: bool
) -> None:
    if started:
        _running(store, clock)
    else:
        store.create(JOB)
        store.write_document(JOB, b"%PDF-1.7 ...")

    record = store.fail(JOB, "no result could be produced")

    assert record == store.read(JOB)
    assert record is not None
    assert record.status is JobStatus.FAILED
    assert record.error == JobError(message="no result could be produced")
    assert record.expires_at == clock.now + DAY
    assert store.read_result(JOB) is None
    assert store.read_document(JOB) is None


def test_a_queued_job_cannot_succeed_and_no_result_is_written(
    store: Store, fake: FakeDict
) -> None:
    store.create(JOB)
    before = dict(fake.values)

    with pytest.raises(TransitionError):
        store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")

    assert fake.values == before


WRITES: list[Callable[[Store], object]] = [
    lambda store: store.write_attempts(JOB, 2),
    lambda store: store.finish_with_result(JOB, JobStatus.PARTIAL, b"other"),
    lambda store: store.fail(JOB, "again"),
]


@pytest.mark.parametrize("write", WRITES)
def test_a_finished_record_written_again_is_refused(
    store: Store, clock: Clock, fake: FakeDict, write: Callable[[Store], object]
) -> None:
    _running(store, clock)
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")
    before = dict(fake.values)

    with pytest.raises(TransitionError):
        write(store)

    assert fake.values == before


@pytest.mark.parametrize("write", WRITES)
def test_a_job_that_is_gone_is_not_written_again(
    store: Store, fake: FakeDict, write: Callable[[Store], object]
) -> None:
    assert write(store) is None

    assert fake.values == {}


@pytest.mark.parametrize(
    "status", [JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED]
)
def test_a_status_read_of_a_finished_job_touches_only_its_record(
    store: Store, clock: Clock, fake: FakeDict, status: JobStatus
) -> None:
    _running(store, clock)
    _finish(store, status)
    fake.read.clear()

    store.read(JOB)

    assert fake.read == [f"job:{JOB}"]


def test_a_status_read_of_an_unfinished_job_reads_no_document_or_result(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    fake.read.clear()

    store.read(JOB)

    assert fake.read == [f"job:{JOB}"]


def test_a_finished_job_is_gone_after_its_expiry_and_its_keys_deleted(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")

    clock.pass_time(DAY)
    assert store.read(JOB) is not None
    clock.pass_time(timedelta(seconds=1))

    assert store.read(JOB) is None
    assert fake.values == {}


def test_finishing_starts_the_expiry_again(store: Store, clock: Clock) -> None:
    _running(store, clock)
    clock.pass_time(timedelta(hours=23))
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")

    # A day and more after the submission, and under a day after the finish.
    clock.pass_time(timedelta(hours=23))

    assert store.read(JOB) is not None


def test_an_expired_job_whose_call_may_still_run_is_kept(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    before = dict(fake.values)
    clock.pass_time(2 * DAY)

    record = store.read(JOB)

    assert record is not None
    assert record.status is JobStatus.RUNNING
    assert record.expired(clock.now)
    assert fake.values == before


def test_an_expired_unfinished_job_with_no_call_is_deleted(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    store.create(JOB)
    store.write_document(JOB, b"%PDF-1.7 ...")
    clock.pass_time(DAY + timedelta(seconds=1))

    assert store.read(JOB) is None

    assert fake.values == {}


def test_deleting_a_job_removes_every_key_of_it_alone(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    store.create("other")
    other = dict(fake.values)
    _running(store, clock)
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}")
    store.write_document(JOB, b"left over")
    fake.values[f"ending:{JOB}"] = "claimed"

    store.delete(JOB)

    assert fake.values == other


def test_deleting_takes_the_record_last(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    fake.popped.clear()

    store.delete(JOB)

    # A deletion cut short leaves the record, so it is made again: it is popped
    # once, after every other key.
    assert fake.popped.index(f"job:{JOB}") == len(fake.popped) - 1


@pytest.mark.parametrize("kind", ["document", "result"])
def test_deleting_takes_a_values_count_before_its_parts(
    store: Store, fake: FakeDict, kind: str
) -> None:
    store.create(JOB)

    store.delete(JOB)

    # So that no count is left naming parts that have gone.
    popped = [key for key in fake.popped if key.startswith(f"{kind}:")]
    assert popped[0] == f"{kind}:{JOB}"


def test_the_expired_jobs_are_listed(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    store.create("finished")
    store.fail("finished", "it failed")
    store.create("unfinished")
    store.write_document("unfinished", b"bytes")
    clock.pass_time(DAY)
    store.create("fresh")
    clock.pass_time(timedelta(seconds=1))
    before = dict(fake.values)
    fake.read.clear()

    assert sorted(store.expired()) == ["finished", "unfinished"]

    # Listing reads records alone, and deletes nothing.
    assert sorted(fake.read) == ["job:finished", "job:fresh", "job:unfinished"]
    assert fake.values == before


def test_claiming_an_ending_ends_the_job_failed(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    clock.pass_time(timedelta(minutes=1))

    ending = store.claim_ending(JOB, "the call was lost")

    assert ending is not None
    assert ending.status is JobStatus.FAILED
    assert ending.error == JobError(message="the call was lost")
    assert ending.finished_at == START + timedelta(minutes=2)
    assert ending.expires_at == START + timedelta(minutes=2) + DAY
    assert (ending.attempts, ending.started_at) == (1, START + timedelta(minutes=1))
    assert store.read(JOB) == ending
    assert store.read_ending(JOB) == ending
    assert fake.values[f"job:{JOB}"] == fake.values[f"ending:{JOB}"]
    assert f"document:{JOB}" not in fake.values


def test_claiming_an_ending_twice_keeps_the_first(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    first = store.claim_ending(JOB, "the first")
    claimed = fake.values[f"ending:{JOB}"]
    clock.pass_time(timedelta(minutes=1))

    second = store.claim_ending(JOB, "the second")

    assert second == first
    assert fake.values[f"ending:{JOB}"] == claimed
    assert fake.values[f"job:{JOB}"] == claimed


def test_two_claims_that_both_saw_the_job_unfinished_answer_the_first(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    """A second reader claims after the first one's claim and before its copy."""
    _running(store, clock)
    other: list[object] = []

    def claim_meanwhile(key: str) -> None:
        if key == f"job:{JOB}":
            fake.before_put = lambda key: None
            clock.pass_time(timedelta(minutes=1))
            other.append(store.claim_ending(JOB, "the second"))

    fake.before_put = claim_meanwhile

    first = store.claim_ending(JOB, "the first")

    assert first is not None
    assert first.error == JobError(message="the first")
    assert other == [first]
    assert fake.values[f"job:{JOB}"] == fake.values[f"ending:{JOB}"]


@pytest.mark.parametrize(
    "status", [JobStatus.SUCCEEDED, JobStatus.PARTIAL, JobStatus.FAILED]
)
def test_a_claim_on_a_finished_job_writes_nothing(
    store: Store, clock: Clock, fake: FakeDict, status: JobStatus
) -> None:
    """What a read meets when `parse` ended the job after the read's first look."""
    _running(store, clock)
    finished = _finish(store, status)
    before = dict(fake.values)

    assert store.claim_ending(JOB, "the call was lost") == finished

    assert fake.values == before


def test_a_claim_on_a_job_that_is_gone_writes_nothing(
    store: Store, fake: FakeDict
) -> None:
    assert store.claim_ending(JOB, "the call was lost") is None

    assert fake.values == {}


def test_a_claim_on_a_job_deleted_under_it_writes_no_record(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)

    def delete_meanwhile(key: str) -> None:
        if key == f"ending:{JOB}":
            fake.before_get = lambda key: None
            store.delete(JOB)

    fake.before_get = delete_meanwhile

    assert store.claim_ending(JOB, "the call was lost") is None

    assert fake.values == {}


@pytest.mark.parametrize("finished", [False, True])
def test_a_claim_on_an_expired_job_deletes_it(
    store: Store, clock: Clock, fake: FakeDict, finished: bool
) -> None:
    _running(store, clock)
    if finished:
        _finish(store, JobStatus.SUCCEEDED)
    clock.pass_time(DAY + timedelta(hours=6))
    fake.written.clear()

    assert store.claim_ending(JOB, "the call was lost") is None

    # Deleted, not ended and given another day.
    assert fake.written == []
    assert fake.values == {}


@pytest.mark.parametrize(
    ("hook", "moment"),
    [
        ("before_put", f"ending:{JOB}"),
        ("before_get", f"ending:{JOB}"),
        ("before_put", f"job:{JOB}"),
    ],
)
def test_a_claim_that_a_sweep_deletes_under_leaves_no_key(
    store: Store, clock: Clock, fake: FakeDict, hook: str, moment: str
) -> None:
    """The job expires while it is being claimed, and a sweep that sees that
    deletes it between two of the claim's operations."""
    _running(store, clock)

    def nothing(key: str) -> None:
        pass

    def sweep(key: str) -> None:
        if key == moment:
            setattr(fake, hook, nothing)
            clock.pass_time(DAY)
            store.delete(JOB)

    setattr(fake, hook, sweep)

    assert store.claim_ending(JOB, "the call was lost") is None

    assert fake.values == {}


ENDINGS: list[Callable[[Store], JobRecord | None]] = [
    lambda store: store.finish_with_result(JOB, JobStatus.SUCCEEDED, b"{}"),
    lambda store: store.fail(JOB, "it failed"),
    lambda store: store.claim_ending(JOB, "the call was lost"),
]


@pytest.mark.parametrize(
    "failure",
    [
        StreamTerminatedError("Connection lost"),
        modal.exception.DeserializationError("Failed to deserialize"),
    ],
)
@pytest.mark.parametrize("end", ENDINGS, ids=["finish", "fail", "claim"])
def test_an_ending_stands_when_its_document_cannot_be_deleted(
    store: Store,
    clock: Clock,
    fake: FakeDict,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    end: Callable[[Store], JobRecord | None],
    failure: Exception,
) -> None:
    _running(store, clock)
    pop = fake.pop

    def keep_the_document(key: str, default: object) -> object:
        if key.startswith("document:"):
            raise failure
        return pop(key, default)

    monkeypatch.setattr(fake, "pop", keep_the_document)

    with caplog.at_level(logging.WARNING):
        ended = end(store)

    assert ended is not None
    assert ended.status.finished
    assert store.read(JOB) == ended
    [logged] = caplog.records
    assert JOB in logged.getMessage()
    assert "%PDF" not in caplog.text

    # The document stays until the job is deleted.
    assert store.read_document(JOB) == b"%PDF-1.7 ..."
    monkeypatch.setattr(fake, "pop", pop)
    store.delete(JOB)
    assert fake.values == {}


MIB = 1024**2


def _large(mib: int) -> bytes:
    """``mib`` MiB in which no two parts are alike."""
    return b"".join(bytes([n % 251]) * MIB for n in range(mib))


@pytest.mark.parametrize(
    ("kind", "mib", "parts"), [("document", 10, 3), ("result", 16, 4)]
)
def test_a_large_value_is_stored_in_parts_and_its_count_written_last(
    store: Store, clock: Clock, fake: FakeDict, kind: str, mib: int, parts: int
) -> None:
    value = _large(mib)
    _running(store, clock)
    fake.written.clear()
    seen_before_the_count: list[bytes | None] = []

    def read_first(key: str) -> None:
        if key == f"{kind}:{JOB}":
            fake.before_put = lambda key: None
            seen_before_the_count.append(_read(store, kind))

    # The document the job was given is in the way of seeing none.
    fake.values.pop(f"document:{JOB}")
    fake.before_put = read_first

    _write(store, kind, value)

    keys = [f"{kind}:{JOB}:{n}" for n in range(parts)]
    assert [k for k in fake.written if k.startswith(kind)] == [*keys, f"{kind}:{JOB}"]
    assert all(len(fake.values[key]) <= 4 * MIB for key in keys)
    assert fake.values[f"{kind}:{JOB}"] == str(parts)
    assert seen_before_the_count == [None]
    assert _read(store, kind) == value


def _write(store: Store, kind: str, value: bytes) -> None:
    if kind == "document":
        store.write_document(JOB, value)
    else:
        store.finish_with_result(JOB, JobStatus.SUCCEEDED, value)


def _read(store: Store, kind: str) -> bytes | None:
    return store.read_document(JOB) if kind == "document" else store.read_result(JOB)


def test_a_value_of_one_part_is_stored_under_its_key(
    store: Store, fake: FakeDict
) -> None:
    value = _large(4)

    store.write_document(JOB, value)

    assert fake.values == {f"document:{JOB}": value}
    assert store.read_document(JOB) == value


def test_deleting_a_job_removes_every_part(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    store.finish_with_result(JOB, JobStatus.SUCCEEDED, _large(16))
    store.write_document(JOB, _large(10))

    store.delete(JOB)

    assert fake.values == {}


@pytest.mark.parametrize("kind", ["document", "result"])
def test_deleting_removes_the_parts_of_a_value_that_was_cut_short(
    store: Store, fake: FakeDict, kind: str
) -> None:
    """Parts written, the writer lost before the key that names their count."""
    store.create(JOB)
    for n in range(3):
        fake.values[f"{kind}:{JOB}:{n}"] = b"part"

    assert _read(store, kind) is None
    store.delete(JOB)

    assert fake.values == {}


def test_a_value_with_a_part_already_deleted_is_no_value(
    store: Store, fake: FakeDict
) -> None:
    store.write_document(JOB, _large(10))
    del fake.values[f"document:{JOB}:1"]

    assert store.read_document(JOB) is None


def test_a_result_over_16_mib_is_refused_before_it_is_written(
    store: Store, clock: Clock, fake: FakeDict
) -> None:
    _running(store, clock)
    before = dict(fake.values)

    with pytest.raises(ValueTooLargeError):
        store.finish_with_result(JOB, JobStatus.SUCCEEDED, bytes(16 * MIB + 1))

    assert fake.values == before


def test_a_document_over_10_mib_is_refused_before_it_is_written(
    store: Store, fake: FakeDict
) -> None:
    with pytest.raises(ValueTooLargeError):
        store.write_document(JOB, bytes(10 * MIB + 1))

    assert fake.values == {}


def a_modal_dict_is_a_dictionary(dictionary: modal.Dict) -> Dictionary:
    """Nothing calls it: pyright checks that the client's Dict fits."""
    return dictionary


OPERATIONS: list[Callable[[Store], object]] = [
    lambda store: store.create(JOB),
    lambda store: store.read(JOB),
    lambda store: store.write_document(JOB, b"bytes"),
    lambda store: store.write_call(JOB, "fc-01"),
    lambda store: store.write_attempts(JOB, 1),
    lambda store: store.claim_ending(JOB, "why"),
    lambda store: store.read_result(JOB),
    lambda store: store.delete(JOB),
    lambda store: store.expired(),
]


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_dictionary_that_fails_makes_the_store_unavailable(
    store: Store, fake: FakeDict, operation: Callable[[Store], object]
) -> None:
    fake.failure = modal.exception.ConnectionError("Could not connect")

    with pytest.raises(StoreUnavailableError) as raised:
        operation(store)

    assert raised.value.__cause__ is fake.failure


# A call, and a stream.
A_CALL_AND_A_STREAM: list[Callable[[Store], object]] = [
    lambda store: store.create(JOB),
    lambda store: store.expired(),
]


@pytest.mark.parametrize(
    "failure",
    [
        modal.exception.ServiceError("unavailable"),
        modal.exception.NotFoundError("no such Dict"),
        modal.exception.RequestSizeError("Dict.put request is too large"),
        OSError("reset"),
        # What the client lets out that is not its own: a lost connection, the
        # last attempt of a call or a stream, which is not retried.
        StreamTerminatedError("Connection lost"),
        ProtocolError("Invalid input ConnectionInputs.SEND_HEADERS"),
        # grpclib's own failure on a connection that closed under a call.
        AttributeError("'NoneType' object has no attribute '_write_appdata'"),
    ],
)
@pytest.mark.parametrize("operation", A_CALL_AND_A_STREAM, ids=["create", "expired"])
def test_every_failure_of_the_client_makes_the_store_unavailable(
    store: Store,
    fake: FakeDict,
    operation: Callable[[Store], object],
    failure: Exception,
) -> None:
    fake.failure = failure

    with pytest.raises(StoreUnavailableError) as raised:
        operation(store)

    assert raised.value.__cause__ is failure


def test_a_listing_of_the_keys_cut_part_of_the_way_makes_the_store_unavailable(
    store: Store, fake: FakeDict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut() -> Iterator[object]:
        yield f"job:{JOB}"
        raise StreamTerminatedError("Stream reset by remote party")

    monkeypatch.setattr(fake, "keys", cut)

    with pytest.raises(StoreUnavailableError):
        store.expired()


def test_a_value_the_client_cannot_read_is_unreadable(
    store: Store, fake: FakeDict
) -> None:
    fake.failure = modal.exception.DeserializationError("Failed to deserialize")

    with pytest.raises(UnreadableError):
        store.read(JOB)


@pytest.mark.parametrize(
    "value",
    ["not json", '{"status": "queued"}', b'{"status": "queued"}'],
)
@pytest.mark.parametrize("key", ["job", "ending"])
def test_a_key_that_holds_no_record_is_unreadable(
    store: Store, fake: FakeDict, key: str, value: str | bytes
) -> None:
    fake.values[f"{key}:{JOB}"] = value

    with pytest.raises(UnreadableError):
        store.read(JOB) if key == "job" else store.read_ending(JOB)


def test_a_call_id_that_is_not_text_is_unreadable(store: Store, fake: FakeDict) -> None:
    fake.values[f"call:{JOB}"] = b"fc-01"

    with pytest.raises(UnreadableError):
        store.read_call(JOB)


@pytest.mark.parametrize("count", ["two", "-1", "0", "5", "9999999999"])
def test_a_count_of_parts_that_no_value_has_is_unreadable(
    store: Store, fake: FakeDict, count: str
) -> None:
    fake.values[f"result:{JOB}"] = count

    with pytest.raises(UnreadableError):
        store.read_result(JOB)


@pytest.mark.parametrize("value", [1, ["1"], {"1": 1}])
def test_a_value_that_is_neither_bytes_nor_a_count_is_unreadable(
    store: Store, fake: FakeDict, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    def get(key: str) -> object:
        return value

    monkeypatch.setattr(fake, "get", get)

    with pytest.raises(UnreadableError):
        store.read_result(JOB)


def test_a_part_that_is_not_bytes_is_unreadable(store: Store, fake: FakeDict) -> None:
    fake.values[f"result:{JOB}"] = "1"
    fake.values[f"result:{JOB}:0"] = "text"

    with pytest.raises(UnreadableError):
        store.read_result(JOB)


def test_an_unreadable_record_does_not_stop_the_listing_of_expired_jobs(
    store: Store, clock: Clock, fake: FakeDict, caplog: pytest.LogCaptureFixture
) -> None:
    fake.values["job:broken"] = "not json"
    store.create("old")
    clock.pass_time(DAY + timedelta(seconds=1))

    with caplog.at_level(logging.WARNING):
        assert store.expired() == ["old"]

    [logged] = caplog.records
    assert "broken" in logged.getMessage()
    assert "not json" not in caplog.text
