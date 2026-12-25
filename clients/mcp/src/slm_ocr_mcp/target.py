"""One call's dealings with a target: submit a document, wait for its job, read
its result (C141).

A submission is sent again only when it certainly made no job, but for one
answer: a 503 ``service_unavailable`` is sent again though it does not show it,
and the call no longer says that no job was made. A read is repeated on anything
that may pass. Both give up at the call's deadline.
"""

import email.utils
import re
import ssl
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import anyio
import httpx

from slm_ocr_mcp.redaction import redact


@dataclass(frozen=True)
class Limits:
    """The time limits of one request, in seconds."""

    connect: float = 10.0
    pool: float = 10.0
    # Between bytes written.
    write: float = 30.0
    # Above what a target may take after the last byte of a document.
    submission_read: float = 75.0
    read: float = 30.0
    # One submission, from its first byte to the last of its answer: above the
    # 75 s a gateway allows for receiving a request and the 90 s of its route
    # (C136, C132).
    submission_total: float = 180.0


@dataclass(frozen=True)
class Pacing:
    """The pauses between polls, and between attempts: the first, each next one
    ``growth`` times the last, up to ``longest``."""

    first: float = 1.0
    growth: float = 1.5
    longest: float = 10.0

    def pauses(self) -> Iterator[float]:
        pause = self.first
        while True:
            yield pause
            pause = min(pause * self.growth, self.longest)


class Deadline:
    """When a call gives up, from when it was made."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._started = anyio.current_time()

    def elapsed(self) -> float:
        return anyio.current_time() - self._started

    def remaining(self) -> float:
        return self.seconds - self.elapsed()


class TargetError(Exception):
    """Why a call has no result. Its message is the tool's answer."""


class JobOverError(TargetError):
    """The job will never have a result to give, so another call submits the
    document again."""


# Nothing was sent: no connection was made.
_NOT_CONNECTED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
# A read answered so may succeed later.
_PASSING = (429, 502, 503, 504)
_JOB_ID = re.compile(r"[A-Za-z0-9_-]+")
# What is said once a submission has been answered 503.
_MAY_EXIST = (
    "A job may have been made on the target, since an answer of 503 does not show "
    "that none was."
)


def _jobs_made(may_exist: bool) -> str:
    """What to say of the jobs a submission that was not taken has made."""
    return _MAY_EXIST if may_exist else "No job was made."


def _refuse_certificate(error: BaseException) -> None:
    """Give up at once on a certificate that cannot be verified: a later attempt
    meets the same one."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            raise TargetError(
                "The target's certificate could not be verified. For a private "
                "certificate authority, set SLM_OCR_MCP_CA_FILE."
            ) from None
        cause = cause.__cause__ or cause.__context__


def _json_object(response: httpx.Response) -> dict[str, object]:
    """The answer's body, if it is a JSON object, or an empty one."""
    try:
        body: object = response.json()
    except ValueError:
        return {}
    return cast("dict[str, object]", body) if isinstance(body, dict) else {}


def _retry_after(response: httpx.Response) -> float | None:
    """The seconds a ``Retry-After`` header asks for, if it says."""
    value = response.headers.get("retry-after", "").strip()
    if value.isdecimal():
        return float(value)
    try:
        at = email.utils.parsedate_to_datetime(value)
        return max(0.0, (at - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError):
        return None


def _perimeter_refusal(status: int) -> str:
    return (
        f"The target's perimeter refused the credentials ({status}). Check "
        "SLM_OCR_MCP_AUTH and the credential it sends."
    )


def _outcome_unknown(reason: str) -> TargetError:
    return TargetError(
        f"The submission's outcome is unknown ({reason}): a job may exist on the "
        "target, so the document was not sent again. Calling parse_document again "
        "submits it anew."
    )


class Call:
    """One call of the tool, against the target that ``client`` is set up for."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        limits: Limits,
        pacing: Pacing,
        deadline: Deadline,
        report: Callable[[str], Awaitable[None]],
        secrets: Sequence[str],
    ) -> None:
        self._secrets = secrets
        self._client = client
        self._url = url + "/v1/jobs"
        self._pacing = pacing
        self._deadline = deadline
        self._report = report
        self._submission_total = limits.submission_total
        self._submission = httpx.Timeout(
            connect=limits.connect,
            pool=limits.pool,
            write=limits.write,
            read=limits.submission_read,
        )
        self._read = httpx.Timeout(
            connect=limits.connect,
            pool=limits.pool,
            write=limits.write,
            read=limits.read,
        )

    def _said(self, value: object) -> str:
        """A string a target wrote, short and on one line, or nothing."""
        if not isinstance(value, str):
            return ""
        # Redacted before it is cut: a cut credential would not be found.
        shown = redact(value, self._secrets)[:500]
        return "".join(c if c.isprintable() else " " for c in shown)

    async def _pause(self, seconds: float, message: str) -> None:
        """Wait, reporting progress at least as often as the longest poll."""
        while seconds > 0:
            await self._report(message)
            step = min(seconds, self._pacing.longest)
            await anyio.sleep(step)
            seconds -= step

    async def _pause_to_retry(
        self, pauses: Iterator[float], asked: float | None, message: str
    ) -> bool:
        """Pause before another attempt: as long as was ``asked``, or with
        back-off. ``False``, at once, if the deadline leaves no time for one."""
        remaining = self._deadline.remaining()
        if remaining <= 0 or (asked or 0) > remaining:
            return False
        pause = next(pauses)
        if asked is not None:
            pause = max(asked, self._pacing.first)
        await self._pause(min(pause, remaining), message)
        return True

    async def submit(self, document: bytes) -> str:
        """The ID of the job made for ``document``."""
        pauses = self._pacing.pauses()
        # Whether an earlier attempt may have made a job.
        may_exist = False
        while True:
            try:
                # Shielded, so that a cancelled call still learns of the job it
                # made. The request's limits are each on one read or write, so
                # the whole of it has a bound here, which nothing else can give
                # it while it is shielded.
                answers: list[httpx.Response] = []
                with anyio.move_on_after(self._submission_total, shield=True):
                    answers.append(
                        await self._client.post(
                            self._url,
                            files={"document": ("document", document)},
                            timeout=self._submission,
                        )
                    )
            except _NOT_CONNECTED as error:
                _refuse_certificate(error)
                problem, asked = "the target could not be reached", None
            except httpx.HTTPError as error:
                raise _outcome_unknown(type(error).__name__) from None
            else:
                if not answers:
                    raise _outcome_unknown(
                        f"no whole answer within {self._submission_total:g} s"
                    )
                [response] = answers
                if response.status_code == 202:
                    return self._job_id(response)
                problem = self._not_taken(response, may_exist)
                asked = _retry_after(response)
                may_exist = may_exist or response.status_code == 503
            if not await self._pause_to_retry(
                pauses, asked, f"{problem}; submitting again"
            ):
                raise self._not_submitted(problem, may_exist)

    def _not_submitted(self, problem: str, may_exist: bool) -> TargetError:
        why = (
            f"{problem}, and the deadline of {self._deadline.seconds:g} s leaves no "
            "time to try again."
        )
        if may_exist:
            return TargetError(
                f"The submission's outcome is unknown: {why} {_MAY_EXIST} Calling "
                "parse_document again submits the document anew."
            )
        return TargetError(
            f"The document was not submitted, and no job was made: {why}"
        )

    def _job_id(self, response: httpx.Response) -> str:
        job_id = _json_object(response).get("job_id")
        # It becomes a segment of the paths that are read.
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise _outcome_unknown("an accepted answer without a job ID")
        return job_id

    def _not_taken(self, response: httpx.Response, may_exist: bool) -> str:
        """Why a submission was not taken, if it can be sent again. Raises for
        any other answer."""
        status = response.status_code
        body = _json_object(response)
        code = body.get("code")
        # The perimeter refuses before the target, so a 429 made no job. A 503
        # `service_unavailable` is sent again too (C141), though the Kubernetes
        # API also answers it when the reply to the job's transaction is lost
        # after it ran (docs/job-store.md; issue #194).
        if status == 429:
            return "the perimeter limits the rate of requests (429)"
        if status == 503 and code == "service_unavailable":
            return "the target cannot take a document now (503)"
        if status in (401, 403):
            raise TargetError(f"{_perimeter_refusal(status)} {_jobs_made(may_exist)}")
        if status in (404, 405):
            raise TargetError(
                f"The submission was answered {status}: SLM_OCR_MCP_URL may not be "
                "the target's base URL." + (f" {_MAY_EXIST}" if may_exist else "")
            )
        if 400 <= status < 500:
            said = (self._said(code), self._said(body.get("detail")))
            reason = ": ".join(filter(None, said))
            raise TargetError(
                f"The target refused the document ({status})"
                + (f": {reason}" if reason else "")
                + f". {_jobs_made(may_exist)}"
            )
        raise _outcome_unknown(f"answered {status}")

    async def finished(self, job_id: str, *, continued: bool) -> str:
        """The status of a job that has a result, ``succeeded`` or ``partial``,
        once it has one. A ``continued`` job is read at once."""
        pauses = self._pacing.pauses()
        if not continued:
            await self._pause(
                min(next(pauses), self._deadline.remaining()),
                f"job {job_id} is queued",
            )
        while True:
            job = await self._answer(job_id, "")
            status = job.get("status")
            if status in ("succeeded", "partial"):
                return str(status)
            if status == "failed":
                error = job.get("error")
                why = (
                    cast("dict[str, object]", error) if isinstance(error, dict) else {}
                )
                raise JobOverError(
                    f"Job {job_id} failed: {self._said(why.get('code'))}: "
                    f"{self._said(why.get('message'))}"
                )
            if status not in ("queued", "running"):
                raise TargetError(f"Job {job_id} has a status the tool does not know.")
            remaining = self._deadline.remaining()
            if remaining <= 0:
                raise self._out_of_time(job_id, f"it is {status}")
            await self._pause(
                min(next(pauses), remaining),
                f"job {job_id} is {status}, after {self._deadline.elapsed():.0f} s",
            )

    async def result(self, job_id: str) -> dict[str, object]:
        """The result of a finished job."""
        return await self._answer(job_id, "/result")

    def _out_of_time(self, job_id: str, state: str) -> TargetError:
        return TargetError(
            f"Job {job_id} had not finished after {self._deadline.seconds:g} s: "
            f"{state}. It runs on: call parse_document again with the same file to "
            "continue it, without submitting the document again."
        )

    async def _answer(self, job_id: str, what: str) -> dict[str, object]:
        """The body of a read of the job, repeated on what may pass."""
        pauses = self._pacing.pauses()
        while True:
            asked = None
            try:
                # Past the deadline, one last read is given a moment.
                with anyio.fail_after(
                    max(self._deadline.remaining(), self._pacing.first)
                ):
                    response = await self._client.get(
                        f"{self._url}/{job_id}{what}", timeout=self._read
                    )
            except TimeoutError:
                problem = "a read of it had no answer"
            except httpx.TransportError as error:
                _refuse_certificate(error)
                problem = "the target could not be reached"
            except httpx.HTTPError as error:
                raise TargetError(
                    f"A read of job {job_id} failed: {type(error).__name__}."
                ) from None
            else:
                if response.status_code == 200:
                    return _json_object(response)
                problem = self._not_read(job_id, response)
                asked = _retry_after(response)
            if not await self._pause_to_retry(
                pauses, asked, f"job {job_id}: {problem}"
            ):
                raise self._out_of_time(job_id, problem)

    def _not_read(self, job_id: str, response: httpx.Response) -> str:
        """Why a read that can be repeated failed. Raises for any other answer."""
        status = response.status_code
        code = _json_object(response).get("code")
        if status in _PASSING:
            return f"a read of it was answered {status}"
        if status == 409 and code == "job_not_finished":
            return "its result is not ready"
        if status == 409 and code == "job_failed":
            raise JobOverError(f"Job {job_id} failed, so it has no result.")
        if status == 404 and code == "job_not_found":
            raise JobOverError(
                f"Job {job_id} is not on the target any more (job_not_found). Call "
                "parse_document again to submit the document anew."
            )
        if status in (401, 403):
            raise TargetError(f"{_perimeter_refusal(status)} Job {job_id} was made.")
        raise TargetError(
            f"A read of job {job_id} was answered {status}"
            + (f": {said}." if (said := self._said(code)) else ".")
        )
