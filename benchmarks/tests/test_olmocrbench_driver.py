"""The scorer's driver where it needs no scorer: what it gathers, how it takes
the mean, and what it refuses (C116)."""

import importlib.util
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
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
    type: str = "present"
    passes: bool = True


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


@dataclass
class _StandInScorer:
    """Stands for the parts of the scorer that ``driver.py score`` calls."""

    files: dict[str, list[_Test]]
    """The tests of each JSONL file, in the order its lines are."""
    backwards: bool = False
    """Whether the loader returns a file's tests the other way round, as the
    scorer's can: its threads finish in any order."""
    splits: list[list[int] | None] = field(default_factory=list[list[int] | None])
    """What each bootstrap was asked to resample within."""

    def load_tests(self, path: str) -> list[_Test]:
        tests = self.files[Path(path).name]
        return tests[::-1] if self.backwards else list(tests)

    def evaluate_candidate(
        self, folder: str, tests: Sequence[_Test], pdfs: Sequence[str]
    ) -> tuple[Any, ...]:
        results: dict[str, dict[int, list[tuple[_Test, bool, str]]]] = {}
        for test in tests:
            pages = results.setdefault(test.pdf, {})
            pages.setdefault(test.page, []).append((test, test.passes, ""))
        return None, None, [], None, {}, None, results

    def calculate_bootstrap_ci(
        self,
        scores: Sequence[float],
        *,
        n_bootstrap: int,
        ci_level: float,
        splits: list[int] | None = None,
    ) -> tuple[float, float]:
        self.splits.append(splits)
        # Like the scorer's, the figures depend on the seed and on the order of
        # the scores.
        drawn = float(np.random.random(len(scores)) @ np.asarray(scores))
        return drawn, drawn

    def score(self, monkeypatch: pytest.MonkeyPatch, directory: Path) -> Any:
        """What ``driver.py score`` writes of the files."""
        for name in self.files:
            (directory / name).write_text("")
        stand_in = SimpleNamespace(
            load_tests=self.load_tests,
            evaluate_candidate=self.evaluate_candidate,
            calculate_bootstrap_ci=self.calculate_bootstrap_ci,
        )

        def module(name: str) -> SimpleNamespace:
            return stand_in

        monkeypatch.setattr(driver, "_scorer", module)
        # The versions of what is installed only in the scorer's environment.
        monkeypatch.setattr(driver, "_pins", dict[str, str])
        monkeypatch.setattr(driver, "_commit", lambda: None)
        output = directory / "answer.json"
        driver.main(
            [
                "score",
                *("--dir", str(directory), "--candidate", "ours"),
                *("--output", str(output), "--seed", "0"),
            ]
        )
        return json.loads(output.read_bytes())


def test_the_interval_is_the_same_whatever_order_the_tests_are_loaded_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def files() -> dict[str, list[_Test]]:
        return {
            "a.jsonl": [_Test("a1"), _Test("a2"), _Test("a3", passes=False)],
            "b.jsonl": [_Test("b1", passes=False), _Test("b2"), _Test("b3")],
        }

    forwards = _StandInScorer(files()).score(monkeypatch, tmp_path)
    backwards = _StandInScorer(files(), backwards=True).score(monkeypatch, tmp_path)

    assert backwards["interval"] == forwards["interval"]


def test_the_bootstrap_resamples_within_each_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Pooled, the interval of these would lie near 1 %, and the overall is 50 %.
    scorer = _StandInScorer(
        {
            "few.jsonl": [_Test(f"few{n:03}") for n in range(10)],
            "many.jsonl": [_Test(f"many{n:03}", passes=False) for n in range(990)],
        }
    )

    answer = scorer.score(monkeypatch, tmp_path)

    assert answer["overall"] == 0.5
    assert scorer.splits == [[10, 990]]
