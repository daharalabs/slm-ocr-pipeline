"""The pipeline's Markdown through the math tests of olmOCR-bench's official scorer,
which render what a prediction holds between dollars (C27, C117).

The tests render in the math tests' browser (``just bench-chromium``) and are
skipped where it is not installed.
"""

import json
import os
from pathlib import Path

import pytest

from make_olmocrbench_fixture import COLUMNS
from olmocrbench_support import PERFECT, bench_with
from slm_ocr.pipeline.markdown import to_markdown
from slm_ocr.result import Element, ElementStatus, ElementType
from slm_ocr_bench.olmocrbench_scorer import EnvironmentScorer
from slm_ocr_bench.scorer_environment import ScoringError

REPOSITORY = Path(__file__).resolve().parents[2]


def _markdown(text: str) -> str:
    """What the pipeline writes for a paragraph read as ``text``."""
    paragraph = Element(
        id="p1-1",
        type=ElementType.PARAGRAPH,
        page=1,
        bounding_box=(0, 0, 1, 1),
        reading_order=0,
        status=ElementStatus.SUCCEEDED,
        text=text,
    )
    return to_markdown([paragraph])


def test_math_tests_pass_on_spaced_inline_spans(
    tmp_path: Path, olmocrbench_environment: Path
) -> None:
    # Each test's math is written without the spaces of the span, so it is the
    # two renderings that the scorer compares, not the two strings.
    text = "Here $ a < b $ and $ f(x) = [x] $ hold."
    predictions = PERFECT | {COLUMNS: f"{PERFECT[COLUMNS]}\n{_markdown(text)}"}
    bench = bench_with(tmp_path / "bench", predictions)
    tests = [
        {"pdf": COLUMNS, "page": 1, "id": name, "type": "math", "math": math}
        for name, math in (("less-than", "a<b"), ("bracket", "f(x)=[x]"))
    ]
    lines = "".join(f"{json.dumps(test)}\n" for test in tests)
    (bench / "math.jsonl").write_text(lines, encoding="utf-8")

    try:
        answer = EnvironmentScorer(REPOSITORY, os.environ).score(
            bench, "slm-ocr", tmp_path / "score"
        )
    except ScoringError:
        log = (tmp_path / "score" / "scorer.log").read_text("utf-8")
        if "Executable doesn't exist" not in log:
            raise
        pytest.skip("the math tests' browser is not installed: just bench-chromium")

    judged = {test.id: test.passed for test in answer.tests if test.type == "math"}
    assert judged == {"less-than": True, "bracket": True}
