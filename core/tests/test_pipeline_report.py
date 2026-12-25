"""The parse report: what was used, what was done and how long it took."""

import importlib.metadata
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from pipeline_support import (
    ScriptedRecogniser,
    StandInLayout,
    grid_of_regions,
    pipeline_config,
    small_pdf,
)
from slm_ocr.pipeline import models
from slm_ocr.pipeline.config import EngineConfig, Shape
from slm_ocr.pipeline.documents import Document, DocumentConfig, DocumentPage
from slm_ocr.pipeline.parsing import Outcome, Pipeline
from slm_ocr.pipeline.recognition import (
    RecognisedText,
    RecognitionConfig,
    RecognitionFailure,
    RegionRef,
)
from slm_ocr.pipeline.report import ParseReport, RegionFailure
from slm_ocr.pipeline.triage import (
    PageTriage,
    RecogniseEveryPage,
    Triage,
    TriageDecision,
)
from slm_ocr.result import ElementType

pytestmark = pytest.mark.anyio

DOCUMENTS = Path(__file__).resolve().parent / "documents"

TWO_PAGES = small_pdf(["page one", "page two"])

# Page 1: a region read at once, one read at the third attempt and one cut off.
# Page 2: one that fails after four attempts.
ANSWERS = ScriptedRecogniser(
    {
        RegionRef(1, 0): RecognisedText(text="a", attempts=1),
        RegionRef(1, 1): RecognisedText(text="b", attempts=3),
        RegionRef(1, 2): RecognitionFailure(
            message="cut off", cut_off=True, attempts=1
        ),
        RegionRef(2, 0): RecognitionFailure(message="down", attempts=4),
    }
)


def two_page_pipeline() -> Pipeline:
    return Pipeline(
        pipeline_config(
            documents=DocumentConfig(dpi=72),
            recognition=RecognitionConfig(profile="qwen3.5-4b"),
        ),
        layout=StandInLayout({1: grid_of_regions(3), 2: grid_of_regions(1)}),
        recogniser=ANSWERS,
    )


async def test_the_report_counts_what_was_done() -> None:
    outcome = await two_page_pipeline().parse(TWO_PAGES)
    report = outcome.report

    assert outcome.outcome is Outcome.PARTIAL
    assert (report.pages, report.regions) == (2, 4)
    assert (report.recognition_requests, report.retries) == (4, 5)
    assert report.failures == (
        RegionFailure(
            element_id="p1-3", page=1, message="cut off", cut_off=True, attempts=1
        ),
        RegionFailure(
            element_id="p2-1", page=2, message="down", cut_off=False, attempts=4
        ),
    )
    assert outcome.result is not None
    assert [f.element_id for f in report.failures] == [
        e.id for e in outcome.result.elements if e.error
    ]


async def test_the_report_names_the_package_the_profile_and_the_configuration() -> None:
    report = (await two_page_pipeline().parse(TWO_PAGES)).report

    assert report.package_version == importlib.metadata.version("slm-ocr")
    assert report.profile == "qwen3.5-4b"
    # The stand-in is not the layout model.
    assert report.layout_model_revision is None
    assert report.configuration["shape"] == "two-stage"
    assert report.configuration["concurrency"] == 32
    assert report.configuration["documents"] == {
        "max_document_bytes": 10485760,
        "max_pages": 500,
        "dpi": 72.0,
        "max_long_side": 3500,
    }


async def test_the_report_holds_each_pages_triage_signals() -> None:
    report = (await two_page_pipeline().parse(TWO_PAGES)).report

    assert [
        (t.page, t.decision, t.text_characters, t.from_image) for t in report.triage
    ] == [
        (1, TriageDecision.RECOGNISE, len("page one"), False),
        (2, TriageDecision.RECOGNISE, len("page two"), False),
    ]
    assert [t.image_coverage for t in report.triage] == [0.0, 0.0]


async def test_the_report_times_each_stage() -> None:
    seconds = (await two_page_pipeline().parse(TWO_PAGES)).report.seconds

    assert min(seconds.open, seconds.triage, seconds.rasterise) > 0
    assert min(seconds.layout, seconds.crop, seconds.recognise) > 0
    assert seconds.assemble > 0
    assert seconds.total >= seconds.rasterise


async def test_the_report_is_json_and_holds_no_header_value_or_password() -> None:
    config = pipeline_config(
        engine=EngineConfig(
            base_url="http://someone:hunter2@engine:8000/serve?key=s3cret",
            model="test/recogniser",
            headers={"Modal-Secret": SecretStr("hunter3")},
        )
    )
    pipeline = Pipeline(
        config, layout=StandInLayout({}), recogniser=ScriptedRecogniser({})
    )

    report = (await pipeline.parse(TWO_PAGES)).report

    dumped = report.model_dump_json()
    assert ParseReport.model_validate_json(dumped) == report
    engine = json.loads(dumped)["configuration"]["engine"]
    assert engine["base_url"] == "http://engine:8000/serve"
    assert list(engine["headers"]) == ["Modal-Secret"]
    for secret in ("someone", "hunter2", "hunter3", "s3cret"):
        assert secret not in dumped


async def test_a_document_that_cannot_be_opened_has_a_report_of_nothing_read() -> None:
    outcome = await two_page_pipeline().parse(b"text")

    report = outcome.report
    assert (report.pages, report.regions, report.recognition_requests) == (0, 0, 0)
    assert report.triage == ()
    assert report.seconds.total > 0


class ReadsDirectly(RecogniseEveryPage):
    def triage(self, document: Document, page: DocumentPage) -> Triage:
        found = super().triage(document, page)
        return Triage(decision=TriageDecision.READ_DIRECTLY, signals=found.signals)


async def test_a_page_to_be_read_from_the_file_is_not_recognised_instead() -> None:
    triage: PageTriage = ReadsDirectly()
    recogniser = ScriptedRecogniser({})
    pipeline = Pipeline(
        pipeline_config(),
        layout=StandInLayout({}),
        recogniser=recogniser,
        triage=triage,
    )

    # Milestone 11 reads such a page; until then it is a fault, not a success.
    with pytest.raises(NotImplementedError, match="milestone 11"):
        await pipeline.parse(TWO_PAGES)
    assert recogniser.calls == []


def reads_everything(request: httpx.Request) -> httpx.Response:
    answer = {
        "choices": [{"message": {"content": "read"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    return httpx.Response(200, json=answer)


async def test_the_engine_answers_retries_and_failures_reach_the_report() -> None:
    """The default recogniser, whose attempts are the engine client's."""
    statuses = iter([503, 503, 200])

    def engine(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        if status != 200:
            return httpx.Response(status, headers={"Retry-After": "0"})
        return reads_everything(request)

    async with Pipeline(
        pipeline_config(shape=Shape.SINGLE_STAGE),
        transport=httpx.MockTransport(engine),
    ) as pipeline:
        outcome = await pipeline.parse((DOCUMENTS / "palette.png").read_bytes())

    assert outcome.outcome is Outcome.SUCCEEDED
    assert (outcome.report.recognition_requests, outcome.report.retries) == (1, 2)


async def test_the_whole_pipeline_runs_with_the_layout_model(
    layout_weights: Path,
) -> None:
    async with Pipeline(
        pipeline_config(), transport=httpx.MockTransport(reads_everything)
    ) as pipeline:
        outcome = await pipeline.parse((DOCUMENTS / "text-page.pdf").read_bytes())

    assert outcome.outcome is Outcome.SUCCEEDED
    assert outcome.result is not None
    types = {element.type for element in outcome.result.elements}
    assert {ElementType.TITLE, ElementType.TABLE} <= types
    assert outcome.report.layout_model_revision == models.LAYOUT_REVISION
    assert outcome.report.regions == len(outcome.result.elements)
