"""How the suite watches a job: it polls until the job is finished, and no
longer than it is told to."""

import httpx
import pytest

from slm_ocr_contract.suite.jobs import watch


def client_of(*statuses: str) -> httpx.Client:
    """A client of a target whose job reads give these statuses in turn, the last
    for ever. Its result is never there."""
    remaining = list(statuses)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/result"):
            return httpx.Response(409)
        status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return httpx.Response(200, json={"job_id": "j1", "status": status})

    return httpx.Client(transport=httpx.MockTransport(answer), base_url="http://t")


def test_a_job_is_read_until_it_is_finished_and_then_a_few_times_more() -> None:
    client = client_of("queued", "running", "succeeded")

    history = watch(client, "j1", interval=0, timeout=5)

    assert history.statuses == ["queued", "running", *["succeeded"] * 4]
    assert len(history.reads) == 3


def test_a_job_that_does_not_finish_in_time_fails() -> None:
    client = client_of("running")

    with pytest.raises(AssertionError, match=r"still running after 0\.05 s"):
        watch(client, "j1", interval=0.01, timeout=0.05)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"status": 404}),
        httpx.Response(200, json={"job_id": "j1"}),
        httpx.Response(200, json={"job_id": "j1", "status": "done"}),
    ],
    ids=["not-found", "no-status", "unknown-status"],
)
def test_a_read_that_does_not_give_a_status_fails(response: httpx.Response) -> None:
    transport = httpx.MockTransport(lambda _: response)
    client = httpx.Client(transport=transport, base_url="http://t")

    with pytest.raises(AssertionError, match="status"):
        watch(client, "j1", interval=0, timeout=5)
