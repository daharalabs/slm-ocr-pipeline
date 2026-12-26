"""The options of the contract suite, and the client it reaches the target with."""

import math
import os
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import cast

import httpx
import pytest

from slm_ocr.pipeline.settings import SettingsError
from slm_ocr_contract.suite import headers
from slm_ocr_contract.suite.checks import CONTRACTS

# The outcomes a job can end with.
OUTCOMES = ["succeeded", "partial", "failed"]

# The document whose job is watched unless another is given.
WATCHED_DOCUMENT = CONTRACTS / "examples" / "documents" / "two-page-text.pdf"


def _seconds(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(text)
    return value


def _pages(text: str) -> int:
    pages = int(text)
    if pages < 1:
        raise ValueError(text)
    return pages


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("contract", "the contract suite")
    group.addoption("--base-url", help="Where the target under test is served.")
    group.addoption(
        "--header",
        action="append",
        default=[],
        metavar="NAME:VALUE",
        help="A header to send with every request, such as one the target's "
        "perimeter asks for. Repeatable.",
    )
    group.addoption(
        "--expect-outcome",
        choices=OUTCOMES,
        default="succeeded",
        help="How the target under test ends the job of the document that the "
        "suite watches (default: %(default)s).",
    )
    group.addoption(
        "--document",
        type=Path,
        default=WATCHED_DOCUMENT,
        metavar="PATH",
        help="The document whose job the suite watches (default: the fixture "
        f"{WATCHED_DOCUMENT.name}).",
    )
    group.addoption(
        "--poll-interval",
        type=_seconds,
        default=1.0,
        metavar="SECONDS",
        help="How long to wait between two reads of a job (default: %(default)s).",
    )
    group.addoption(
        "--poll-timeout",
        type=_seconds,
        default=300.0,
        metavar="SECONDS",
        help="How long a job may take to finish (default: %(default)s).",
    )
    group.addoption(
        "--page-limit",
        type=_pages,
        metavar="N",
        help="The most pages the target under test accepts in a PDF. Without it, "
        "the tests of the page limit are skipped.",
    )
    group.addoption(
        "--require-unfinished",
        action="store_true",
        help="Fail, rather than skip, if the watched job is finished before it "
        "can be asked for its result.",
    )


def _headers(config: pytest.Config) -> list[str]:
    return cast("list[str]", config.getoption("--header"))


_GIVEN = pytest.StashKey[list[tuple[str, str]]]()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "outcome(*outcomes): run only with such an --expect-outcome"
    )
    if not config.getoption("--base-url"):
        raise pytest.UsageError("the contract suite needs --base-url")
    document = cast("Path", config.getoption("--document"))
    if not document.is_file():
        raise pytest.UsageError(f"--document is not a file: {document}")
    for header in _headers(config):
        name, colon, _ = header.partition(":")
        if not colon or not name.strip():
            # The value may be a secret, so it is not repeated here.
            raise pytest.UsageError("--header takes NAME:VALUE")
    try:
        config.stash[_GIVEN] = headers.given(_headers(config), os.environ)
    except SettingsError as error:
        raise pytest.UsageError(str(error)) from None
    if config.stash[_GIVEN]:
        # A long traceback prints the arguments of every frame, and httpx's and
        # h11's frames hold the request with its headers.
        config.option.tbstyle = "short"
        config.option.showlocals = False


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Take the headers' values out of what a failed test prints: a message may
    quote what the target answered, which may quote what it was sent."""
    report = yield
    given = item.config.stash[_GIVEN]
    if given:
        if report.failed:
            report.longrepr = headers.hidden(str(report.longrepr), given)
        report.sections = [
            (name, headers.hidden(content, given)) for name, content in report.sections
        ]
    return report


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Deselect the tests of the outcomes that are not expected."""
    expected = config.getoption("--expect-outcome")
    other: list[pytest.Item] = []
    for item in items:
        marker = item.get_closest_marker("outcome")
        if marker is not None and expected not in marker.args:
            other.append(item)
    if other:
        items[:] = [item for item in items if item not in other]
        config.hook.pytest_deselected(items=other)


@pytest.fixture(scope="session")
def client(pytestconfig: pytest.Config) -> Iterator[httpx.Client]:
    """A client of the target under test."""
    with httpx.Client(
        base_url=cast("str", pytestconfig.getoption("--base-url")),
        headers=pytestconfig.stash[_GIVEN],
        # A document at the size limit over a slow link takes a while.
        timeout=120,
    ) as client:
        yield client


@pytest.fixture
def page_limit(pytestconfig: pytest.Config) -> int:
    """The target's page limit, which the contract leaves to each target."""
    limit = cast("int | None", pytestconfig.getoption("--page-limit"))
    if limit is None:
        pytest.skip("--page-limit was not given, so the target's limit is not known")
    return limit
