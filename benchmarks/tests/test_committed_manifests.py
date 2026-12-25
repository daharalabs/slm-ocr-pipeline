"""The committed manifests of the benchmarks' datasets (C128).

The figures here are the plan's, as the Hub listed the datasets on 2026-12-25. A
manifest made again that holds other figures is a change to put to the owner.
"""

import pytest

from hub_support import manifest_of
from slm_ocr_bench.datasets import load_manifest, pages_over_document_limit


@pytest.mark.parametrize(
    ("benchmark", "repository", "revision", "files", "size"),
    [
        (
            "omnidocbench",
            "opendatalab/OmniDocBench",
            "aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec",
            1662,
            1_550_688_430,
        ),
        (
            "olmocrbench",
            "allenai/olmOCR-bench",
            "54a96a6fb6a2bd3b297e59869491db4d3625b711",
            1418,
            356_940_588,
        ),
    ],
)
def test_the_manifest_is_of_the_plan_s_revision(
    benchmark: str, repository: str, revision: str, files: int, size: int
) -> None:
    manifest = load_manifest(benchmark)

    assert (manifest.repository, manifest.revision) == (repository, revision)
    assert len(manifest.files) == files
    assert manifest.total_bytes == size


def test_omnidocbench_s_ground_truth_is_the_file_the_plan_names() -> None:
    by_path = {file.path: file for file in load_manifest("omnidocbench").files}

    ground_truth = by_path["OmniDocBench.json"]

    assert ground_truth.size == 42_208_096
    assert ground_truth.sha256 == (
        "a45cd84b04ad8b793e775089640e6b681209abea33ead54c1828ddca35fae496"
    )


def test_each_dataset_holds_its_pages() -> None:
    omnidocbench = load_manifest("omnidocbench").files
    images = [file for file in omnidocbench if file.path.startswith("images/")]
    olmocrbench = load_manifest("olmocrbench").files
    pdfs = [file for file in olmocrbench if file.path.endswith(".pdf")]

    assert len(images) == 1651
    assert sum(file.size for file in images) == 1_446_322_066
    assert len(pdfs) == 1403


def test_eight_omnidocbench_pages_are_over_the_document_limit() -> None:
    pages = pages_over_document_limit(load_manifest("omnidocbench"))

    assert [(page.path.removeprefix("images/"), page.size) for page in pages] == [
        ("magazine_TheEconomist.2023.12.23_page_012.png", 14_967_311),
        ("magazine_TheEconomist.2023.12.23_page_024.png", 18_175_600),
        ("magazine_TheEconomist.2023.12.23_page_052.png", 20_267_913),
        ("magazine_TheEconomist.2023.12.23_page_104.png", 15_508_408),
        ("newspaper_The Guardian UK_0801@magazinesclubnew_page_048.png", 11_210_828),
        ("page-4540d82a-19d8-44ef-8f18-6d42fdb2a2de.png", 13_193_506),
        ("page-7a8cfa1e-c76b-4449-a38f-497648074cd1.png", 17_381_439),
        ("page-8f6792bd-b5e4-435e-b1b0-1b2daa3f7234.png", 11_559_162),
    ]


def test_a_page_of_exactly_the_limit_is_not_over_it() -> None:
    limit = 10 * 1024 * 1024
    manifest = manifest_of(
        {
            "images/at.png": bytes(limit),
            "images/over.png": bytes(limit + 1),
            # Not a page: the dataset's card shows pictures of its own.
            "show_pdf_types_1.png": bytes(limit + 1),
        }
    )

    assert [p.path for p in pages_over_document_limit(manifest)] == ["images/over.png"]
