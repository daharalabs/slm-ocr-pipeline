"""What the in-memory implementation does beyond what the suite asks of every
target. The suite covers the rest, over real HTTP (``just contract``)."""

import asyncio
import json
import struct
import time
import warnings
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any

import httpx
import pytest
import uvicorn
from PIL import Image, PngImagePlugin
from pypdf import PdfReader
from starlette.applications import Starlette

from slm_ocr_contract.memory import __main__ as serve
from slm_ocr_contract.memory import app as memory
from slm_ocr_contract.outcomes import Outcome
from slm_ocr_contract.suite.checks import CONTRACTS, check_response
from slm_ocr_contract.suite.documents import (
    BODY_ALLOWANCE,
    MULTIPART,
    Part,
    document_part,
    fixture,
    multipart,
    pdf_of_pages,
    png_of_pixels,
)

SUBMISSION = multipart(document_part(fixture("one-page.pdf")))


def send(
    app: Starlette,
    method: str,
    path: str,
    body: bytes = b"",
    content_type: str = MULTIPART,
) -> httpx.Response:
    """Send one request to the application, in this process."""

    async def request() -> httpx.Response:
        # A 500 is an answer here, as it is over a network.
        transport = httpx.ASGITransport(app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://memory"
        ) as client:
            headers = {"content-type": content_type}
            return await client.request(method, path, content=body, headers=headers)

    return asyncio.run(request())


def problem(response: httpx.Response) -> dict[str, Any]:
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["status"] == response.status_code
    assert body["title"]
    return body


@pytest.mark.parametrize(
    "path", ["/", "/v1", "/v1/jobs/", "/v2/jobs", "/v1/jobs/j1/unknown"]
)
def test_an_unknown_path_is_a_problem_detail_and_no_redirect(path: str) -> None:
    response = send(memory.create_app(), "POST", path)

    assert response.status_code == 404
    # The contract's codes are for its own operations; this is none of them.
    assert "code" not in problem(response)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "OPTIONS"])
def test_a_wrong_method_is_a_problem_detail_that_names_the_right_one(
    method: str,
) -> None:
    response = send(memory.create_app(), method, "/v1/jobs")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert "code" not in problem(response)


def test_an_unexpected_failure_is_an_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object) -> bool:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(memory, "count_pages", fail)

    response = send(memory.create_app(), "POST", "/v1/jobs", SUBMISSION)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (500, "internal_error")
    assert "secret detail" not in response.text


def test_a_body_cut_off_after_the_document_is_not_multipart() -> None:
    # The document part is complete, but the body never ends.
    cut = multipart(document_part(fixture("one-page.pdf")), Part("note", b"n"))[:-60]

    response = send(memory.create_app(), "POST", "/v1/jobs", cut)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (400, "missing_document")


def test_a_body_over_the_allowance_is_refused_unread() -> None:
    padding = Part("padding", bytes(BODY_ALLOWANCE))
    oversized = multipart(padding, document_part(fixture("one-page.pdf")))

    response = send(memory.create_app(), "POST", "/v1/jobs", oversized)

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (413, "document_too_large")


def submit_document(app: Starlette, document: bytes) -> httpx.Response:
    return send(app, "POST", "/v1/jobs", multipart(document_part(document)))


@pytest.mark.parametrize(("width", "height"), [(1_026, 87_211), (16_385, 5_461)])
def test_the_suites_images_are_the_sizes_they_say(width: int, height: int) -> None:
    document = png_of_pixels(width, height)

    # Small as a file, though large to decode.
    assert len(document) < 64 * 1024
    with (
        warnings.catch_warnings(action="ignore"),
        Image.open(BytesIO(document), formats=["PNG"]) as image,
    ):
        image.load()
        assert image.size == (width, height)


def test_an_image_one_pixel_over_the_limit_is_unreadable() -> None:
    response = submit_document(memory.create_app(), png_of_pixels(1_026, 87_211))

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (422, "unreadable_document")


@pytest.mark.parametrize("name", ["image.png", "image.jpg"])
def test_pillow_is_not_left_to_judge_the_size_of_an_image(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # So low that Pillow's own guard would refuse any image, if it were asked.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1)

    response = submit_document(memory.create_app(), fixture(name))

    assert response.status_code == 202


def test_an_image_at_the_pixel_limit_is_accepted() -> None:
    response = submit_document(memory.create_app(), png_of_pixels(16_385, 5_461))

    check_response(response, "post", "/v1/jobs")
    assert response.status_code == 202


def jpeg_saying(width: int, height: int) -> bytes:
    """A black JPEG whose header says it is this large.

    libjpeg writes no side over 65,500, so a longer one is set in the header
    afterwards. The blocks of 8 pixels that are coded still cover up to 65,504.
    """
    buffer = BytesIO()
    Image.new("L", (min(width, 65_500), min(height, 65_500))).save(buffer, "JPEG")
    jpeg = bytearray(buffer.getvalue())
    frame = jpeg.index(b"\xff\xc0")  # The frame header: length, precision, size.
    jpeg[frame + 5 : frame + 9] = struct.pack(">HH", height, width)
    return bytes(jpeg)


@pytest.mark.parametrize(
    ("width", "height", "status"),
    [(65_500, 8, 202), (65_501, 8, 422), (8, 65_500, 202), (8, 65_501, 422)],
)
def test_a_jpeg_with_a_side_over_65500_pixels_is_unreadable(
    width: int, height: int, status: int
) -> None:
    response = submit_document(memory.create_app(), jpeg_saying(width, height))

    body = check_response(response, "post", "/v1/jobs")
    assert response.status_code == status
    if status == 422:
        assert body["code"] == "unreadable_document"


def test_an_image_over_the_limit_is_refused_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decoded: list[object] = []

    def load(image: object) -> None:
        decoded.append(image)

    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", load)

    response = submit_document(memory.create_app(), png_of_pixels(1_026, 87_211))

    assert response.status_code == 422
    assert decoded == []


@pytest.mark.parametrize("pages", [1, 501])
def test_the_suites_pdfs_have_the_pages_they_say(pages: int) -> None:
    assert len(PdfReader(BytesIO(pdf_of_pages(pages))).pages) == pages


def test_by_default_a_pdf_of_500_pages_is_accepted() -> None:
    response = submit_document(memory.create_app(), pdf_of_pages(500))

    check_response(response, "post", "/v1/jobs")
    assert response.status_code == 202


def test_by_default_a_pdf_of_501_pages_has_too_many() -> None:
    app = memory.create_app()

    response = submit_document(app, pdf_of_pages(501))

    body = check_response(response, "post", "/v1/jobs")
    assert (response.status_code, body["code"]) == (422, "too_many_pages")
    assert body["detail"] == "The document has 501 pages, more than the limit of 500."
    assert app.state.jobs == {}


def test_the_page_limit_is_set_when_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    app = served(monkeypatch, "--page-limit", "2")

    assert submit_document(app, pdf_of_pages(2)).status_code == 202
    assert submit_document(app, pdf_of_pages(3)).json()["code"] == "too_many_pages"


@pytest.mark.parametrize("limit", ["0", "-1", "1.5", "many"])
def test_a_page_limit_is_a_whole_number_from_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: str
) -> None:
    with pytest.raises(SystemExit):
        served(monkeypatch, f"--page-limit={limit}")

    assert "argument --page-limit" in capsys.readouterr().err


def test_an_accepted_document_has_its_job_kept_in_memory() -> None:
    app = memory.create_app()

    accepted = send(app, "POST", "/v1/jobs", SUBMISSION).json()
    send(app, "POST", "/v1/jobs", multipart(document_part(b"text")))

    assert list(app.state.jobs) == [accepted["job_id"]]


def submitted(app: Starlette) -> str:
    job_id: str = send(app, "POST", "/v1/jobs", SUBMISSION).json()["job_id"]
    return job_id


def job_of(app: Starlette, job_id: str) -> dict[str, Any]:
    response = send(app, "GET", f"/v1/jobs/{job_id}")
    body: dict[str, Any] = check_response(response, "get", "/v1/jobs/{job_id}")
    return body


def result_of(app: Starlette, job_id: str) -> tuple[int, Any]:
    response = send(app, "GET", f"/v1/jobs/{job_id}/result")
    body = check_response(response, "get", "/v1/jobs/{job_id}/result")
    return response.status_code, body


@pytest.mark.parametrize(
    ("outcome", "example"),
    [
        ("succeeded", "two-stage-pdf.json"),
        ("partial", "partial-with-failed-elements.json"),
    ],
)
def test_a_finished_job_has_the_example_result_of_its_outcome(
    outcome: Outcome, example: str
) -> None:
    app = memory.create_app(outcome=outcome)
    job_id = submitted(app)
    expected = CONTRACTS / "examples" / "valid" / example

    assert job_of(app, job_id)["status"] == outcome
    assert result_of(app, job_id) == (200, json.loads(expected.read_bytes()))


def test_a_failed_job_says_why_and_has_no_result() -> None:
    app = memory.create_app(outcome="failed")
    job_id = submitted(app)

    job = job_of(app, job_id)
    status, problem_body = result_of(app, job_id)

    assert (job["status"], job["error"]["code"]) == ("failed", "processing_failed")
    assert (status, problem_body["code"]) == (409, "job_failed")


@pytest.mark.parametrize(
    ("delay_before_running", "delay_before_end", "status"),
    [(3600, 0, "queued"), (0, 3600, "running")],
)
def test_a_job_waits_for_each_delay_and_has_no_result_meanwhile(
    delay_before_running: float, delay_before_end: float, status: str
) -> None:
    app = memory.create_app(
        delay_before_running=delay_before_running, delay_before_end=delay_before_end
    )
    job_id = submitted(app)

    job = job_of(app, job_id)
    answer, problem_body = result_of(app, job_id)

    assert job["status"] == status
    assert (answer, problem_body["code"]) == (409, "job_not_finished")


def test_the_timestamps_of_a_job_are_its_delays_apart() -> None:
    app = memory.create_app(delay_before_running=0.02, delay_before_end=0.03)
    job_id = submitted(app)
    time.sleep(0.1)

    job = job_of(app, job_id)

    created, started, finished = (
        datetime.fromisoformat(job[name])
        for name in ("created_at", "started_at", "finished_at")
    )
    assert started - created == timedelta(seconds=0.02)
    assert finished - started == timedelta(seconds=0.03)


def served(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> Starlette:
    """The application that ``python -m`` would serve with these arguments."""
    apps: list[Starlette] = []

    def run(app: Starlette, **_: object) -> None:
        apps.append(app)

    monkeypatch.setattr(uvicorn, "run", run)
    serve.main(list(arguments))
    return apps[0]


def test_by_default_a_job_succeeds_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    app = served(monkeypatch)

    assert job_of(app, submitted(app))["status"] == "succeeded"


def test_the_outcome_and_delays_are_set_when_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = served(monkeypatch, "--outcome", "failed")
    waiting = served(monkeypatch, "--delay-before-running", "3600")
    working = served(monkeypatch, "--delay-before-end", "3600")

    assert job_of(failing, submitted(failing))["status"] == "failed"
    assert job_of(waiting, submitted(waiting))["status"] == "queued"
    assert job_of(working, submitted(working))["status"] == "running"


@pytest.mark.parametrize("delay", ["-1", "nan", "inf", "soon"])
@pytest.mark.parametrize("option", ["--delay-before-running", "--delay-before-end"])
def test_a_delay_is_a_number_of_seconds_from_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
    delay: str,
) -> None:
    with pytest.raises(SystemExit):
        served(monkeypatch, f"{option}={delay}")

    assert option in capsys.readouterr().err
