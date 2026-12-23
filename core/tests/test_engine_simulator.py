"""The engine client against the **simulator**, over real connections."""

import base64
import socket
import time
from collections.abc import Mapping

import pytest

from simulator_support import MODEL, Simulator
from slm_ocr.engine import (
    Completion,
    EngineClient,
    EngineRejectedError,
    EngineTimeoutError,
    EngineUnavailableError,
    FinishReason,
    RetryPolicy,
    Timeouts,
)

pytestmark = pytest.mark.anyio

# Any bytes do: the simulator does not decode them.
IMAGE = bytes(range(256)) * 20
PROMPT = "Read the page."
# What the simulator's echo mode answers to a request for `IMAGE` and `PROMPT`.
ECHO = f"image: data:image/png;base64,{base64.b64encode(IMAGE).decode()}\n{PROMPT}"


class Waits:
    """Stands in for sleeping: records each wait and returns at once."""

    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


async def read_page(
    client: EngineClient, sampling: Mapping[str, object] | None = None
) -> Completion:
    return await client.complete(
        IMAGE, media_type="image/png", prompt=PROMPT, sampling=sampling
    )


def closed_port() -> int:
    """A port that was free a moment ago and has no listener."""
    # It is closed rather than held, as macOS leaves a connection to a bound,
    # silent port unanswered.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        return unused.getsockname()[1]


async def test_an_image_request_returns_the_engine_answer(
    simulator: Simulator,
) -> None:
    async with EngineClient(simulator.url, MODEL) as client:
        await client.wait_until_ready(timeout=10)
        completion = await read_page(client)

    assert completion.text == ECHO
    assert completion.finish_reason is FinishReason.STOP
    assert not completion.cut_off
    assert completion.prompt_tokens > 0
    assert completion.completion_tokens > 0


async def test_a_proxy_in_the_environment_is_not_used(
    simulator: Simulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing listens on the proxy's port, so a request sent through it fails.
    proxy = f"http://127.0.0.1:{closed_port()}"
    for variable in ("HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(variable, proxy)
        monkeypatch.setenv(variable.lower(), proxy)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    async with EngineClient(simulator.url, MODEL) as client:
        completion = await read_page(client)

    assert completion.text == ECHO


async def test_the_engine_request_schema_accepts_what_the_client_sends(
    simulator: Simulator,
) -> None:
    sampling = {"max_tokens": 100_000, "repetition_penalty": 1.1, "top_k": 20}

    async with EngineClient(simulator.strict_url, MODEL) as client:
        completion = await read_page(client, sampling)
        # The strict service does check: it refuses a field of the wrong type.
        with pytest.raises(EngineRejectedError) as raised:
            await read_page(client, {"temperature": "warm"})

    assert completion.text == ECHO
    assert raised.value.status == 400


async def test_an_answer_cut_off_by_the_token_limit_is_marked(
    simulator: Simulator,
) -> None:
    async with EngineClient(simulator.url, MODEL) as client:
        completion = await read_page(client, {"max_tokens": 4})

    assert completion.finish_reason is FinishReason.LENGTH
    assert completion.cut_off
    assert completion.completion_tokens == 4
    assert ECHO.startswith(completion.text)
    assert completion.text != ECHO


async def test_an_unavailable_engine_is_retried_to_the_limit(
    simulator: Simulator,
) -> None:
    waits = Waits()

    async with EngineClient(
        simulator.url,
        MODEL,
        headers={"X-Return-Error": "503"},
        retry=RetryPolicy(max_attempts=3),
        sleep=waits,
    ) as client:
        with pytest.raises(EngineUnavailableError) as raised:
            await read_page(client)

    assert (raised.value.attempts, raised.value.status) == (3, 503)
    assert len(waits.seconds) == 2


async def test_a_bad_request_is_raised_at_once(simulator: Simulator) -> None:
    waits = Waits()

    async with EngineClient(
        simulator.url, MODEL, headers={"X-Return-Error": "400"}, sleep=waits
    ) as client:
        with pytest.raises(EngineRejectedError) as raised:
            await read_page(client)

    assert raised.value.status == 400
    assert "X-Return-Error" in raised.value.body
    assert waits.seconds == []


async def test_a_model_the_engine_does_not_serve_is_rejected(
    simulator: Simulator,
) -> None:
    async with EngineClient(simulator.url, "no-such-model") as client:
        with pytest.raises(EngineRejectedError) as raised:
            await read_page(client)

    assert raised.value.status == 404
    assert "no-such-model" in raised.value.body


async def test_an_engine_slower_than_the_read_timeout_is_a_timeout(
    simulator: Simulator,
) -> None:
    async with EngineClient(
        simulator.url, MODEL, timeouts=Timeouts(read=0.5)
    ) as client:
        with simulator.time_to_first_token("2s"):
            started = time.monotonic()
            with pytest.raises(EngineTimeoutError, match="ReadTimeout"):
                await read_page(client)
            elapsed = time.monotonic() - started

    # After the read timeout, and before the engine would have answered.
    assert 0.5 <= elapsed < 1.5


async def test_nothing_listening_on_the_port_is_unavailable() -> None:
    waits = Waits()
    url = f"http://127.0.0.1:{closed_port()}"

    async with EngineClient(url, MODEL, sleep=waits) as client:
        with pytest.raises(EngineUnavailableError, match="ConnectError") as raised:
            await read_page(client)

    assert (raised.value.attempts, raised.value.status) == (4, None)
    assert len(waits.seconds) == 3
