"""Tests of the ``slm-ocr-bench`` command."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench import baseline_glmocr, cli, cost, omnidocbench, throughput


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
    given: list[tuple[Path, Path | None, Decimal | None, str]] = []

    def record_session(file: Path, **more: Any) -> int:
        given.append(
            (file, more["runs_directory"], more["metered_before"], more["command"])
        )
        more["say"]("recorded")
        return 3

    monkeypatch.setattr(cost, "record_session", record_session)

    assert cli.main(["cost", "result.json", "--runs", "runs", *more]) == 3

    command = " ".join(
        ["slm-ocr-bench", "cost", "result.json", "--runs", "runs", *more]
    )
    assert given == [(Path("result.json"), Path("runs"), before, command)]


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
