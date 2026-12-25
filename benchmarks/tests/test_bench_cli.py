"""Tests of the ``slm-ocr-bench`` command."""

from pathlib import Path
from typing import Any

import pytest

from slm_ocr_bench import baseline_glmocr, cli, omnidocbench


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


@pytest.mark.parametrize(
    ("command", "task"),
    [
        ("olmocrbench", "5.4"),
        ("throughput", "5.6"),
        ("cost", "5.6"),
    ],
)
def test_a_subcommand_that_is_not_built_says_so_and_fails(
    command: str, task: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([command]) == 1

    said = capsys.readouterr()
    assert said.out == ""
    assert f"{command}: not built yet (task {task})" in said.err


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
