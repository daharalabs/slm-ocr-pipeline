"""What CI's ``contract-api`` job relies on the parse process to do (task 8.6):
the token limit it gives the ``partial`` pair's worker cuts off some of the
elements of the suite's watched document, and not the others.

The simulator echoes each image it is sent, so an answer is as long as the crop,
and a limit between the smallest and the largest crop's cuts some. The value is
read from the workflow, so that the job and this test cannot differ.
"""

import json
import sys
from pathlib import Path

import pytest
import yaml

from simulator_support import Simulator
from slm_ocr.result import ElementStatus, Result
from slm_ocr_worker.parsing import Parsed
from test_parse_job_processes import ROOT, TWO_PAGES, environment, parsed

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the worker runs its parse processes on POSIX"
)

WORKFLOW = Path(ROOT) / ".github/workflows/ci.yml"


def partial_token_limit() -> str:
    """The token limit the job gives the ``partial`` outcome's workers."""
    workflow = yaml.safe_load(WORKFLOW.read_text("utf-8"))
    return workflow["jobs"]["contract-api"]["env"]["PARTIAL_MAX_TOKENS"]


@pytest.mark.usefixtures("layout_weights")
def test_the_jobs_token_limit_makes_the_watched_document_partial(
    simulator: Simulator,
) -> None:
    attempt = parsed(
        environment(simulator.url, SLM_OCR_MAX_TOKENS=partial_token_limit()),
        TWO_PAGES.read_bytes(),
    )

    assert isinstance(attempt, Parsed)
    assert attempt.outcome == "partial"
    result = Result.model_validate(json.loads(attempt.result))
    statuses = {element.status for element in result.elements}
    assert statuses == {ElementStatus.FAILED, ElementStatus.SUCCEEDED}
