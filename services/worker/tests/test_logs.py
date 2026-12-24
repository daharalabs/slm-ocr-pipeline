"""Logs: one JSON object a line, as the API writes them (C85, D24)."""

import io
import json
import logging
import re
from collections.abc import Iterator

import pytest

from slm_ocr_worker import logs


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    """What the root logger writes once ``logs.configure`` has set it up, with
    the logger left as it was found."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    written = io.StringIO()
    logs.configure(written)
    yield written
    root.handlers[:] = handlers
    root.setLevel(level)


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().split("\n") if line]


def test_a_line_about_a_job_is_one_json_object_holding_its_id(
    stream: io.StringIO,
) -> None:
    logging.getLogger("slm_ocr_worker.loop").info(
        "job %s", "taken", extra={"job_id": "job-1", "attempt": 2}
    )

    [line] = lines(stream)
    timestamp = line.pop("timestamp")
    assert isinstance(timestamp, str)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", timestamp)
    assert line == {
        "level": "INFO",
        "message": "job taken",
        "job_id": "job-1",
        "attempt": 2,
        "target": "slm_ocr_worker.loop",
    }


def test_the_levels_are_named_as_the_api_names_them(stream: io.StringIO) -> None:
    logger = logging.getLogger("test_logs")
    logger.debug("not written")
    logger.info("i")
    logger.warning("w")
    logger.error("e")
    logger.critical("c")

    assert [line["level"] for line in lines(stream)] == [
        "INFO",
        "WARN",
        "ERROR",
        "ERROR",
    ]


def test_a_line_stays_one_line_whatever_it_holds(stream: io.StringIO) -> None:
    text = "one\ntwo\u2028three\udcff"

    logging.getLogger("test_logs").info(text, extra={"detail": b"\xff\n"})

    [written] = stream.getvalue().splitlines()
    line = json.loads(written)
    assert line["message"] == text
    assert line["detail"] == repr(b"\xff\n")


def test_a_field_with_keys_that_are_not_text_keeps_the_line(
    stream: io.StringIO,
) -> None:
    fields = {b"job_id": b"\xff", ("a", 1): [{b"k": "v"}]}

    logging.getLogger("test_logs").info("m", extra={"fields": fields})

    [line] = lines(stream)
    assert line["fields"] == {
        "b'job_id'": "b'\\xff'",
        "('a', 1)": [{"b'k'": "v"}],
    }


def test_an_event_cannot_replace_the_lines_own_fields(stream: io.StringIO) -> None:
    logging.getLogger("test_logs").info(
        "m", extra={"level": "x", "target": "y", "timestamp": "z"}
    )

    [line] = lines(stream)
    assert (line["level"], line["target"]) == ("INFO", "test_logs")
    assert line["timestamp"] != "z"


def test_an_exception_is_written_in_the_line_that_logs_it(
    stream: io.StringIO,
) -> None:
    try:
        raise RuntimeError("the loop broke")
    except RuntimeError:
        logging.getLogger("test_logs").exception("stopping", extra={"job_id": "j"})

    [line] = lines(stream)
    assert line["error"] == "RuntimeError: the loop broke"
    traceback = line["traceback"]
    assert isinstance(traceback, str)
    assert "test_logs.py" in traceback


@pytest.mark.parametrize("name", ["httpx", "httpcore.connection"])
def test_the_requests_to_the_engine_are_not_logged_one_by_one(
    stream: io.StringIO, name: str
) -> None:
    # At INFO they hold the engine's URL, which may hold a password.
    logging.getLogger(name).info("GET http://user:secret@engine:8000/health")
    logging.getLogger(name).warning("worth saying")

    assert [line["message"] for line in lines(stream)] == ["worth saying"]
