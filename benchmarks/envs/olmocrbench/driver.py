"""Run olmOCR-bench's official scorer and write what it measured as JSON (C113).

It runs only inside the scorer's environment, the uv project it lies in. It
imports nothing of the repository, and the repository imports nothing of the
scorer.

    driver.py check --dir DIR --output F
    driver.py score --dir DIR --candidate NAME --output F --seed N

``DIR`` holds what ``python -m olmocr.bench.benchmark --dir DIR`` takes: the
tests' JSONL files, ``pdfs/`` and one folder of predictions for each candidate.

At the pinned commit the scorer computes its score, the mean over the JSONL
files of the share of each file's tests that pass, and appends the baseline
tests, inside its command's ``main()``, and only prints the result. ``score``
does what ``main()`` does, with the scorer's own loader, tests, evaluation and
bootstrap, and writes the figures. The part it repeats is adapted from
``olmocr/bench/benchmark.py`` (Apache-2.0; see ``NOTICE``).

Two things are fixed that ``main()`` leaves open, so that the bootstrap's
interval can be reproduced: the order of the tests and NumPy's seed.
"""

import argparse
import importlib
import json
import sys
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

# The packages whose versions change what a test or the interval gives, beside
# the scorer's own.
PINNED = (
    "beautifulsoup4",
    "fuzzysearch",
    "lxml",
    "numpy",
    "olmocr",
    "playwright",
    "pypdf",
    "RapidFuzz",
)

# What Playwright launches for the math tests, as its ``browsers.json`` names it.
BROWSER = "chromium-headless-shell"


def _scorer(module: str) -> Any:
    # Imported when it is needed: importing it writes its equation cache into the
    # home directory, and it is not there where this file's own parts are tested.
    return importlib.import_module(f"olmocr.bench.{module}")


def pdfs(directory: Path) -> list[str]:
    """Every PDF, by its path under ``pdfs/``, as ``main()`` names them."""
    folder = directory / "pdfs"
    found = (path.relative_to(folder) for path in folder.glob("**/*.pdf"))
    # As ``glob.glob``, which ``main()`` calls, skips hidden files and folders.
    return sorted(
        path.as_posix()
        for path in found
        if not any(part.startswith(".") for part in path.parts)
    )


def load(directory: Path) -> tuple[list[Any], dict[str, str], list[str]]:
    """The tests to run, the file each is counted under, and the PDFs, as
    ``main()`` gathers them, in an order that is the same every time."""
    load_tests = _scorer("tests").load_tests
    found = pdfs(directory)
    tests: list[Any] = []
    counted_under: dict[str, str] = {}
    for path in sorted(directory.glob("*.jsonl")):
        # The scorer loads a file's lines in whatever order they finish.
        for test in sorted(load_tests(str(path)), key=lambda test: test.id):
            counted_under[test.id] = path.name
            tests.append(test)
    baselined = {test.pdf for test in tests if test.type == "baseline"}
    for pdf in found:
        if pdf not in baselined:
            baseline = _scorer("tests").BaselineTest(
                id=f"{pdf}_baseline", pdf=pdf, page=1, type="baseline"
            )
            tests.append(baseline)
            counted_under[baseline.id] = "baseline"
    return tests, counted_under, found


def outcomes(
    tests: Sequence[Any], test_results: Mapping[str, Mapping[int, Sequence[Any]]]
) -> dict[str, bool]:
    """Whether each test passed, from what the scorer's evaluation returned.

    A missing one is refused: the evaluation's threads can, rarely, lose one, and
    the scorer's command then counts it as failed.
    """
    found: dict[str, bool] = {}
    for test in tests:
        for other, passed, _ in test_results.get(test.pdf, {}).get(test.page, ()):
            if other.id == test.id:
                found[test.id] = bool(passed)
                break
    if lost := [test.id for test in tests if test.id not in found]:
        raise SystemExit(
            f"the scorer lost the results of {len(lost)} tests, such as {lost[0]}: "
            "score the run again"
        )
    return found


def categories(
    tests: Sequence[Any],
    counted_under: Mapping[str, str],
    passed: Mapping[str, bool],
) -> dict[str, list[float]]:
    """Each file's tests as 1 for passed and 0 for failed, the files in the order
    their tests come in, which is the order the bootstrap draws them in."""
    grouped: dict[str, list[float]] = {}
    for test in tests:
        scores = grouped.setdefault(counted_under[test.id], [])
        scores.append(1.0 if passed[test.id] else 0.0)
    return grouped


def overall(grouped: Mapping[str, Sequence[float]]) -> float:
    """The benchmark's score: the unweighted mean of each file's pass rate, the
    baseline tests counted as one file."""
    rates = [sum(scores) / len(scores) for scores in grouped.values()]
    return sum(rates) / len(rates)


def _browser() -> str:
    """The build of the browser Playwright launches, which its version fixes."""
    playwright: Any = importlib.import_module("playwright")
    listed = Path(playwright.__file__).parent / "driver/package/browsers.json"
    for browser in json.loads(listed.read_text("utf-8"))["browsers"]:
        if browser["name"] == BROWSER:
            return f"{browser['browserVersion']} (revision {browser['revision']})"
    raise SystemExit(f"Playwright lists no {BROWSER}")


def _pins() -> dict[str, str]:
    pins = {"python": ".".join(map(str, sys.version_info[:3]))}
    for name in PINNED:
        pins[name] = metadata.version(name)
    pins[BROWSER] = _browser()
    return pins


def _commit() -> str | None:
    """The commit the installed scorer was built from, if it was installed."""
    written = metadata.distribution("olmocr").read_text("direct_url.json")
    if written is None:
        return None
    return json.loads(written).get("vcs_info", {}).get("commit_id")


def has_math(directory: Path) -> bool:
    return any(
        json.loads(line).get("type") == "math"
        for path in directory.glob("*.jsonl")
        # Only a newline ends a line of JSONL.
        for line in path.read_text("utf-8").split("\n")
        if line.strip()
    )


def check(arguments: argparse.Namespace) -> None:
    """Say before anything is parsed whether this can be scored: write the
    scorer's commit, and fail on a PDF the predictions cannot cover or on math
    tests without the browser that renders them.

    The commit goes to a file: the scorer prints on the standard output as the
    process exits, once it has started its browser."""
    directory: Path = arguments.dir
    reader: Any = importlib.import_module("pypdf").PdfReader
    for pdf in pdfs(directory):
        if (count := len(reader(directory / "pdfs" / pdf).pages)) != 1:
            raise SystemExit(
                f"{pdf} has {count} pages, and a prediction is written for one"
            )
    if has_math(directory):
        render = _scorer("katex.render").render_equation("x", use_cache=False)
        if render.error:
            raise SystemExit(f"the browser cannot render an equation: {render.error}")
    arguments.output.write_text(f"{_commit()}\n", encoding="utf-8")


def score(arguments: argparse.Namespace) -> None:
    directory: Path = arguments.dir.resolve()
    tests, counted_under, found = load(directory)
    result = _scorer("benchmark").evaluate_candidate(
        str(directory / arguments.candidate), tests, found
    )
    _, _, errors, _, breakdown, _, test_results = result
    if errors:
        listed = "\n".join(errors[:20])
        raise SystemExit(f"the scorer reports {len(errors)} errors:\n{listed}")
    passed = outcomes(tests, test_results)
    grouped = categories(tests, counted_under, passed)
    numpy: Any = importlib.import_module("numpy")
    numpy.random.seed(arguments.seed)
    low, high = _scorer("utils").calculate_bootstrap_ci(
        [value for scores in grouped.values() for value in scores],
        n_bootstrap=arguments.bootstrap_samples,
        ci_level=arguments.confidence_level,
        splits=[len(scores) for scores in grouped.values()],
    )
    answer = {
        "commit": _commit(),
        "overall": overall(grouped),
        "interval": {"low": float(low), "high": float(high)},
        "categories": {
            name.removesuffix(".jsonl"): {
                "passed": int(sum(scores)),
                "tests": len(scores),
            }
            for name, scores in grouped.items()
        },
        "types": {
            kind: {"pass_rate": sum(shares) / len(shares), "tests": len(shares)}
            for kind, shares in sorted(breakdown.items())
        },
        "tests": [
            {
                "id": test.id,
                "pdf": test.pdf,
                "page": test.page,
                "category": counted_under[test.id].removesuffix(".jsonl"),
                "type": test.type,
                "passed": passed[test.id],
            }
            for test in tests
        ],
        "configuration": {
            "seed": arguments.seed,
            "bootstrap_samples": arguments.bootstrap_samples,
            "confidence_level": arguments.confidence_level,
            "math_tests": sum(test.type == "math" for test in tests),
        },
        "pins": _pins(),
    }
    arguments.output.write_text(json.dumps(answer, allow_nan=False), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    checked = commands.add_parser("check")
    checked.add_argument("--dir", type=Path, required=True)
    checked.add_argument("--output", type=Path, required=True)
    checked.set_defaults(run=check)
    scored = commands.add_parser("score")
    scored.add_argument("--dir", type=Path, required=True)
    scored.add_argument("--candidate", required=True)
    scored.add_argument("--output", type=Path, required=True)
    scored.add_argument("--seed", type=int, required=True)
    scored.add_argument("--bootstrap-samples", type=int, default=1000)
    scored.add_argument("--confidence-level", type=float, default=0.95)
    scored.set_defaults(run=score)
    arguments = parser.parse_args(argv)
    arguments.run(arguments)


if __name__ == "__main__":
    main()
