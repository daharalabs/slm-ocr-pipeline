"""The scorer's driver where it needs no scorer: what it gathers, how it takes
the mean, and what it refuses (C116)."""

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

_DRIVER = Path(__file__).resolve().parents[1] / "envs" / "olmocrbench" / "driver.py"


def _driver() -> Any:
    spec = importlib.util.spec_from_file_location("olmocrbench_driver", _DRIVER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = _driver()


@dataclass
class _Test:
    """What the driver reads of one of the scorer's tests."""

    id: str
    pdf: str = "a/b.pdf"
    page: int = 1


def test_the_score_is_the_mean_of_the_files_pass_rates_not_of_the_tests() -> None:
    tests = [_Test("one"), _Test("two"), _Test("three"), _Test("alone")]
    counted_under = {
        "one": "many.jsonl",
        "two": "many.jsonl",
        "three": "many.jsonl",
        "alone": "baseline",
    }
    passed = {"one": True, "two": False, "three": False, "alone": True}

    grouped = driver.categories(tests, counted_under, passed)

    assert grouped == {"many.jsonl": [1, 0, 0], "baseline": [1]}
    assert driver.overall(grouped) == pytest.approx((1 / 3 + 1) / 2)


def test_each_tests_result_is_the_one_the_evaluation_kept_for_it() -> None:
    first, second = _Test("first"), _Test("second", page=2)
    results = {"a/b.pdf": {1: [(first, True, "")], 2: [(second, False, "no")]}}

    assert driver.outcomes([first, second], results) == {
        "first": True,
        "second": False,
    }


def test_a_result_the_evaluation_lost_is_refused_not_counted_as_failed() -> None:
    first, second = _Test("first"), _Test("second")
    results = {"a/b.pdf": {1: [(first, True, "")]}}

    with pytest.raises(SystemExit, match="lost the results of 1 tests"):
        driver.outcomes([first, second], results)


def test_hidden_files_are_no_pdfs_of_the_dataset(tmp_path: Path) -> None:
    for name in ("b/two.pdf", "a/one.pdf", "a/._one.pdf", ".cache/three.pdf"):
        path = tmp_path / "pdfs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")

    assert driver.pdfs(tmp_path) == ["a/one.pdf", "b/two.pdf"]


def test_a_math_test_is_found_even_beside_a_line_separator(tmp_path: Path) -> None:
    # JSON may hold U+2028 as it is, which ends no line of a JSONL file.
    (tmp_path / "a.jsonl").write_text(
        '{"type": "present", "text": "one\u2028two"}\n\n{"type": "math"}\n',
        encoding="utf-8",
    )

    assert driver.has_math(tmp_path)


def test_tests_without_math_need_no_browser(tmp_path: Path) -> None:
    (tmp_path / "a.jsonl").write_text('{"type": "present"}\n', encoding="utf-8")

    assert not driver.has_math(tmp_path)
