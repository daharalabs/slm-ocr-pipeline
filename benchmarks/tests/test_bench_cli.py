"""Tests of the ``slm-ocr-bench`` command."""

import pytest

from slm_ocr_bench import cli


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
        ("fetch", "5.2"),
        ("omnidocbench", "5.3"),
        ("olmocrbench", "5.4"),
        ("baseline-glmocr", "5.5"),
        ("throughput", "5.6"),
        ("cost", "5.6"),
        ("charts", "5.7"),
    ],
)
def test_a_subcommand_that_is_not_built_says_so_and_fails(
    command: str, task: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([command]) == 1

    said = capsys.readouterr()
    assert said.out == ""
    assert f"{command}: not built yet (task {task})" in said.err
