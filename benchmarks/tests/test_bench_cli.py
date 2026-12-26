"""Tests of the ``slm-ocr-bench`` command."""

import shlex
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench import (
    baseline_glmocr,
    cli,
    cost,
    olmocrbench,
    omnidocbench,
    runs,
    throughput,
)


def test_help_lists_every_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--help"])

    assert stopped.value.code == 0
    listed = capsys.readouterr().out
    for name in (
        "fetch",
        "omnidocbench",
        "olmocrbench",
        "baseline-glmocr",
        "throughput",
        "cost",
        "charts",
    ):
        assert name in listed


def test_the_throughput_command_hands_its_options_to_the_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[throughput.Arguments] = []

    def run(arguments: throughput.Arguments, **more: Any) -> int:
        given.append(arguments)
        more["say"]("running")
        return 3

    monkeypatch.setattr(throughput, "run", run)
    argv = [
        "throughput",
        "--engine",
        "engine.json",
        "--max-num-seqs",
        "128",
        "--concurrency",
        "64",
        "--run-id",
        "one",
    ]

    assert cli.main(argv) == 3

    (arguments,) = given
    assert (arguments.engine, arguments.run_id) == (Path("engine.json"), "one")
    assert (arguments.system, arguments.max_num_seqs, arguments.concurrency) == (
        "slm-ocr",
        128,
        64,
    )
    assert arguments.command == (
        "slm-ocr-bench throughput --engine engine.json --max-num-seqs 128 "
        "--concurrency 64 --run-id one"
    )


def test_throughput_asks_for_the_engine_s_most_requests_at_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["throughput", "--engine", "engine.json"])

    assert "--max-num-seqs" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("more", "before"),
    [([], None), (["--metered-before", "12.34"], Decimal("12.34"))],
)
def test_the_cost_command_hands_its_options_to_the_record(
    monkeypatch: pytest.MonkeyPatch, more: list[str], before: Decimal | None
) -> None:
    given: list[tuple[Path, Path | None, Decimal | None]] = []

    def record_session(file: Path, **more: Any) -> int:
        given.append((file, more["runs_directory"], more["metered_before"]))
        more["say"]("recorded")
        return 3

    monkeypatch.setattr(cost, "record_session", record_session)

    assert cli.main(["cost", "result.json", "--runs", "runs", *more]) == 3

    assert given == [(Path("result.json"), Path("runs"), before)]


@pytest.mark.parametrize("amount", ["-1", "much", "NaN"])
def test_cost_refuses_a_metered_cost_that_is_no_amount(
    amount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["cost", "result.json", f"--metered-before={amount}"])

    assert "--metered-before" in capsys.readouterr().err


def test_the_baseline_command_hands_its_options_to_the_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[baseline_glmocr.Arguments] = []

    def run(arguments: baseline_glmocr.Arguments, **more: Any) -> int:
        given.append(arguments)
        more["say"]("running")
        return 3

    monkeypatch.setattr(baseline_glmocr, "run", run)
    argv = [
        "baseline-glmocr",
        "--engine",
        "engine.json",
        "--run-id",
        "one",
        "--chunk-size",
        "7",
        "--limit",
        "2",
        "--no-cdm",
    ]

    assert cli.main(argv) == 3

    (arguments,) = given
    assert (arguments.engine, arguments.run_id) == (Path("engine.json"), "one")
    assert (arguments.chunk_size, arguments.limit, arguments.cdm) == (7, 2, False)
    assert arguments.command == (
        "slm-ocr-bench baseline-glmocr --engine engine.json --run-id one "
        "--chunk-size 7 --limit 2 --no-cdm"
    )


@pytest.mark.parametrize(
    ("more", "asked"),
    [([], "score"), (["--unmerged-formula-numbers"], "diagnose")],
)
def test_score_makes_the_diagnostic_only_if_asked(
    monkeypatch: pytest.MonkeyPatch, more: list[str], asked: str
) -> None:
    called: list[str] = []

    def score(arguments: omnidocbench.ScoreArguments, **given: Any) -> int:
        called.append("score")
        return 0

    def diagnose(arguments: omnidocbench.ScoreArguments, **given: Any) -> int:
        called.append("diagnose")
        return 0

    monkeypatch.setattr(omnidocbench, "score", score)
    monkeypatch.setattr(baseline_glmocr, "diagnose", diagnose)

    assert cli.main(["score", "--run-id", "one", *more]) == 0
    assert called == [asked]


@pytest.mark.parametrize(
    ("module", "name", "benchmark", "argv"),
    [
        (omnidocbench, "run", None, ["omnidocbench"]),
        (olmocrbench, "run", None, ["olmocrbench"]),
        (baseline_glmocr, "run", None, ["baseline-glmocr"]),
        (throughput, "run", None, ["throughput", "--max-num-seqs", "128"]),
        (omnidocbench, "score", None, ["score"]),
        (olmocrbench, "score", olmocrbench.NAME, ["score"]),
        (baseline_glmocr, "diagnose", None, ["score", "--unmerged-formula-numbers"]),
    ],
)
def test_no_runner_records_this_machines_absolute_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    module: object,
    name: str,
    benchmark: str | None,
    argv: list[str],
) -> None:
    given: list[str] = []

    def run(arguments: Any, **more: Any) -> int:
        given.append(arguments.command)
        return 0

    def benchmark_of(*asked: object) -> str | None:
        return benchmark

    monkeypatch.setattr(module, name, run)
    monkeypatch.setattr(runs, "benchmark_of", benchmark_of)
    repository = Path(__file__).resolve().parents[2]
    # A dataset in the repository, and what is kept outside it: under this
    # user's home, under another's, and as ``--option=<path>``.
    inside = repository / "benchmarks" / "tests" / "fixtures"
    more = [
        "--dataset",
        str(inside),
        f"--runs={Path.home() / 'private' / 'runs'}",
        "--results",
        "/Users/jane/Jane's results",
    ]
    if argv[0] == "score":
        more += ["--run-id", "one"]
    else:
        more += ["--engine", str(tmp_path / "engine.json")]

    assert cli.main([*argv, *more]) == 0

    recorded = [
        "slm-ocr-bench",
        *argv,
        "--dataset",
        "benchmarks/tests/fixtures",
        "--runs=<elsewhere>/runs",
        "--results",
        "<elsewhere>/Jane's results",
    ]
    recorded += (
        ["--run-id", "one"]
        if argv[0] == "score"
        else ["--engine", "<elsewhere>/engine.json"]
    )
    assert given == [shlex.join(recorded)]


def test_the_cost_record_is_told_the_repository_it_writes_paths_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[Path] = []

    def record_session(file: Path, **more: Any) -> int:
        given.append(more["repository"])
        return 0

    monkeypatch.setattr(cost, "record_session", record_session)

    assert cli.main(["cost", "result.json"]) == 0
    assert given == [Path(__file__).resolve().parents[2]]
