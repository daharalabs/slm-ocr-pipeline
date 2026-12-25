"""What the repository says about the datasets it does not hold."""

import re
from pathlib import Path

import pytest

from slm_ocr_bench.datasets import (
    DATASETS,
    load_manifest,
    pages_over_document_limit,
)

_ROOT = Path(__file__).resolve().parents[2]


def _prose(path: str) -> str:
    """The text of the document at ``path``, its lines and quotes unwrapped."""
    text = (_ROOT / path).read_text(encoding="utf-8")
    return " ".join(re.sub(r"^> ?", "", text, flags=re.MULTILINE).split())


def test_notice_credits_olmocr_bench_and_names_its_licence() -> None:
    notice = _prose("NOTICE")

    assert "Contains information from olmOCR-bench" in notice
    assert "Allen Institute for AI" in notice
    assert "Open Data Commons Attribution License (ODC-BY) 1.0" in notice
    assert "https://huggingface.co/datasets/allenai/olmOCR-bench" in notice
    assert DATASETS["olmocrbench"].revision in notice
    # The card's "License" section, which the licence's name alone leaves out.
    assert (
        "is intended for research and educational use in accordance with AI2's "
        "Responsible Use Guidelines" in notice
    )
    assert "https://allenai.org/responsible-use" in notice


@pytest.mark.parametrize(
    "words",
    [
        # OmniDocBench's card, "Copyright Statement".
        "The dataset is for research purposes only and not for commercial use.",
        # olmOCR-bench's card, "License".
        "This dataset is licensed under ODC-BY-1.0. It is intended for research "
        "and educational use in accordance with AI2's [Responsible Use "
        "Guidelines](https://allenai.org/responsible-use).",
    ],
)
def test_the_benchmark_page_quotes_each_dataset_s_terms(words: str) -> None:
    assert words in _prose("docs/benchmarks.md")


@pytest.mark.parametrize("benchmark", ["omnidocbench", "olmocrbench"])
def test_the_benchmark_page_names_each_pin_and_the_disk_it_needs(
    benchmark: str,
) -> None:
    page = _prose("docs/benchmarks.md")

    assert DATASETS[benchmark].repository in page
    assert DATASETS[benchmark].revision in page
    assert f"{load_manifest(benchmark).total_bytes:,} bytes" in page


def test_the_benchmark_page_lists_the_pages_over_the_limit_and_no_other() -> None:
    page = (_ROOT / "docs" / "benchmarks.md").read_text(encoding="utf-8")

    listed = re.findall(r"^\| `(.+?)` \| ([0-9,]+) \|$", page, flags=re.MULTILINE)

    assert [(name, int(size.replace(",", ""))) for name, size in listed] == [
        (file.path.removeprefix("images/"), file.size)
        for file in pages_over_document_limit(load_manifest("omnidocbench"))
    ]


def test_the_benchmark_page_s_relative_links_resolve() -> None:
    page = (_ROOT / "docs" / "benchmarks.md").read_text(encoding="utf-8")
    targets = re.findall(r"\]\((?!https?://)([^)#]+)", page)

    assert targets
    assert [t for t in targets if not (_ROOT / "docs" / t).exists()] == []
