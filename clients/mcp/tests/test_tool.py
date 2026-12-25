"""``parse_document`` through an MCP client, against the in-memory
implementation (C141, C142)."""

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp_types import CallToolResult

from mcp_calls import DOCUMENTS, FAST, Called, call, texts
from mcp_perimeter import Rule, perimeter
from mcp_targets import Memory, environment, memory
from slm_ocr_contract.outcomes import example_results
from slm_ocr_mcp.server import build_server
from slm_ocr_mcp.settings import load_settings


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    for name in ("one-page.pdf", "image.png", "image.jpg"):
        (tmp_path / name).write_bytes((DOCUMENTS / name).read_bytes())
    return tmp_path


def example(outcome: str) -> dict[str, Any]:
    results: dict[str, bytes] = {**example_results()}
    return json.loads(results[outcome])


def compact(value: object) -> str:
    """``value`` as the tool writes it."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse(workspace: Path, target: Memory, *calls: dict[str, Any]) -> Called:
    return call(environment(str(workspace), target.url), *calls)


@pytest.mark.parametrize("name", ["one-page.pdf", "image.png", "image.jpg"])
def test_a_document_returns_its_markdown_and_job_id(workspace: Path, name: str) -> None:
    with memory() as target:
        [result] = parse(workspace, target, {"file_path": name}).results

        [job_id] = target.app.state.jobs
    expected = example("succeeded")
    assert not result.is_error
    header, markdown = texts(result)
    assert header == (
        f"Job ID: {job_id}\n"
        "Status: succeeded\n"
        f"Pages: {len(expected['pages'])}\n"
        f"Elements: {len(expected['elements'])}"
    )
    assert markdown == expected["markdown"]


def test_elements_are_added_when_asked_for(workspace: Path) -> None:
    with memory() as target:
        [result] = parse(
            workspace,
            target,
            {"file_path": "one-page.pdf", "include_elements": True},
        ).results

    _, markdown, elements = texts(result)
    assert markdown == example("succeeded")["markdown"]
    assert json.loads(elements) == example("succeeded")["elements"]


def test_a_partial_job_returns_its_markdown_and_its_failed_elements(
    workspace: Path,
) -> None:
    with memory("partial") as target:
        [result] = parse(workspace, target, {"file_path": "one-page.pdf"}).results

    expected = example("partial")
    failed = [e for e in expected["elements"] if e["status"] == "failed"]
    assert failed
    assert not result.is_error
    header, markdown = texts(result)
    assert "Status: partial (some elements failed to be recognised)\n" in header
    assert f"Failed elements: {len(failed)}" in header
    for element in failed:
        assert f"  page {element['page']}: {element['id']}" in header
    assert markdown == expected["markdown"]


def test_a_failed_job_is_an_error_result(workspace: Path) -> None:
    with memory("failed") as target:
        [result] = parse(workspace, target, {"file_path": "one-page.pdf"}).results

        [job_id] = target.app.state.jobs
    assert result.is_error
    [message] = texts(result)
    assert message.startswith(f"Job {job_id} failed: processing_failed: ")


def test_a_job_slower_than_the_first_polls_still_returns_with_progress(
    workspace: Path,
) -> None:
    with memory(delay_before_running=0.3, delay_before_end=0.5) as target:
        called = parse(workspace, target, {"file_path": "one-page.pdf"})

    [result] = called.results
    assert not result.is_error
    times = [at for at, _ in called.progress]
    assert times == sorted(set(times))
    messages = " ".join(message for _, message in called.progress)
    assert "is queued" in messages
    assert "is running" in messages


def test_a_deadline_shorter_than_the_job_gives_its_id_and_a_second_call_continues(
    workspace: Path,
) -> None:
    with memory(delay_before_end=1.5) as target:
        env = environment(str(workspace), target.url, TIMEOUT="1")
        called = call(env, {"file_path": "one-page.pdf"}, {"file_path": "one-page.pdf"})

        [job_id] = target.app.state.jobs
        # One job: the second call did not submit the document again.
        assert target.jobs == 1
    first, second = called.results
    assert first.is_error
    assert texts(first) == [
        f"Job {job_id} had not finished after 1 s: it is running. It runs on: call "
        "parse_document again with the same file to continue it, without submitting "
        "the document again."
    ]
    assert not second.is_error
    assert texts(second)[0].startswith(f"Job ID: {job_id}\n")


def test_a_call_after_a_finished_job_submits_the_document_again(
    workspace: Path,
) -> None:
    with memory() as target:
        called = parse(
            workspace,
            target,
            {"file_path": "one-page.pdf"},
            {"file_path": "one-page.pdf"},
        )

        assert target.jobs == 2
    assert not any(result.is_error for result in called.results)


def test_two_calls_at_once_of_one_file_make_one_job(workspace: Path) -> None:
    results: list[CallToolResult] = []

    async def run(url: str) -> None:
        built = build_server(
            load_settings(environment(str(workspace), url)), pacing=FAST
        )
        async with Client(built) as client:

            async def one() -> None:
                results.append(
                    await client.call_tool(
                        "parse_document", {"file_path": "one-page.pdf"}
                    )
                )

            async with anyio.create_task_group() as group:
                group.start_soon(one)
                group.start_soon(one)

    with memory(delay_before_end=0.3) as target:
        anyio.run(run, target.url)

        assert target.jobs == 1
    assert [result.is_error for result in results] == [False, False]


def test_the_cap_cuts_the_markdown_and_the_elements_with_a_note(
    workspace: Path,
) -> None:
    expected = example("succeeded")
    with memory() as target:
        env = environment(str(workspace), target.url, MAX_CHARS="20")
        [result] = call(
            env, {"file_path": "one-page.pdf", "include_elements": True}
        ).results

    # No room is left for the elements, not even for an empty array of them.
    header, markdown = texts(result)
    assert markdown == expected["markdown"][:20]
    assert (
        f"Markdown cut: the first 20 of its {len(expected['markdown'])} characters "
        "are shown (SLM_OCR_MCP_MAX_CHARS)."
    ) in header
    assert f"Elements cut: 0 of {len(expected['elements'])} are shown" in header


def test_the_cap_leaves_the_elements_the_room_that_the_markdown_leaves(
    workspace: Path,
) -> None:
    expected = example("succeeded")
    first = compact(expected["elements"][0])
    # The array's two brackets count as the element does.
    room = len(expected["markdown"]) + len(first) + 2
    with memory() as target:
        env = environment(str(workspace), target.url, MAX_CHARS=str(room))
        [result] = call(
            env, {"file_path": "one-page.pdf", "include_elements": True}
        ).results

    header, markdown, elements = texts(result)
    assert markdown == expected["markdown"]
    assert "Markdown cut" not in header
    assert json.loads(elements) == expected["elements"][:1]
    assert f"Elements cut: 1 of {len(expected['elements'])} are shown" in header


@pytest.mark.parametrize(("short", "kept"), [(0, 2), (1, 1)])
def test_the_cap_counts_the_arrays_brackets_and_commas(
    workspace: Path, short: int, kept: int
) -> None:
    expected = example("succeeded")
    two = compact(expected["elements"][:2])
    room = len(expected["markdown"]) + len(two) - short
    with memory() as target:
        env = environment(str(workspace), target.url, MAX_CHARS=str(room))
        [result] = call(
            env, {"file_path": "one-page.pdf", "include_elements": True}
        ).results

    header, markdown, elements = texts(result)
    assert len(markdown) + len(elements) <= room
    assert json.loads(elements) == expected["elements"][:kept]
    assert (
        f"Elements cut: {kept} of {len(expected['elements'])} are shown; all of "
        f"them are {len(compact(expected['elements']))} characters"
    ) in header


@pytest.mark.parametrize(("room", "shown"), [(1, []), (2, ["[]"])])
def test_an_empty_array_of_elements_is_shown_only_within_the_cap(
    workspace: Path, room: int, shown: list[str]
) -> None:
    body: dict[str, object] = {"markdown": "", "pages": [], "elements": []}
    with memory() as target, perimeter(target.url) as stand_in:
        stand_in.rules.append(Rule("GET", suffix="/result", status=200, body=body))
        env = environment(str(workspace), stand_in.url, MAX_CHARS=str(room))
        [result] = call(
            env, {"file_path": "one-page.pdf", "include_elements": True}
        ).results

    assert not result.is_error
    assert texts(result)[2:] == shown


def test_the_cap_counts_the_failed_elements(workspace: Path) -> None:
    expected = example("partial")
    failed = sum(e["status"] == "failed" for e in expected["elements"])
    with memory("partial") as target:
        env = environment(str(workspace), target.url, MAX_CHARS="1")
        [result] = call(env, {"file_path": "one-page.pdf"}).results

    header, _ = texts(result)
    assert f"Failed elements: {failed}" in header
    assert f"  and {failed} more not listed" in header


def test_a_refused_file_is_an_error_result(workspace: Path) -> None:
    with memory() as target:
        [result] = parse(workspace, target, {"file_path": "../x.pdf"}).results

        assert target.jobs == 0
    assert result.is_error
    assert texts(result) == ["../x.pdf is outside the workspace"]


def test_the_tool_is_listed_with_its_arguments(workspace: Path) -> None:
    async def run() -> None:
        built = build_server(
            load_settings(environment(str(workspace), "http://127.0.0.1:9"))
        )
        async with Client(built) as client:
            [tool] = (await client.list_tools()).tools
        assert tool.name == "parse_document"
        assert set(tool.input_schema["properties"]) == {
            "file_path",
            "include_elements",
        }
        assert tool.input_schema["required"] == ["file_path"]
        assert "relative to the workspace" in (tool.description or "")

    anyio.run(run)
