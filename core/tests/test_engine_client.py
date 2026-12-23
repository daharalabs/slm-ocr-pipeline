"""The engine client against an ``httpx.MockTransport``: what it sends, what it
returns, what it retries and which error each failure raises."""

import asyncio
import json
import pickle
import socket
import ssl
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from slm_ocr.engine import (
    Completion,
    EngineClient,
    EngineError,
    EngineRejectedError,
    EngineTimeoutError,
    EngineUnavailableError,
    FinishReason,
    MalformedResponseError,
    RetryPolicy,
    Timeouts,
)

pytestmark = pytest.mark.anyio

PNG = b"\x89PNG\r\n\x1a\n"


def chat_completion(
    content: object = "Total due: 42 EUR", finish_reason: object = "stop"
) -> dict[str, object]:
    """A response body shaped as vLLM's."""
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "test/recogniser",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


async def read_page(client: EngineClient) -> Completion:
    return await client.complete(PNG, media_type="image/png", prompt="Read the page.")


async def test_a_completion_sends_the_image_and_the_prompt_and_returns_the_answer() -> (
    None
):
    seen: list[httpx.Request] = []

    def engine(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=chat_completion())

    async with EngineClient(
        "http://engine:8000", "test/recogniser", transport=httpx.MockTransport(engine)
    ) as client:
        completion = await read_page(client)

    assert completion == Completion(
        text="Total due: 42 EUR",
        finish_reason=FinishReason.STOP,
        prompt_tokens=11,
        completion_tokens=7,
        attempts=1,
    )
    assert not completion.cut_off
    [request] = seen
    assert request.method == "POST"
    assert str(request.url) == "http://engine:8000/v1/chat/completions"
    assert json.loads(request.content) == {
        "model": "test/recogniser",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
                    },
                    {"type": "text", "text": "Read the page."},
                ],
            }
        ],
    }


async def test_extra_headers_and_sampling_fields_reach_the_request() -> None:
    seen: list[httpx.Request] = []

    def engine(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=chat_completion())

    async with EngineClient(
        "http://engine:8000",
        "test/recogniser",
        headers={"Modal-Key": "wk-1", "Modal-Secret": "ws-2"},
        transport=httpx.MockTransport(engine),
    ) as client:
        await client.complete(
            PNG,
            media_type="image/png",
            prompt="Read the page.",
            sampling={"repetition_penalty": 1.1, "top_k": 20, "max_tokens": 64},
        )

    [request] = seen
    assert request.headers["Modal-Key"] == "wk-1"
    assert request.headers["Modal-Secret"] == "ws-2"
    body = json.loads(request.content)
    assert body["repetition_penalty"] == 1.1
    assert body["top_k"] == 20
    assert body["max_tokens"] == 64
    assert body["model"] == "test/recogniser"


@pytest.mark.parametrize("field", ["model", "messages", "stream"])
async def test_a_sampling_field_cannot_replace_what_the_client_sends(
    field: str,
) -> None:
    def engine(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request is expected")

    async with EngineClient(
        "http://engine:8000", "test/recogniser", transport=httpx.MockTransport(engine)
    ) as client:
        with pytest.raises(ValueError, match=field):
            await client.complete(
                PNG, media_type="image/png", prompt="x", sampling={field: True}
            )


async def test_a_completion_that_stops_at_the_token_limit_is_marked_cut_off() -> None:
    def engine(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=chat_completion("Total", "length"))

    async with EngineClient(
        "http://engine:8000", "test/recogniser", transport=httpx.MockTransport(engine)
    ) as client:
        completion = await read_page(client)

    assert completion.text == "Total"
    assert completion.finish_reason is FinishReason.LENGTH
    assert completion.cut_off


def answering(response: httpx.Response) -> EngineClient:
    """A client whose engine gives this answer to every request."""
    return EngineClient(
        "http://engine:8000",
        "test/recogniser",
        transport=httpx.MockTransport(lambda request: response),
    )


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"", "Invalid JSON"),
        (b'{"choices": [', "Invalid JSON"),
        (b"<html>bad gateway</html>", "Invalid JSON"),
        (b"{}", "choices: Field required"),
        ({"choices": []}, "choices: "),
        ({"error": {"message": "no"}}, "choices: Field required"),
        (chat_completion(content=None), "choices.0.message.content: "),
        (chat_completion(content=7), "choices.0.message.content: "),
        (chat_completion(finish_reason=None), "choices.0.finish_reason: "),
        # The engine gave up on the request, so the text is not its answer.
        (chat_completion(finish_reason="abort"), "choices.0.finish_reason: "),
        ({**chat_completion(), "usage": None}, "usage: "),
        ({**chat_completion(), "usage": {"prompt_tokens": 1}}, "usage.completion_"),
    ],
)
async def test_an_answer_that_is_not_a_usable_completion_is_an_error(
    body: bytes | dict[str, object], reason: str
) -> None:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()

    async with answering(httpx.Response(200, content=content)) as client:
        with pytest.raises(MalformedResponseError, match=reason) as raised:
            await read_page(client)

    assert raised.value.body == content.decode()


async def test_an_error_message_does_not_quote_the_answer() -> None:
    # What an engine answers can quote the document, and messages reach logs.
    body = chat_completion(content=["Salary: 90000"])

    async with answering(httpx.Response(200, json=body)) as client:
        with pytest.raises(MalformedResponseError) as raised:
            await read_page(client)

    assert "90000" not in printed(raised.value)
    assert "90000" in raised.value.body


@pytest.mark.parametrize(
    "failure",
    [
        EngineTimeoutError("the engine did not answer in time", attempts=2),
        EngineUnavailableError("unavailable", attempts=4, status=503),
        EngineRejectedError(400, "bad request", attempts=3),
        MalformedResponseError("usage: Field required", "{}", attempts=2),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_an_error_survives_pickling(failure: EngineError) -> None:
    # As it must to be raised in another process.
    restored = pickle.loads(pickle.dumps(failure))  # noqa: S301 - our own bytes

    assert type(restored) is type(failure)
    assert str(restored) == str(failure)
    assert restored.args == failure.args
    assert vars(restored) == vars(failure)


class FakeTime:
    """A clock that moves only when the client sleeps, and records each sleep."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class ScriptedEngine:
    """Gives the outcomes in order, then the last one for every later request."""

    def __init__(self, *outcomes: httpx.Response | Exception) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def client_for(
    engine: ScriptedEngine,
    time: FakeTime,
    retry: RetryPolicy | None = None,
    timeouts: Timeouts | None = None,
    random: float = 1.0,
) -> EngineClient:
    """A client that waits on ``time`` and draws ``random`` for every jitter."""
    return EngineClient(
        "http://engine:8000",
        "test/recogniser",
        transport=httpx.MockTransport(engine),
        retry=retry or RetryPolicy(),
        timeouts=timeouts or Timeouts(),
        sleep=time.sleep,
        clock=time.clock,
        random=lambda: random,
    )


def ok() -> httpx.Response:
    return httpx.Response(200, json=chat_completion())


def error(status: int, **headers: str) -> httpx.Response:
    return httpx.Response(status, headers=headers, text=f"error {status}")


CONNECTION_ERRORS = [
    httpx.ConnectError("refused"),
    httpx.ConnectTimeout("no route"),
    httpx.ReadError("reset by peer"),
    httpx.WriteError("broken pipe"),
    httpx.RemoteProtocolError("server disconnected"),
]


@pytest.mark.parametrize(
    "failure",
    [error(429), error(502), error(503), error(504), *CONNECTION_ERRORS],
    ids=lambda failure: getattr(failure, "status_code", type(failure).__name__),
)
async def test_a_passing_failure_is_retried_until_the_engine_answers(
    failure: httpx.Response | Exception,
) -> None:
    engine, time = ScriptedEngine(failure, failure, ok()), FakeTime()

    async with client_for(engine, time) as client:
        completion = await read_page(client)

    assert completion.text == "Total due: 42 EUR"
    assert len(engine.requests) == 3
    assert len(time.sleeps) == 2


@pytest.mark.parametrize("attempts", [1, 3, 6])
async def test_the_client_gives_up_after_the_set_number_of_attempts(
    attempts: int,
) -> None:
    engine, time = ScriptedEngine(error(503)), FakeTime()

    async with client_for(engine, time, RetryPolicy(max_attempts=attempts)) as client:
        with pytest.raises(EngineUnavailableError, match="status 503") as raised:
            await read_page(client)

    assert raised.value.attempts == attempts
    assert raised.value.status == 503
    assert len(engine.requests) == attempts
    assert len(time.sleeps) == attempts - 1


async def test_a_completion_says_how_many_times_the_request_was_sent() -> None:
    engine, time = ScriptedEngine(error(503), error(503), ok()), FakeTime()

    async with client_for(engine, time) as client:
        completion = await read_page(client)

    assert completion.attempts == 3


@pytest.mark.parametrize(
    ("last", "kind"),
    [
        (error(400), EngineRejectedError),
        (httpx.ReadTimeout("slow"), EngineTimeoutError),
        (httpx.UnsupportedProtocol("ftp"), EngineUnavailableError),
        (httpx.Response(200, content=b"{}"), MalformedResponseError),
        (
            httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                stream=httpx.ByteStream(b"not gzip"),
            ),
            MalformedResponseError,
        ),
    ],
    ids=["rejected", "timed out", "not sent", "not a completion", "not decodable"],
)
async def test_an_error_says_how_many_times_the_request_was_sent(
    last: httpx.Response | Exception, kind: type[EngineError]
) -> None:
    engine, time = ScriptedEngine(error(503), error(503), last), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(kind) as raised:
            await read_page(client)

    assert raised.value.attempts == 3


async def test_an_engine_that_cannot_be_reached_is_unavailable() -> None:
    refused = httpx.ConnectError("refused")
    engine, time = ScriptedEngine(refused), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineUnavailableError, match="ConnectError") as raised:
            await read_page(client)

    assert raised.value.attempts == 4
    assert raised.value.status is None
    assert raised.value.__cause__ is refused


@pytest.mark.parametrize(
    ("random", "delays"),
    [
        # The shortest and the longest wait of each step: half of it to all of it.
        (0.0, [0.5, 1.0, 2.0, 4.0, 5.0, 5.0]),
        (1.0, [1.0, 2.0, 4.0, 8.0, 10.0, 10.0]),
        (0.5, [0.75, 1.5, 3.0, 6.0, 7.5, 7.5]),
    ],
)
async def test_the_wait_doubles_up_to_a_limit_with_jitter(
    random: float, delays: list[float]
) -> None:
    engine, time = ScriptedEngine(error(503)), FakeTime()
    retry = RetryPolicy(max_attempts=7, initial_backoff=1.0, max_backoff=10.0)

    async with client_for(engine, time, retry, random=random) as client:
        with pytest.raises(EngineUnavailableError):
            await read_page(client)

    assert time.sleeps == delays


@pytest.mark.parametrize(
    ("headers", "delay"),
    [
        ({"Retry-After": "7"}, 7.0),
        ({"Retry-After": "0"}, 0.0),
        # A date is counted from the engine's own clock, when it sends one.
        (
            {
                "Date": "Wed, 23 Dec 2026 06:00:00 GMT",
                "Retry-After": "Wed, 23 Dec 2026 06:00:12 GMT",
            },
            12.0,
        ),
        # Already past.
        ({"Retry-After": "Wed, 23 Dec 2020 06:00:00 GMT"}, 0.0),
        # Neither form, so the usual backoff applies.
        ({"Retry-After": "soon"}, 1.0),
        ({"Retry-After": "-5"}, 1.0),
        # A date with a field too large for the parser is neither form as well.
        ({"Retry-After": "Wed, 23 Dec 99999999999999999999 06:00:00 GMT"}, 1.0),
        # Such a `Date` is no clock to count from, so ours is used.
        (
            {
                "Date": "Wed, 23 Dec 99999999999999999999 06:00:00 GMT",
                "Retry-After": "Wed, 23 Dec 2020 06:00:00 GMT",
            },
            0.0,
        ),
    ],
)
async def test_the_wait_the_engine_asks_for_is_honoured(
    headers: dict[str, str], delay: float
) -> None:
    engine, time = ScriptedEngine(error(429, **headers), ok()), FakeTime()

    async with client_for(engine, time) as client:
        await read_page(client)

    assert time.sleeps == [delay]


@pytest.mark.parametrize("status", [303, 400, 401, 404, 413, 422, 500, 501])
async def test_any_other_error_status_is_raised_at_once(status: int) -> None:
    engine, time = ScriptedEngine(error(status)), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineRejectedError, match=str(status)) as raised:
            await read_page(client)

    assert raised.value.status == status
    assert raised.value.body == f"error {status}"
    assert f"error {status}" not in str(raised.value)
    assert len(engine.requests) == 1
    assert time.sleeps == []


async def test_a_redirect_is_not_followed() -> None:
    # Following it would send the document to whatever host the answer names.
    elsewhere = error(307, Location="http://elsewhere:8000/v1/chat/completions")
    engine, time = ScriptedEngine(elsewhere, ok()), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineRejectedError, match="307"):
            await read_page(client)

    assert len(engine.requests) == 1


async def test_a_wait_longer_than_the_overall_timeout_leaves_is_not_started() -> None:
    engine = ScriptedEngine(error(503, **{"Retry-After": "30"}))
    time = FakeTime()

    async with client_for(engine, time, timeouts=Timeouts(overall=20)) as client:
        with pytest.raises(EngineUnavailableError, match="overall timeout") as raised:
            await read_page(client)

    assert raised.value.attempts == 1
    assert raised.value.status == 503
    assert time.sleeps == []


async def test_the_overall_timeout_cuts_retries_short() -> None:
    engine, time = ScriptedEngine(error(503)), FakeTime()
    retry = RetryPolicy(max_attempts=10, initial_backoff=1.0)

    # Waits of 1, 2 and 4 s fit in 10 s; the next, of 8 s, would not.
    async with client_for(engine, time, retry, Timeouts(overall=10)) as client:
        with pytest.raises(EngineUnavailableError, match="overall timeout") as raised:
            await read_page(client)

    assert time.sleeps == [1.0, 2.0, 4.0]
    assert raised.value.attempts == 4


async def test_an_attempt_still_running_at_the_overall_timeout_is_abandoned() -> None:
    async def engine(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the client should have given up")

    async with EngineClient(
        "http://engine:8000",
        "test/recogniser",
        transport=httpx.MockTransport(engine),
        timeouts=Timeouts(overall=0.05),
    ) as client:
        with pytest.raises(
            EngineTimeoutError, match=r"overall timeout of 0\.05 s"
        ) as raised:
            await read_page(client)

    assert raised.value.attempts == 1


async def test_the_overall_timeout_counts_the_attempts_before_it() -> None:
    requests: list[httpx.Request] = []

    async def engine(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) < 3:
            return error(503, **{"Retry-After": "0"})
        await asyncio.sleep(30)
        raise AssertionError("the client should have given up")

    async with EngineClient(
        "http://engine:8000",
        "test/recogniser",
        transport=httpx.MockTransport(engine),
        timeouts=Timeouts(overall=0.2),
    ) as client:
        with pytest.raises(EngineTimeoutError) as raised:
            await read_page(client)

    assert raised.value.attempts == 3


@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("slow"), httpx.WriteTimeout("slow"), httpx.PoolTimeout("busy")],
    ids=lambda failure: type(failure).__name__,
)
async def test_a_timeout_after_connecting_is_not_retried(failure: Exception) -> None:
    engine, time = ScriptedEngine(failure), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineTimeoutError, match=type(failure).__name__):
            await read_page(client)

    assert len(engine.requests) == 1


async def test_the_timeouts_are_set_on_each_request() -> None:
    engine, time = ScriptedEngine(ok()), FakeTime()
    timeouts = Timeouts(connect=2, read=30, overall=60)

    async with client_for(engine, time, timeouts=timeouts) as client:
        await read_page(client)

    [request] = engine.requests
    assert request.extensions["timeout"] == {
        "connect": 2,
        "read": 30,
        "write": 30,
        # Waiting for a free connection is bounded by the overall timeout alone.
        "pool": None,
    }


async def test_a_failure_that_another_attempt_cannot_mend_is_not_retried() -> None:
    engine, time = ScriptedEngine(httpx.UnsupportedProtocol("ftp")), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineUnavailableError, match="UnsupportedProtocol"):
            await read_page(client)

    assert len(engine.requests) == 1


async def test_an_answer_that_cannot_be_decoded_is_an_error() -> None:
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx.ByteStream(b"not gzip"),
    )

    async with answering(response) as client:
        with pytest.raises(MalformedResponseError, match="DecodingError"):
            await read_page(client)


def test_a_policy_without_an_attempt_is_refused() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=0)


def printed(error: BaseException) -> str:
    """What a log shows of ``error``, its causes included."""
    return "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    "value",
    [
        # As of a secret read from a file.
        "ws-SECRET123\n",
        "ws-SECRET123\r\nX-Injected: 1",
        "ws-SECRET123\x00",
        " ws-SECRET123",
        "ws-SECRET123\t",
        "ws-SECRET123-é",
    ],
)
def test_an_illegal_header_value_is_refused_without_quoting_it(value: str) -> None:
    with pytest.raises(ValueError, match="Modal-Secret") as raised:
        EngineClient(
            "http://engine:8000",
            "test/recogniser",
            headers={"Modal-Key": "wk-1", "Modal-Secret": value},
        )

    assert "SECRET123" not in printed(raised.value)


@pytest.mark.parametrize("value", ["", "Bearer ws-1", "a \t b", "!~"])
async def test_a_legal_header_value_is_accepted(value: str) -> None:
    engine = ScriptedEngine(ok())

    async with EngineClient(
        "http://engine:8000",
        "test/recogniser",
        headers={"X-Extra": value},
        transport=httpx.MockTransport(engine),
    ) as client:
        await read_page(client)

    assert engine.requests[0].headers["X-Extra"] == value


@pytest.mark.parametrize("call", [read_page, EngineClient.wait_until_ready])
async def test_a_header_refused_while_sending_is_not_in_the_traceback(
    call: Callable[[EngineClient], Awaitable[object]],
) -> None:
    # The transport's message quotes the value it refuses.
    refusal = httpx.LocalProtocolError("Illegal header value b'ws-SECRET123'")

    async with client_for(ScriptedEngine(refusal), FakeTime()) as client:
        with pytest.raises(EngineUnavailableError, match="LocalProtocol") as raised:
            await call(client)

    assert "SECRET123" not in printed(raised.value)


class RefusingContext(ssl.SSLContext):
    """Counts the TLS handshakes asked of it, and refuses each."""

    handshakes = 0

    def wrap_bio(self, *args: Any, **kwargs: Any) -> ssl.SSLObject:
        self.handshakes += 1
        raise ssl.SSLError("refused by the context")


async def test_the_given_ssl_context_is_the_one_used_for_tls() -> None:
    context = RefusingContext(ssl.PROTOCOL_TLS_CLIENT)

    # It only has to accept the connection that the handshake would run over.
    with socket.create_server(("127.0.0.1", 0)) as server:
        url = f"https://127.0.0.1:{server.getsockname()[1]}"
        async with EngineClient(
            url,
            "test/recogniser",
            ssl_context=context,
            retry=RetryPolicy(max_attempts=1),
        ) as client:
            with pytest.raises(EngineUnavailableError, match="ConnectError"):
                await read_page(client)

    assert context.handshakes == 1


async def test_the_readiness_check_waits_out_a_cold_start() -> None:
    engine = ScriptedEngine(
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("still loading"),
        error(503),
        httpx.Response(200),
    )
    time = FakeTime()

    async with client_for(engine, time) as client:
        await client.wait_until_ready(timeout=60, interval=2)

    assert time.sleeps == [2, 2, 2]
    assert [(request.method, str(request.url)) for request in engine.requests] == [
        ("GET", "http://engine:8000/health")
    ] * 4


@pytest.mark.parametrize("status", [303, 408, 429, 500, 502, 503, 504])
async def test_the_readiness_check_keeps_waiting_through(status: int) -> None:
    engine, time = ScriptedEngine(error(status), httpx.Response(200)), FakeTime()

    async with client_for(engine, time) as client:
        await client.wait_until_ready()

    assert len(engine.requests) == 2


async def test_the_readiness_check_sends_the_extra_headers() -> None:
    seen: list[httpx.Request] = []

    def engine(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async with EngineClient(
        "http://engine:8000",
        "test/recogniser",
        headers={"Modal-Key": "wk-1"},
        transport=httpx.MockTransport(engine),
    ) as client:
        await client.wait_until_ready()

    assert seen[0].headers["Modal-Key"] == "wk-1"


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_the_readiness_check_does_not_wait_out_a_wrong_request(
    status: int,
) -> None:
    engine, time = ScriptedEngine(error(status)), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineRejectedError) as raised:
            await client.wait_until_ready()

    assert raised.value.status == status
    assert raised.value.attempts == 1
    assert time.sleeps == []


async def test_the_readiness_check_does_not_wait_out_a_wrong_protocol() -> None:
    engine, time = ScriptedEngine(httpx.UnsupportedProtocol("ftp")), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(
            EngineUnavailableError, match="UnsupportedProtocol"
        ) as raised:
            await client.wait_until_ready()

    assert raised.value.attempts == 1
    assert time.sleeps == []


@pytest.mark.parametrize(
    ("outcome", "last"),
    [
        (error(503), "status 503"),
        (
            httpx.ConnectError("certificate verify failed"),
            "ConnectError: certificate verify failed",
        ),
        # An `httpx` timeout often has no message of its own.
        (httpx.ReadTimeout(""), "ReadTimeout"),
    ],
)
async def test_an_engine_that_is_not_ready_in_time_is_a_timeout(
    outcome: httpx.Response | Exception, last: str
) -> None:
    engine, time = ScriptedEngine(outcome), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineTimeoutError) as raised:
            await client.wait_until_ready(timeout=10, interval=1)

    assert str(raised.value) == f"the engine was not ready within 10 s: {last}"
    cause = outcome if isinstance(outcome, Exception) else None
    assert raised.value.__cause__ is cause
    assert raised.value.attempts == 10
    assert time.sleeps == [1] * 9


async def test_a_readiness_timeout_blames_the_last_attempt_alone() -> None:
    engine, time = ScriptedEngine(httpx.ConnectError("refused"), error(503)), FakeTime()

    async with client_for(engine, time) as client:
        with pytest.raises(EngineTimeoutError, match="status 503") as raised:
            await client.wait_until_ready(timeout=10, interval=1)

    assert raised.value.__cause__ is None


async def test_a_readiness_request_that_hangs_is_abandoned_at_the_timeout() -> None:
    async def engine(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the client should have given up")

    async with EngineClient(
        "http://engine:8000", "test/recogniser", transport=httpx.MockTransport(engine)
    ) as client:
        with pytest.raises(EngineTimeoutError, match=r"within 0\.05 s") as raised:
            await client.wait_until_ready(timeout=0.05)

    assert raised.value.attempts == 1
