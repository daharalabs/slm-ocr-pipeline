"""Driving the pipeline over a page set, resumably (C118).

The pipeline is the real one, in a single stage, so that no layout model is
needed. Its engine is a transport that answers as each test says, by the colour
of the page it is sent.
"""

import asyncio
import base64
import json
import subprocess
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image

from slm_ocr.pipeline.config import PipelineConfig
from slm_ocr.pipeline.documents import DocumentConfig
from slm_ocr.pipeline.parsing import ParseOutcome, Pipeline
from slm_ocr_bench.pages import (
    ConfigurationError,
    Limits,
    Page,
    Progress,
    RunDirectory,
    UncommittedChangesError,
    clean_commit,
    client,
    drive,
    records_of,
    runs_directory,
    sha256,
)
from slm_ocr_modal import published as published_module

HASH = "1" * 64

# Each page is one colour, by which the engine knows which page it was sent.
COLOURS = ("red", "lime", "blue", "black", "white", "yellow", "aqua", "fuchsia")

# The green and blue of a numbered page, whose red is its number.
NUMBERED = (100, 200)


class Engine:
    """Answers each page as ``answers`` says by its colour: text, ``"cut off"``,
    ``"refused"`` or ``"error"``; any other page is read."""

    def __init__(self, **answers: str) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.ready = True
        self.health_checks = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            self.health_checks += 1
            return httpx.Response(200 if self.ready else 503)
        colour = _colour(json.loads(request.content))
        self.asked.append(colour)
        answer = self.answers.get(colour, f"The {colour} page.")
        if answer in ("refused", "error"):
            return httpx.Response(400 if answer == "refused" else 500)
        finish = "length" if answer == "cut off" else "stop"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": answer}, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )


def _colour(body: dict[str, object]) -> str:
    content = json.loads(json.dumps(body["messages"]))[0]["content"]
    data = base64.b64decode(content[0]["image_url"]["url"].partition(",")[2])
    with Image.open(BytesIO(data)) as image:
        pixel = image.convert("RGB").getpixel((0, 0))
    assert isinstance(pixel, tuple)
    if pixel[1:] == NUMBERED:
        return str(pixel[0])
    for name in COLOURS:
        if Image.new("RGB", (1, 1), name).getpixel((0, 0)) == pixel:
            return name
    raise AssertionError(f"a page of no known colour: {pixel}")


def png(colour: str | tuple[int, int, int]) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 64), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def page_set(directory: Path, *colours: str) -> list[Page]:
    pages: list[Page] = []
    for colour in colours:
        path = directory / f"{colour}.png"
        path.write_bytes(png(colour))
        pages.append(Page(f"{colour}.png", path, f"{colour}.md"))
    return pages


def numbered_pages(directory: Path, count: int) -> list[Page]:
    """Pages ``1`` to ``count``, which the engine knows by those names."""
    pages: list[Page] = []
    for number in range(1, count + 1):
        path = directory / f"{number}.png"
        path.write_bytes(png((number, *NUMBERED)))
        pages.append(Page(f"{number}.png", path, f"{number}.md"))
    return pages


def config(**documents: int) -> PipelineConfig:
    return PipelineConfig.model_validate(
        {
            "engine": {"base_url": "http://engine:8000", "model": "a/recogniser"},
            "recognition": {"profile": "glm-ocr"},
            "shape": "single-stage",
            "documents": DocumentConfig.model_validate(documents),
        }
    )


def run(
    engine: Engine,
    pages: list[Page],
    directory: Path,
    *,
    configuration_sha256: str = HASH,
    limits: Limits | None = None,
    documents: dict[str, int] | None = None,
) -> Progress:
    async def driven() -> Progress:
        transport = httpx.MockTransport(engine)
        async with Pipeline(config(**documents or {}), transport=transport) as built:
            return await drive(
                built,
                pages,
                RunDirectory(directory),
                configuration_sha256=configuration_sha256,
                limits=limits
                or Limits(documents_at_once=1, ready_timeout=1, gone_timeout=0.2),
                log=lambda line: None,
            )

    return asyncio.run(driven())


@pytest.fixture
def documents(tmp_path: Path) -> Path:
    directory = tmp_path / "documents"
    directory.mkdir()
    return directory


def test_each_page_leaves_its_prediction_and_a_terminal_record(
    documents: Path, tmp_path: Path
) -> None:
    engine = Engine(red="A *red* <page>.")

    progress = run(engine, page_set(documents, "red", "lime"), tmp_path / "run")

    assert (progress.parsed, progress.remaining, progress.stopped) == (2, 0, None)
    held = RunDirectory(tmp_path / "run")
    # As `slm-ocr parse` writes the Markdown, escaping and all.
    assert (held.predictions / "red.md").read_text("utf-8") == "A *red* \\<page>.\n"
    assert (held.predictions / "lime.md").read_text("utf-8") == "The lime page.\n"
    records = {record.name: record for record in held.records()}
    assert [records[name].outcome for name in ("red.png", "lime.png")] == [
        "succeeded",
        "succeeded",
    ]
    red = records["red.png"]
    assert (red.terminal, red.exit_code, red.configuration_sha256) == (True, 0, HASH)
    assert red.seconds is not None
    assert red.seconds > 0
    assert red.report is not None
    assert red.report["recognition_requests"] == 1
    assert "configuration" not in red.report


def test_a_second_run_parses_nothing_again_and_asks_the_engine_nothing(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, "red", "lime")
    run(Engine(), pages, tmp_path / "run")
    again = Engine()
    again.ready = False

    progress = run(again, pages, tmp_path / "run")

    assert (progress.parsed, progress.kept, progress.remaining) == (0, 2, 0)
    assert (again.asked, again.health_checks) == ([], 0)


def test_a_record_of_another_configuration_or_input_does_not_count(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, "red", "lime")
    run(Engine(), pages, tmp_path / "run")
    changed = Engine()
    run(changed, pages, tmp_path / "run", configuration_sha256="2" * 64)
    assert sorted(changed.asked) == ["lime", "red"]

    pages[0].path.write_bytes(png("blue"))
    replaced = Engine()
    run(replaced, pages, tmp_path / "run", configuration_sha256="2" * 64)

    assert replaced.asked == ["blue"]


def test_a_refused_document_is_terminal_and_predicts_nothing(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, "red")
    (documents / "text.png").write_bytes(b"not an image")
    pages.append(Page("text.png", documents / "text.png", "text.md"))

    progress = run(
        Engine(), pages, tmp_path / "run", documents={"max_document_bytes": 12}
    )

    assert progress.remaining == 0
    records = {r.name: r for r in RunDirectory(tmp_path / "run").records()}
    assert (records["red.png"].outcome, records["red.png"].kind) == (
        "refused",
        "document_too_large",
    )
    assert records["text.png"].kind == "unsupported_document_type"
    assert (tmp_path / "run" / "predictions" / "red.md").read_bytes() == b""


def test_a_page_only_cut_off_by_the_token_limit_is_terminal(
    documents: Path, tmp_path: Path
) -> None:
    engine = Engine(red="cut off")
    pages = page_set(documents, "red")

    run(engine, pages, tmp_path / "run")
    run(engine, pages, tmp_path / "run")

    assert engine.asked == ["red"]
    (record,) = RunDirectory(tmp_path / "run").records()
    assert (record.outcome, record.terminal, record.kind) == (
        "cut_off",
        True,
        "cut_off",
    )
    assert record.exit_code == 1  # Its only region failed.


def test_a_retried_page_is_given_up_after_three_runs(
    documents: Path, tmp_path: Path
) -> None:
    engine = Engine(red="error")
    pages = page_set(documents, "red", "lime")

    first = run(engine, pages, tmp_path / "run")
    (record,) = [
        r for r in RunDirectory(tmp_path / "run").records() if r.name == "red.png"
    ]
    assert first.remaining == 1
    assert (record.terminal, record.retried) == (False, ("engine",))
    assert not (tmp_path / "run" / "predictions" / "red.md").exists()

    second = run(engine, pages, tmp_path / "run")
    third = run(engine, pages, tmp_path / "run")
    run(engine, pages, tmp_path / "run")

    assert (second.remaining, third.remaining) == (1, 0)
    assert engine.asked.count("red") == 3
    (record,) = [
        r for r in RunDirectory(tmp_path / "run").records() if r.name == "red.png"
    ]
    assert (record.outcome, record.terminal) == ("failed", True)
    assert record.kind == "retries_exhausted"
    assert record.retried == ("engine", "engine", "engine")
    assert record.message is not None
    assert "500" in record.message
    assert (tmp_path / "run" / "predictions" / "red.md").read_bytes() == b""


class _SecondRefused(Engine):
    """Reads a red image and refuses a blue one."""

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return await super().__call__(request)
        content = json.loads(request.content)["messages"][0]["content"]
        data = base64.b64decode(content[0]["image_url"]["url"].partition(",")[2])
        with Image.open(BytesIO(data)) as image:
            pixel = image.convert("RGB").getpixel((0, 0))
        assert isinstance(pixel, tuple)
        if pixel[2] > pixel[0]:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Read."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )


def _red_then_blue() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 64), "red").save(
        buffer,
        format="PDF",
        save_all=True,
        append_images=[Image.new("RGB", (64, 64), "blue")],
    )
    return buffer.getvalue()


def test_a_partial_page_given_up_keeps_the_markdown_it_has(
    documents: Path, tmp_path: Path
) -> None:
    # A document of two pages, of which the engine always refuses the second.
    path = documents / "two.pdf"
    path.write_bytes(_red_then_blue())
    pages = [Page("two.pdf", path, "two.md")]

    for _ in range(3):
        run(_SecondRefused(), pages, tmp_path / "run")

    (record,) = RunDirectory(tmp_path / "run").records()
    assert (record.terminal, record.kind) == (True, "retries_exhausted")
    assert (record.outcome, record.exit_code) == ("failed", 3)
    prediction = (tmp_path / "run" / "predictions" / "two.md").read_text("utf-8")
    # What `slm-ocr parse` writes: the page it read, and a comment in place of
    # the one it did not (C117).
    assert prediction.startswith("Read.\n\n<!-- ")
    assert record.prediction_sha256 == sha256(prediction.encode())


def test_a_page_read_after_it_was_retried_keeps_that_it_was(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, "red", "lime")
    run(Engine(red="error"), pages, tmp_path / "run")

    progress = run(Engine(), pages, tmp_path / "run")

    assert progress.remaining == 0
    (record,) = [
        r for r in RunDirectory(tmp_path / "run").records() if r.name == "red.png"
    ]
    assert (record.outcome, record.retried) == ("succeeded", ("engine",))


class _Gone(Engine):
    """An engine that stops answering after it has read ``reads`` pages."""

    def __init__(self, reads: int, **answers: str) -> None:
        super().__init__(**answers)
        self._reads = reads

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/health" and len(self.asked) >= self._reads:
            self.ready = False
            self.asked.append("?")
            return httpx.Response(500)
        return await super().__call__(request)


def test_an_engine_that_stops_answering_leaves_no_record_of_what_it_broke(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, *COLOURS[:5])
    engine = _Gone(reads=2)

    progress = run(engine, pages, tmp_path / "run")

    assert progress.remaining == 3
    assert progress.stopped == "the engine stopped answering ready"
    assert len(engine.asked) == 3  # Nothing more is sent to it.
    records = RunDirectory(tmp_path / "run").records()
    assert sorted(r.name for r in records) == ["lime.png", "red.png"]

    resumed = Engine()
    progress = run(resumed, pages, tmp_path / "run")

    assert sorted(resumed.asked) == sorted(COLOURS[2:5])
    assert progress.remaining == 0
    records = RunDirectory(tmp_path / "run").records()
    assert {r.outcome for r in records} == {"succeeded"}
    assert all(r.retried == () for r in records)


def test_five_retried_pages_in_a_row_stop_the_run(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, *COLOURS)
    engine = Engine(**dict.fromkeys(COLOURS[1:], "error"))

    progress = run(engine, pages, tmp_path / "run")

    assert progress.stopped == "5 pages in a row ended in a retried failure"
    assert progress.remaining == 7
    assert len(engine.asked) == 6
    assert [r.name for r in RunDirectory(tmp_path / "run").records()] == ["red.png"]


def test_retried_pages_apart_do_not_stop_the_run(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, *COLOURS)
    engine = Engine(
        red="error", lime="error", blue="error", black="error", yellow="error"
    )

    progress = run(engine, pages, tmp_path / "run")

    assert progress.stopped is None
    assert progress.remaining == 5


def test_pages_retried_before_do_not_stop_a_run_so_they_cannot_loop(
    documents: Path, tmp_path: Path
) -> None:
    # Six pages the engine always refuses, apart, then the only ones pending.
    pages = page_set(documents, *COLOURS)
    refused = ("red", "lime", "blue", "white", "yellow", "aqua")
    engine = Engine(**dict.fromkeys(refused, "error"))
    apart = [pages[i] for i in (0, 1, 3, 2, 4, 5, 7, 6)]

    first = run(engine, apart, tmp_path / "run")
    second = run(engine, apart, tmp_path / "run")
    third = run(engine, apart, tmp_path / "run")

    assert (first.stopped, second.stopped, third.stopped) == (None, None, None)
    assert (first.remaining, second.remaining, third.remaining) == (6, 6, 0)
    records = RunDirectory(tmp_path / "run").records()
    assert (
        sorted(r.kind or "-" for r in records) == ["-"] * 2 + ["retries_exhausted"] * 6
    )


def _refusing(*numbers: int) -> dict[str, str]:
    return {str(number): "refused" for number in numbers}


@pytest.mark.parametrize("at_once", [1, 8])
def test_pages_held_when_a_run_stopped_do_not_stop_the_runs_after_it(
    documents: Path, tmp_path: Path, at_once: int
) -> None:
    # Five pages the engine always refuses, far apart, and an engine that dies.
    # Every other page leaves the queue, so on resuming those five are together.
    pages = numbered_pages(documents, 100)
    refused = _refusing(3, 13, 23, 33, 43)
    limits = Limits(documents_at_once=at_once, ready_timeout=1, gone_timeout=0.2)

    first = run(_Gone(60, **refused), pages, tmp_path / "run", limits=limits)
    later = [
        run(Engine(**refused), pages, tmp_path / "run", limits=limits) for _ in range(3)
    ]

    assert first.stopped == "the engine stopped answering ready"
    assert [progress.stopped for progress in later] == [None, None, None]
    assert [progress.remaining for progress in later] == [5, 5, 0]
    records = RunDirectory(tmp_path / "run").records()
    assert sorted(r.name for r in records if r.kind == "retries_exhausted") == sorted(
        f"{number}.png" for number in (3, 13, 23, 33, 43)
    )


def test_five_refused_pages_side_by_side_stop_one_run_only(
    documents: Path, tmp_path: Path
) -> None:
    pages = numbered_pages(documents, 20)
    refused = _refusing(11, 12, 13, 14, 15)

    first = run(Engine(**refused), pages, tmp_path / "run")
    later = [run(Engine(**refused), pages, tmp_path / "run") for _ in range(3)]

    assert (first.stopped, first.parsed) == (
        "5 pages in a row ended in a retried failure",
        10,
    )
    assert [progress.stopped for progress in later] == [None, None, None]
    assert [progress.remaining for progress in later] == [5, 5, 0]


def test_what_was_held_under_another_configuration_counts_again(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, *COLOURS[:5])
    refusing = dict.fromkeys(COLOURS[:5], "refused")
    run(Engine(**refusing), pages, tmp_path / "run")

    progress = run(
        Engine(**refusing), pages, tmp_path / "run", configuration_sha256="2" * 64
    )

    assert progress.stopped == "5 pages in a row ended in a retried failure"


def test_stopping_cancels_the_pages_in_flight(documents: Path, tmp_path: Path) -> None:
    class Slow(Engine):
        async def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path != "/health":
                if _colour(json.loads(request.content)) == "red":
                    self.ready = False
                    return httpx.Response(500)
                await asyncio.sleep(30)
            return await super().__call__(request)

    pages = page_set(documents, *COLOURS[:4])

    progress = run(
        Slow(),
        pages,
        tmp_path / "run",
        limits=Limits(documents_at_once=4, ready_timeout=1, gone_timeout=0.2),
    )

    assert progress.remaining == 4
    assert RunDirectory(tmp_path / "run").records() == []


def test_no_run_starts_until_the_engine_answers_ready(
    documents: Path, tmp_path: Path
) -> None:
    engine = Engine()
    engine.ready = False

    progress = run(
        engine,
        page_set(documents, "red"),
        tmp_path / "run",
        limits=Limits(ready_timeout=0.2),
    )

    assert progress.stopped is not None
    assert progress.stopped.startswith("the engine was not ready")
    assert (progress.parsed, progress.remaining, engine.asked) == (0, 1, [])


def test_a_fault_of_the_pipeline_is_retried_and_does_not_end_the_run(
    documents: Path, tmp_path: Path
) -> None:
    class Faulty:
        def __init__(self, pipeline: Pipeline) -> None:
            self._pipeline = pipeline

        async def wait_until_ready(self, *, timeout: float) -> None:
            await self._pipeline.wait_until_ready(timeout=timeout)

        async def parse(self, data: bytes) -> ParseOutcome:
            if data == png("red"):
                raise ZeroDivisionError("a fault")
            return await self._pipeline.parse(data)

    logged: list[str] = []
    pages = page_set(documents, "red", "lime")

    async def driven() -> Progress:
        transport = httpx.MockTransport(Engine())
        async with Pipeline(config(), transport=transport) as built:
            return await drive(
                Faulty(built),
                pages,
                RunDirectory(tmp_path / "run"),
                configuration_sha256=HASH,
                limits=Limits(documents_at_once=1),
                log=logged.append,
            )

    progress = asyncio.run(driven())

    assert (progress.parsed, progress.remaining) == (2, 1)
    records = {r.name: r for r in RunDirectory(tmp_path / "run").records()}
    assert records["red.png"].retried == ("fault",)
    assert records["red.png"].message == "ZeroDivisionError"
    assert any("ZeroDivisionError: a fault" in line for line in logged)


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repository), *arguments],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Callable[[], Path]:
    def made() -> Path:
        directory = tmp_path / "repository"
        directory.mkdir()
        _git(directory, "init", "--initial-branch=main")
        (directory / "code.py").write_text("1\n")
        _git(directory, "add", "code.py")
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.test")
        _git(directory, *identity, "commit", "-m", "one")
        return directory

    return made


def test_a_run_is_made_from_a_committed_tree(
    repository: Callable[[], Path],
) -> None:
    directory = repository()

    commit = clean_commit(directory)

    assert len(commit) == 40
    (directory / "code.py").write_text("2\n")
    with pytest.raises(UncommittedChangesError, match=r"code\.py"):
        clean_commit(directory)


def test_an_untracked_file_is_an_uncommitted_change(
    repository: Callable[[], Path],
) -> None:
    directory = repository()
    (directory / "new.py").write_text("\n")

    with pytest.raises(UncommittedChangesError, match=r"new\.py"):
        clean_commit(directory)


def test_a_result_file_not_yet_committed_is_no_change_to_what_runs(
    repository: Callable[[], Path],
) -> None:
    directory = repository()
    result = directory / "results" / "omnidocbench" / "slm-ocr" / "a run.json"
    result.parent.mkdir(parents=True)
    result.write_text("{}")

    commit = clean_commit(directory)

    assert len(commit) == 40
    (directory / "results" / "notes.md").write_text("\n")
    with pytest.raises(UncommittedChangesError, match=r"notes\.md"):
        clean_commit(directory)


def test_a_directory_outside_git_has_no_commit(tmp_path: Path) -> None:
    with pytest.raises(UncommittedChangesError, match="git"):
        clean_commit(tmp_path)


def test_a_run_directory_without_a_pages_record_is_refused(
    documents: Path, tmp_path: Path
) -> None:
    pages = page_set(documents, *COLOURS)
    run(Engine(), pages[:1], tmp_path / "run")

    with pytest.raises(ConfigurationError, match=r"no record of lime\.png, .* more$"):
        records_of(RunDirectory(tmp_path / "run"), pages + pages, HASH)


def test_an_empty_run_directory_is_of_no_configuration(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match=r"\(none\)"):
        records_of(RunDirectory(tmp_path), [], HASH)


def test_run_directories_are_kept_in_the_cache_in_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    assert runs_directory() == tmp_path / ".cache" / "slm-ocr" / "runs"


def _not_found(name: str) -> None:
    return None


def test_without_git_no_commit_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(published_module, "which", _not_found)

    with pytest.raises(UncommittedChangesError, match="git is not on PATH"):
        clean_commit(tmp_path)


@pytest.mark.parametrize(
    ("cpuinfo", "processor"),
    [
        ("processor : 0\nmodel name\t: A Processor \n", "A Processor"),
        ("processor : 0\n", None),
        (None, None),
    ],
    ids=["named", "unnamed", "no file"],
)
def test_a_linux_clients_processor_is_read_from_cpuinfo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cpuinfo: str | None,
    processor: str | None,
) -> None:
    path = tmp_path / "cpuinfo"
    if cpuinfo is not None:
        path.write_text(cpuinfo)
    monkeypatch.setattr(published_module, "_CPUINFO", path)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.release", lambda: "6.0")

    described = client()

    assert described.operating_system == "Linux 6.0"
    assert described.processor == processor


@pytest.mark.parametrize(
    ("sysctl", "processor"),
    [("echo Apple M0", "Apple M0"), (None, None)],
    ids=["named", "no sysctl"],
)
def test_a_macs_processor_is_what_sysctl_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sysctl: str | None,
    processor: str | None,
) -> None:
    found = None
    if sysctl is not None:
        found = tmp_path / "sysctl"
        found.write_text(f"#!/bin/sh\n{sysctl}\n")
        found.chmod(0o755)

    def which(name: str) -> str | None:
        return str(found) if found else None

    monkeypatch.setattr(published_module, "which", which)
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.mac_ver", lambda: ("27.0", ("", "", ""), ""))

    described = client()

    assert described.operating_system == "macOS 27.0"
    assert described.processor == processor
