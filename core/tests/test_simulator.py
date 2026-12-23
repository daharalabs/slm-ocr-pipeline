"""Pins down the behaviour of the engine **simulator** that later tasks rely on."""

import base64
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from simulator_support import MODEL, Simulator, send


def chat(content: object) -> dict[str, object]:
    return {"model": MODEL, "messages": [{"role": "user", "content": content}]}


def image_url(size: int) -> str:
    """A data URL of `size` bytes. Any bytes do: the simulator does not decode them."""
    content = (bytes(range(256)) * (size // 256 + 1))[:size]
    return f"data:image/png;base64,{base64.b64encode(content).decode()}"


def image_request(url: str) -> dict[str, object]:
    return chat(
        [
            {"type": "image_url", "image_url": {"url": url}},
            {"type": "text", "text": "describe"},
        ]
    )


def test_a_text_request_is_answered_by_echo(simulator: Simulator) -> None:
    response = send(f"{simulator.url}/v1/chat/completions", chat("Total due: 42 EUR"))

    assert response.status == 200
    choice = response.json()["choices"][0]
    assert choice["message"]["content"] == "Total due: 42 EUR"
    assert choice["finish_reason"] == "stop"


def test_an_image_request_is_echoed_whole_beyond_the_default_context_window(
    simulator: Simulator,
) -> None:
    # At the default window of 1,024 tokens, the echo of this image is cut short.
    url = image_url(20_000)

    response = send(f"{simulator.url}/v1/chat/completions", image_request(url))

    assert response.status == 200
    choice = response.json()["choices"][0]
    assert choice["finish_reason"] == "stop"
    assert choice["message"]["content"] == f"image: {url}\ndescribe"


def test_a_request_body_over_the_default_limit_is_echoed_whole(
    simulator: Simulator,
) -> None:
    # 4,000,000 bytes make a body of 5.3 MB. The default limit is 4 MB, and over
    # it the answer is a 200 with an empty body.
    url = image_url(4_000_000)

    response = send(f"{simulator.url}/v1/chat/completions", image_request(url))

    assert response.status == 200
    assert response.body
    assert (
        response.json()["choices"][0]["message"]["content"] == f"image: {url}\ndescribe"
    )


def test_requests_beyond_the_free_slots_show_as_waiting_in_the_metrics(
    simulator: Simulator,
) -> None:
    assert simulator.gauge("num_requests_waiting") == 0

    # Two more requests than the two that `max-num-seqs` lets run at once.
    with simulator.time_to_first_token("2s"), ThreadPoolExecutor(max_workers=4) as pool:
        replies = [
            pool.submit(send, f"{simulator.url}/v1/chat/completions", chat("hi"))
            for _ in range(4)
        ]
        deadline = time.monotonic() + 2
        while (
            waiting := simulator.gauge("num_requests_waiting")
        ) == 0 and time.monotonic() < deadline:
            time.sleep(0.05)

    assert waiting > 0
    assert [reply.result().status for reply in replies] == [200] * 4


def test_a_raised_time_to_first_token_is_back_at_zero_afterwards(
    simulator: Simulator,
) -> None:
    def time_to_first_token() -> str:
        configuration = send(f"{simulator.url}/admin/config").json()
        return configuration["latencies"]["time-to-first-token"]

    def fail_while_raised() -> None:
        with simulator.time_to_first_token("300ms"):
            assert time_to_first_token() == "300ms"
            raise RuntimeError("the test body fails")

    with pytest.raises(RuntimeError, match="the test body fails"):
        fail_while_raised()

    assert time_to_first_token() == "0s"


def test_abandoned_requests_are_gone_once_the_latency_block_is_left(
    simulator: Simulator,
) -> None:
    completions = f"{simulator.url}/v1/chat/completions"
    running = simulator.gauge("num_requests_running")

    def give_up_on_a_request(_: int) -> None:
        with pytest.raises(TimeoutError):
            send(completions, chat("hi"), timeout=0.5)

    # Two hold the two slots of `max-num-seqs` and one waits behind them.
    with simulator.time_to_first_token("2s"), ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(give_up_on_a_request, range(3)))

    assert simulator.gauge("num_requests_waiting") == 0
    # Compared with before, as the simulator can lose an update to this gauge.
    assert simulator.gauge("num_requests_running") == running
    started = time.monotonic()
    assert send(completions, chat("hi")).status == 200
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("status", [429, 500, 503])
def test_the_error_header_gets_the_status_it_asks_for(
    simulator: Simulator, status: int
) -> None:
    response = send(
        f"{simulator.url}/v1/chat/completions",
        chat("hi"),
        headers={"X-Return-Error": str(status)},
    )

    assert response.status == status


def test_the_strict_service_rejects_a_request_that_breaks_the_engine_schema(
    simulator: Simulator,
) -> None:
    request = chat("hi") | {"temperature": "warm"}

    assert send(f"{simulator.strict_url}/v1/chat/completions", request).status == 400
    # Only strictness rejects it: the service the project uses accepts it.
    assert send(f"{simulator.url}/v1/chat/completions", request).status == 200


def test_the_strict_service_accepts_an_image_with_the_engine_sampling_fields(
    simulator: Simulator,
) -> None:
    request = image_request(image_url(5_000)) | {"repetition_penalty": 1.1, "top_k": 20}

    assert send(f"{simulator.strict_url}/v1/chat/completions", request).status == 200
