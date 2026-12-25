# Engine simulator

The **simulator** stands in for an **engine**: it answers the OpenAI-compatible API without loading a **recogniser**, so code that talks to an engine can be developed and tested with no GPU ([D15](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/01-decisions.md), row V10 of the [deviations register](deviations.md)). It is [`llm-d-inference-sim`](https://github.com/llm-d/llm-d-inference-sim), Apache-2.0, used as published and pinned in [`compose.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/compose.yaml) by tag and multi-platform digest (`linux/amd64`, `linux/arm64`). Dependabot proposes updates.

It is used by the tests, locally and in CI, and for local work. It takes the engine's place on the Kubernetes **target** too, with the same settings, [slowed on kind](kubernetes.md#the-workloads). It says nothing about recognition quality, speed or cost, so no published figure comes from it.

## Running it

`just sim` runs two services in the foreground, bound to the loopback interface only, because the simulator's admin endpoint takes no credentials:

| Service | Address | Difference |
| --- | --- | --- |
| `simulator` | `http://127.0.0.1:18000` | The simulator as the project uses it. |
| `simulator-strict` | `http://127.0.0.1:18001` | Also rejects request bodies that break vLLM's request schema. |

`SLM_OCR_SIM_PORT` and `SLM_OCR_SIM_STRICT_PORT` change the host ports; set to an empty value, a free port is chosen. Ctrl-C stops the services, and `docker compose down` removes them.

```sh
curl -s http://127.0.0.1:18000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "test/recogniser", "messages": [{"role": "user", "content": "hello"}]}'
```

## In the tests

A test that takes the `simulator` fixture ([`core/tests/conftest.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/core/tests/conftest.py)) gets a `Simulator` with two base URLs, `url` and `strict_url`, and is marked `simulator`:

```python
from simulator_support import MODEL, Simulator


def test_something(simulator: Simulator) -> None:
    with simulator.time_to_first_token("2s"):
        ...  # Requests to simulator.url are slow here, and only here.
```

The services start once per test session, on free ports and under a Compose project of their own, so a run does not disturb `just sim`; they are removed when the session ends. The first run downloads the image. If the services fail to start, the error ends with their last log lines.

A run that is killed, by SIGTERM for example, removes nothing and can leave a project named `slm-ocr-sim-test-<id>`. `docker compose ls --all` lists it, and `docker compose -p <name> down` removes it.

Without Docker, the marked tests are skipped and the summary says why. With `SLM_OCR_REQUIRE_SIMULATOR=1`, as in CI, they fail instead. `uv run pytest -m "not simulator"` leaves them out.

A test that changes a setting through `POST /admin/config` puts it back, because all tests share the running services. `Simulator.time_to_first_token` does that for the latency. It also waits for the requests that met the delay, abandoned ones included (see [Limits](#limits)), so leaving the block takes as long as the delay. A test of a client's timeout therefore sets the delay only a little above that timeout.

## Settings

Both services read [`simulator/config.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/simulator/config.yaml); `simulator-strict` adds the `--strict` flag.

| Setting | Value | Why |
| --- | --- | --- |
| `model` | `test/recogniser` | The served model name. A request for any other model gets 404. |
| `mode` | `echo` | The answer is the text that was sent, so a test knows what to expect. |
| `max-request-body-size-mb` | 16 | Above the largest request the project sends, one page as a base64 image. |
| `max-model-len` | 4000000 | So that echo is not cut short below the body limit. |
| `max-num-seqs` | 2 | Requests served at once; a few more are enough to fill the queue. |
| `time-to-first-token`, `inter-token-latency` | `0s` | Tests are fast unless they ask for latency. |
| `engine`, `port` | `vllm`, 8000 | The engine whose API and metrics are imitated, and the port inside the container. |

`GET /admin/config` shows the settings in force. `POST /admin/config` changes some while the simulator runs, latencies among them (`{"latencies": {"time-to-first-token": "500ms"}}`). The request header `X-Return-Error: <status>` makes one chat completion fail with that status. `/metrics` serves vLLM's queue gauges, `vllm:num_requests_running` and `vllm:num_requests_waiting`, and `/health/ready` says when it is ready.

## Limits

These are where the simulator differs from what one might assume. The figures come from the check of v1.1.0 on an Apple M6 with Docker 29.9, whose commands are in the [milestone 2 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-02-contracts.md#the-simulator-check-done-2026-12-22).

- **Images are not decoded or validated.** Any data URL is accepted, invalid base64 included. A passing test says nothing about whether an engine could read the image.
- **Echo has its own format.** It returns the content of the last message only. A string comes back as it is. For a list of parts, the parts are joined by a newline, an image as `image: ` followed by its URL: an image and then the text `describe` come back as `image: data:image/png;base64,…` and `describe` on two lines.
- **The default context window cuts echo.** `max-model-len` defaults to 1,024 tokens, and echo is cut to what is left of it, with `finish_reason: "length"`. At the default, a 5,000-byte image was echoed whole and a 20,000-byte image was cut (16,904 of 26,706 characters); where the cut falls depends on the content. A text prompt that alone exceeds the window gets 400. A small `max_tokens` cuts a response the same way, at any window.
- **Over the body limit, the answer is not an error status.** The default limit is 4 MB. A 6 MB request got status 200 with an empty body and a closed connection, and a client still sending may see a broken pipe instead. A client has to treat an empty body as a failure.
- **Strict validation is fixed at startup.** `POST /admin/config` refuses `strict`, which is why there are two services. Strict validation checks requests against vLLM 0.21.0's request schema.
- **A request is not cancelled when its client disconnects.** An abandoned request holds its slot until its delay ends, and later requests queue behind it.
- **`vllm:num_requests_running` can be wrong after many requests at once.** The simulator adds to and subtracts from this gauge through a channel that holds twice `max-num-seqs` updates, and drops an update when the channel is full, so the error stays until a restart. After a few hundred requests sent 50 at a time, it read well above zero with nothing running; it can also read below zero. A test does not rely on its being zero. The channel behind `vllm:num_requests_waiting` holds 2,000 updates.
